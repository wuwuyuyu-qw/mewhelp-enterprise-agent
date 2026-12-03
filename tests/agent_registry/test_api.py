import asyncio
import json
from uuid import uuid4

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import text

from app.api.agent_registry import router
from app.api.auth import router as auth_router
from app.config import settings
from app.core import agent_registry, auth

PREFIX = "/api/admin/agents"


@pytest.fixture
async def client(repo, config, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "auth_db_path", str(tmp_path / "auth.sqlite"))
    auth.create_demo_account("operator", "isolated-password-123", "admin")
    auth.create_demo_account("customer", "isolated-password-123", "customer")
    if repo.sqlite:
        async def opened():
            return repo
        monkeypatch.setattr(agent_registry, "open_repository", opened)
    else:
        from sqlalchemy.ext.asyncio import create_async_engine
        user = "reg_" + uuid4().hex[:20]
        schema = repo.engine.url.database
        root = create_async_engine("mysql+asyncmy://root:isolated-root-only@test-mysql:3306/agentops_test")
        async with root.begin() as conn:
            await conn.execute(text(f"CREATE USER '{user}'@'%' IDENTIFIED BY 'isolated-runtime-only'"))
            await conn.execute(text(f"GRANT SELECT, INSERT, UPDATE ON {schema}.agent_definitions TO '{user}'@'%'"))
            await conn.execute(text(f"GRANT SELECT, INSERT ON {schema}.agent_config_revisions TO '{user}'@'%'"))
            await conn.execute(text(f"GRANT SELECT, INSERT, UPDATE ON {schema}.agent_releases TO '{user}'@'%'"))
        await root.dispose()
        monkeypatch.setenv("AGENT_REGISTRY_DATABASE_URL", f"mysql+asyncmy://{user}:isolated-runtime-only@test-mysql:3306/{schema}")
        monkeypatch.setenv("AGENT_REGISTRY_DATABASE_TARGET", f"test-mysql:3306/{schema}")
    # Synthetic observation; separate test exercises the real projection without probes.
    monkeypatch.setattr(agent_registry, "runtime_snapshot", lambda: {
        "config": config.model_dump(), "digest": config.digest(), "runtime": {"initialized": True},
        "applied_revision_id": None, "activation_supported": False})
    app = FastAPI()
    app.include_router(auth_router)
    app.include_router(router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def headers(client, identity="operator"):
    result = await client.post("/api/auth/login", json={"username": identity, "password": "isolated-password-123"})
    assert result.status_code == 200
    return {"Authorization": "Bearer " + result.json()["access_token"]}


@pytest.mark.parametrize("identity,code", [(None, 401), ("customer", 403)])
async def test_every_route_requires_admin(client, config, identity, code):
    h = await headers(client, identity) if identity else {}
    rid = str(uuid4())
    for method, path, body in [
        ("GET", "", None), ("POST", "/mewhelp/register", None), ("GET", "/mewhelp/runtime", None),
        ("POST", "/mewhelp/revisions", {"config": config.model_dump(), "request_id": rid}),
        ("GET", "/mewhelp/revisions", None), ("GET", "/mewhelp/revisions/"+rid, None),
        ("GET", f"/mewhelp/diff?left={rid}&right={rid}", None), ("GET", "/mewhelp/releases", None),
        ("GET", "/mewhelp/releases/"+rid, None), ("POST", "/mewhelp/releases", {"request_id": rid, "revision_id": rid})]:
        response = await client.request(method, PREFIX+path, headers=h, json=body)
        assert response.status_code == code


async def test_release_api_create_list_detail_and_no_serving_apply(client, config):
    admin = await headers(client)
    base = PREFIX + "/mewhelp"
    await client.post(base+"/register", headers=admin)
    draft = (await client.post(base+"/revisions", headers=admin, json={"request_id": str(uuid4()), "config":config.model_dump()})).json()
    intent = {"request_id": str(uuid4()), "revision_id": draft["id"]}
    response = await client.post(base+"/releases", headers=admin, json=intent)
    assert response.status_code == 202, response.text
    saved = response.json()
    assert saved["actor"] == "operator" and saved["status"] == "intent" and not saved["serving_applied"]
    assert (await client.get(base+"/releases/"+saved["id"], headers=admin)).json() == saved
    assert (await client.get(base+"/releases", headers=admin)).json()["releases"] == [saved]
    assert (await client.get(base+"/runtime", headers=admin)).json()["applied_revision_id"] is None
    assert (await client.post(base+"/releases", headers=admin, json=intent|{"target":"online"})).status_code == 422


async def test_drafts_history_diff_and_runtime_unchanged(client, repo, config):
    h = await headers(client)
    before = (await client.get(PREFIX+"/mewhelp/runtime", headers=h)).json()
    assert (await client.get(PREFIX, headers=h)).json() == {"agents": []}
    assert (await client.post(PREFIX+"/mewhelp/register", headers=h)).status_code == 200
    body = {"config": config.model_dump(), "request_id": str(uuid4())}
    responses = await asyncio.gather(*(client.post(PREFIX+"/mewhelp/revisions", headers=h, json=body) for _ in range(4)))
    assert all(r.status_code == 201 for r in responses)
    first = responses[0].json()
    assert all(r.json() == first for r in responses)
    body["config"]["max_agent_steps"] = 9
    assert (await client.post(PREFIX+"/mewhelp/revisions", headers=h, json=body)).status_code == 409
    body.update(request_id=str(uuid4()), base_revision_id=first["id"])
    second = (await client.post(PREFIX+"/mewhelp/revisions", headers=h, json=body)).json()
    assert second["version"] == 2 and second["status"] == "draft"
    diff = (await client.get(PREFIX+f'/mewhelp/diff?left={first["id"]}&right={second["id"]}', headers=h)).json()
    assert diff["changes"] == [{"field": "max_agent_steps", "before": 6, "after": 9}]
    assert (await client.get(PREFIX+"/mewhelp/runtime", headers=h)).json() == before
    assert before["applied_revision_id"] is None and not before["activation_supported"]
    assert (await client.get(PREFIX+"/mewhelp/revisions?limit=1", headers=h)).json()["has_more"]
    assert (await client.get(PREFIX+"/mewhelp/revisions?before=2", headers=h)).json()["revisions"] == [first]
    assert (await client.get(PREFIX+"/mewhelp/revisions/"+first["id"], headers=h)).json() == first
    for method, path in [("PUT", "/mewhelp/revisions/"+first["id"]), ("DELETE", "/mewhelp/revisions/"+first["id"]),
                         ("POST", "/mewhelp/apply"), ("POST", "/mewhelp/start")]:
        assert (await client.request(method, PREFIX+path, headers=h, json=body)).status_code in (404, 405)


@pytest.mark.parametrize("mutation", ["unknown", "value", "uuid", "nan", "extra"])
async def test_rejected_secrets_never_echo_or_persist(client, repo, config, mutation, caplog):
    h = await headers(client)
    await client.post(PREFIX+"/mewhelp/register", headers=h)
    secret = "test-secret-must-not-appear"
    body = {"config": config.model_dump(), "request_id": str(uuid4())}
    if mutation == "unknown": body["config"][secret] = secret
    if mutation == "value": body["config"]["max_agent_steps"] = secret
    if mutation == "uuid": body["request_id"] = secret
    if mutation == "nan": body["config"]["rerank_min_score"] = float("nan")
    if mutation == "extra": body["token"] = secret
    response = await client.post(PREFIX+"/mewhelp/revisions", headers={**h, "Content-Type": "application/json"},
                                 content=json.dumps(body))
    assert response.status_code == 422
    assert secret not in response.text and secret not in caplog.text
    assert (await repo.history())["revisions"] == []


async def test_revoked_session_and_missing_records(client, config):
    h = await headers(client)
    assert (await client.get(PREFIX+"/mewhelp/revisions", headers=h)).status_code == 404
    assert (await client.get(PREFIX+"/mewhelp/revisions/"+str(uuid4()), headers=h)).status_code == 404
    for query in ("limit=101", "limit=secret-token", "before=0"):
        result = await client.get(PREFIX+"/mewhelp/revisions?"+query, headers=h)
        assert result.status_code == 422 and "secret-token" not in result.text
    assert (await client.post("/api/auth/logout", headers=h)).status_code in (200, 204)
    assert (await client.get(PREFIX, headers=h)).status_code == 401


async def test_unavailable_storage_does_not_hide_runtime(client, monkeypatch):
    from sqlalchemy.exc import OperationalError
    async def broken():
        raise OperationalError("secret-db-url", {}, Exception("secret-password"))
    monkeypatch.setattr(agent_registry, "open_repository", broken)
    h = await headers(client)
    response = await client.get(PREFIX, headers=h)
    assert response.status_code == 503 and "secret" not in response.text
    assert (await client.get(PREFIX+"/mewhelp/runtime", headers=h)).status_code == 200
