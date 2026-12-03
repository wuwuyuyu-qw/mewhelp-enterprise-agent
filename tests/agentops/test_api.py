import asyncio

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import update

from app.api.auth import router as auth_router
from app.api.jobs import router as jobs_router
from app.api.admin import router as admin_router
from app.core import auth, jobs
from app.config import settings
from app.db.job_models import JobRun


@pytest.fixture
async def client(repo, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "auth_db_path", str(tmp_path / "auth.sqlite"))
    monkeypatch.setenv("AGENTOPS_DATABASE_URL", repo.engine.url.render_as_string(hide_password=False))
    monkeypatch.setenv("AGENTOPS_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setattr(jobs, "get_repository", lambda: repo)
    auth.create_demo_account("operator", "isolated-password-123", "admin")
    auth.create_demo_account("customer", "isolated-password-123", "customer")
    app = FastAPI()
    app.include_router(auth_router)
    app.include_router(jobs_router)
    app.include_router(admin_router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def login(client, name="operator"):
    response = await client.post("/api/auth/login", json={"username": name, "password": "isolated-password-123"})
    assert response.status_code == 200
    return {"Authorization": "Bearer " + response.json()["access_token"]}


@pytest.mark.parametrize("identity,expected", [(None, 401), ("customer", 403)])
async def test_all_job_endpoints_require_admin(client, identity, expected):
    headers = await login(client, identity) if identity else {}
    for method, path, body in [
        ("GET", "/api/admin/agentops", None),
        ("GET", "/api/jobs", None), ("POST", "/api/jobs/kb-preview", None),
        ("GET", "/api/jobs/kb-preview", None), ("POST", "/api/jobs/kb-preview/stop", None),
        ("GET", "/api/job-runs", None), ("GET", "/api/job-runs/" + "a"*32, None),
        ("POST", "/api/job-runs/" + "a"*32 + "/stop", None),
        ("POST", "/api/job-runs/" + "a"*32 + "/resolve", {"confirmed_executor_stopped": True, "note": "reviewed all partial writes"})
    ]:
        response = await client.request(method, path, headers=headers, json=body)
        assert response.status_code == expected, (method, path, response.text)


async def test_admin_start_and_idempotency(client):
    headers = await login(client)
    headers["Idempotency-Key"] = "request-one"
    first, second = await asyncio.gather(*(client.post("/api/jobs/kb-preview", headers=headers) for _ in range(2)))
    assert first.status_code == second.status_code == 202
    assert first.json()["run_id"] == second.json()["run_id"]
    assert first.json()["requested_by"] == "operator"
    assert first.json()["status"] == "queued"
    for private in ("owner", "spec_digest", "idempotency_key"):
        assert private not in first.json()
    assert (await client.post("/api/jobs/kb-build", headers=headers)).status_code == 409
    listing = (await client.get("/api/job-runs", headers=headers)).json()
    assert len(listing["runs"]) == 1


async def test_unknown_disabled_and_parameter_validation(client):
    headers = await login(client)
    assert (await client.post("/api/jobs/not-registered", headers=headers)).status_code == 404
    assert (await client.post("/api/jobs/kb-vectorize", headers=headers)).status_code == 409
    assert (await client.get("/api/job-runs?limit=101", headers=headers)).status_code == 422
    assert (await client.get("/api/job-runs?status=made-up", headers=headers)).status_code == 422
    assert (await client.get("/api/job-runs/" + "a"*32, headers=headers)).status_code == 404
    directory = (await client.get("/api/jobs", headers=headers)).json()["jobs"]
    assert {j["name"] for j in directory if j["enabled"]} == {"kb-preview", "kb-build", "kb-repatch"}


async def test_cancel_and_unknown_resolution_requires_confirmation(client, repo):
    headers = await login(client)
    first = (await client.post("/api/jobs/kb-preview", headers=headers)).json()
    run_id = first["run_id"]
    async with repo.sessions.begin() as s:
        await s.execute(update(JobRun).where(JobRun.run_id == run_id).values(status="unknown", reason="worker_heartbeat_lost"))
    path = f"/api/job-runs/{run_id}/resolve"
    for body in ({"note": "checked old worker and writes"}, {"confirmed_executor_stopped": False, "note": "checked old worker and writes"},
                 {"confirmed_executor_stopped": True, "note": "   "}):
        assert (await client.post(path, headers=headers, json=body)).status_code == 422
    assert (await client.post("/api/jobs/kb-build", headers=headers)).status_code == 409
    resolved = await client.post(path, headers=headers, json={"confirmed_executor_stopped": True, "note": "Worker stopped; partial writes reviewed."})
    assert resolved.status_code == 200 and resolved.json()["resolved_by"] == "operator"
    assert (await client.post(path, headers=headers, json={"confirmed_executor_stopped": True, "note": "Worker stopped; partial writes reviewed."})).status_code == 409
    next_run = (await client.post("/api/jobs/kb-build", headers=headers)).json()
    for _ in range(2):
        response = await client.post(f"/api/job-runs/{next_run['run_id']}/stop", headers=headers)
        assert response.status_code == 202 and response.json()["status"] == "stopped"


async def test_revoked_token_cannot_submit(client):
    headers = await login(client)
    await client.post("/api/auth/logout", headers=headers)
    assert (await client.post("/api/jobs/kb-preview", headers=headers)).status_code == 401


async def test_history_pagination_and_exact_run_stop(client):
    headers = await login(client)
    first = (await client.post("/api/jobs/kb-preview", headers=headers)).json()
    await client.post(f"/api/job-runs/{first['run_id']}/stop", headers=headers)
    second = (await client.post("/api/jobs/kb-preview", headers=headers)).json()
    # An old tab cannot cancel the newer run when using its immutable run id.
    await client.post(f"/api/job-runs/{first['run_id']}/stop", headers=headers)
    assert (await client.get(f"/api/job-runs/{second['run_id']}", headers=headers)).json()["status"] == "queued"
    page = (await client.get("/api/job-runs?limit=1", headers=headers)).json()
    assert page["has_more"] and page["runs"][0]["run_id"] == second["run_id"]
    assert not (await client.get("/api/job-runs?limit=1&offset=1", headers=headers)).json()["has_more"]


async def test_database_unavailable_is_explicit_not_idle(client, monkeypatch):
    from sqlalchemy.exc import OperationalError
    headers = await login(client)
    def unavailable():
        raise OperationalError("test", {}, Exception("synthetic outage"))
    monkeypatch.setattr(jobs, "get_repository", unavailable)
    assert (await client.post("/api/jobs/kb-preview", headers=headers)).status_code == 503
    row = (await client.get("/api/jobs/kb-preview", headers=headers)).json()
    assert row["status"] == "unavailable" and not row["enabled"]


async def test_health_does_not_infer_worker_from_database(client, monkeypatch):
    from redis.asyncio import Redis
    async def unavailable(self):
        raise ConnectionError("synthetic outage")
    monkeypatch.setattr(Redis, "ping", unavailable)
    result = await client.get("/api/admin/agentops", headers=await login(client))
    assert result.status_code == 200
    data = result.json()
    assert data["jobs"]["database"] == "ready"
    assert not data["jobs"]["controller_ready"]
    assert data["broker"] == "unavailable" and data["worker"] == "not_probed"
    assert data["runtime"]["provider_and_mcp"] == "not_probed"
