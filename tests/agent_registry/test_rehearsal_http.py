import asyncio
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
import sys
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core import auth, release_reconcile
from app.core.release_identity import build_identity
from app.db import release_repository
from app.schemas.agent_registry import CreateRevision


@asynccontextmanager
async def server(root, env):
    sock = str(root/"api.sock")
    child = await asyncio.create_subprocess_exec(sys.executable,"-B","-m","app.rehearsal.serve",cwd=root,env=env)
    try:
        async with httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=sock),base_url="http://lab/rehearsal/",
                                     timeout=70) as client:
            async with asyncio.timeout(80):
                while child.returncode is None:
                    try:
                        if (await client.get("admin/state")).status_code==401:
                            break
                    except httpx.TransportError:
                        pass
                    await asyncio.sleep(.15)
                else:
                    raise AssertionError("rehearsal server failed to start")
            yield client, child
    finally:
        if child.returncode is None:
            child.terminate()
        await child.wait()


@pytest.mark.skipif(not os.environ.get("REGISTRY_TEST_MYSQL"),reason="requires dedicated internal MySQL")
@pytest.mark.parametrize("repo",["rehearsal"],indirect=True)
async def test_real_http_login_ownership_and_restart(repo,config,tmp_path):
    schema = repo.engine.url.database
    tmp_path.chmod(0o700)
    account = "lab_"+uuid4().hex[:16]
    target = f"test-mysql:3306/{schema}"
    url = f"mysql+asyncmy://{account}:isolated-only@{target}"
    env = dict(os.environ,REHEARSAL_STATE_ROOT=str(tmp_path),AUTH_DB_PATH=str(tmp_path/"lab-auth.sqlite"),
               REHEARSAL_DATABASE_TARGET=target,REHEARSAL_DATABASE_URL=url)
    (tmp_path/".rehearsal-target").write_text(target)
    migration = await asyncio.create_subprocess_exec(sys.executable,"-B","-m","app.rehearsal.database","--confirm-target",target,
            cwd=tmp_path,env=env|{"REHEARSAL_DATABASE_URL":repo.engine.url.render_as_string(hide_password=False)})
    assert await migration.wait()==0
    root = create_async_engine("mysql+asyncmy://root:isolated-root-only@test-mysql:3306/agentops_test")
    async with root.begin() as conn:
        await conn.execute(text(f"CREATE USER '{account}'@'%' IDENTIFIED BY 'isolated-only'"))
        for table,priv in (("lab_mutex","SELECT, UPDATE"),("agent_config_revisions","SELECT"),("agent_releases","SELECT"),
                           ("lab_route","SELECT, INSERT"),("lab_pins","SELECT, INSERT"),("lab_operations","SELECT, INSERT, UPDATE")):
            await conn.execute(text(f"GRANT {priv} ON {schema}.{table} TO '{account}'@'%'"))
    await root.dispose()
    for name, role in (("operator","admin"),("alice","customer"),("bob","customer")):
        auth.create_demo_account(name,"synthetic-only-123",role,path=env["AUTH_DB_PATH"])
    await repo.register("operator")
    draft = await repo.create_revision(CreateRevision(config=config,request_id=uuid4()),"operator")
    release = await release_repository.submit(repo,draft["id"],str(uuid4()),"operator",await asyncio.to_thread(build_identity))
    await release_reconcile.reconcile(repo)
    async with server(tmp_path,env) as (client, api):
        headers = {}
        for name in ("alice","bob","operator"):
            response = await client.post("api/auth/login",json={"username":name,"password":"synthetic-only-123"})
            headers[name] = {"Authorization":"Bearer "+response.json()["access_token"]}
        assert (await client.get("admin/state",headers=headers["alice"])).status_code==403
        release_id = {"release_id":release["id"]}
        resp = await client.post("admin/instances",json=release_id,headers=headers["operator"])
        assert resp.status_code==200,resp.text
        assert (await client.put("admin/route",json=release_id|{"expected_generation":0},headers=headers["operator"])).status_code==200
        key = {"request_id":str(uuid4())}
        pin = (await client.post("conversations",json=key,headers=headers["alice"])).json()
        path = "conversations/"+pin["id"]
        assert (await client.get(path,headers=headers["bob"])).status_code==404
        turn = (await client.post(path+"/turn",headers=headers["alice"],json={"request_id":str(uuid4())})).json()
        assert turn["status"]=="done"
        resume = {"request_id":str(uuid4()),"interrupt_id":turn["receipt"]["interrupt_id"]}
        assert (await client.post(path+"/resume",json=resume,headers=headers["bob"])).status_code==404
        api.kill()
        await api.wait()
    async with server(tmp_path,env) as (client, _):
        assert (await client.post("conversations",json=key,headers=headers["alice"])).json()==pin
        result = (await client.post(path+"/resume",headers=headers["alice"],json=resume)).json()
        assert result["status"]=="done" and result["receipt"]["instance_id"]!=turn["receipt"]["instance_id"]
        assert (await client.post(path+"/resume",headers=headers["alice"],json=resume)).json()==result
        print("HTTP_RESTART",json.dumps({"pin":pin,"interrupt":turn["receipt"],"resume":result["receipt"]}))
