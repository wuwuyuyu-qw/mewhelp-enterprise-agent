import asyncio
import sys

import pytest
from sqlalchemy import update

from app.core.job_config import JobSettings
from app.core.job_controller import tick
from app.core.job_registry import spec_digest
from app.core.job_worker import execute_run, tail, LOG_LIMIT, child_environment
from app.db.job_models import JobRun, JobControl
from app.db.job_repository import JobConflict, JobRepository


async def submit(repo, key="first", name="kb-preview"):
    return await repo.submit(name, spec_digest(name), "admin", key)


async def expire(repo, run_id):
    async with repo.sessions.begin() as s:
        await s.execute(update(JobRun).where(JobRun.run_id == run_id).values(heartbeat_at=0))


async def test_concurrent_idempotent_submission_and_global_slot(repo):
    rows = await asyncio.gather(*(submit(repo) for _ in range(10)))
    assert len({r["run_id"] for r in rows}) == 1
    with pytest.raises(JobConflict):
        await submit(repo, "another")
    with pytest.raises(JobConflict):
        await submit(repo, name="kb-build")


async def test_same_idempotency_key_after_terminal_returns_original(repo):
    first = await submit(repo)
    await repo.stop(first["run_id"], "admin")
    assert (await submit(repo))["run_id"] == first["run_id"]
    assert (await submit(repo, "new"))["run_id"] != first["run_id"]


async def test_duplicate_delivery_only_one_claim(repo):
    r = await submit(repo)
    claims = await asyncio.gather(*(repo.claim(r["run_id"], str(i), spec_digest(r["name"])) for i in range(10)))
    assert sum(c is not None for c in claims) == 1


async def test_api_repository_restart_keeps_status(repo):
    r = await submit(repo)
    claimed = await repo.claim(r["run_id"], "worker", spec_digest(r["name"]))
    reopened = JobRepository(repo.engine.url.render_as_string(hide_password=False))
    try:
        assert (await reopened.get(r["run_id"]))["status"] == "starting"
        assert await reopened.finish(r["run_id"], "worker", claimed["version"], "ok", "process_exited", 0)
        assert (await repo.get(r["run_id"]))["status"] == "ok"
    finally:
        await reopened.close()


@pytest.mark.parametrize("phase", ["starting", "running", "stopping"])
async def test_crash_unknown_holds_slot_and_fences_late_result(repo, phase):
    r = await submit(repo)
    claimed = await repo.claim(r["run_id"], "worker", spec_digest(r["name"]))
    if phase != "starting":
        await repo.pulse(r["run_id"], "worker", claimed["version"], 123)
    if phase == "stopping":
        await repo.stop(r["run_id"], "admin")
    await expire(repo, r["run_id"])
    assert await repo.reconcile("controller") is None
    assert (await repo.get(r["run_id"]))["status"] == "unknown"
    assert not await repo.finish(r["run_id"], "worker", claimed["version"], "ok", "late", 0)
    with pytest.raises(JobConflict):
        await submit(repo, "blocked")
    resolved = await repo.resolve(r["run_id"], "operator", "Old worker stopped; partial writes reviewed.")
    assert resolved["resolved_by"] == "operator"
    assert resolved["status"] == "failed"
    assert not await repo.finish(r["run_id"], "worker", claimed["version"], "ok", "late", 0)
    await submit(repo, "after-resolution")


async def test_broker_failure_retains_intent_and_redelivers(repo):
    r = await submit(repo)
    cfg = JobSettings()
    def unavailable(_):
        raise ConnectionError("broker offline")
    with pytest.raises(ConnectionError):
        await tick(repo, "controller", cfg, unavailable)
    assert (await repo.get(r["run_id"]))["status"] == "queued"
    sent = []
    await tick(repo, "controller", cfg, sent.append)
    assert not sent
    async with repo.sessions.begin() as s:
        await s.execute(update(JobRun).values(dispatch_after=0))
    await tick(repo, "controller", cfg, sent.append)
    assert sent == [r["run_id"]]


async def test_controller_lease_excludes_second_controller(repo):
    await submit(repo)
    assert await repo.reconcile("first")
    async with repo.sessions.begin() as s:
        await s.execute(update(JobRun).values(dispatch_after=0))
    assert await repo.reconcile("second") is None
    async with repo.sessions.begin() as s:
        await s.execute(update(JobControl).values(controller_until=0))
    assert await repo.reconcile("second")


async def test_registry_change_refuses_execution(repo):
    r = await submit(repo)
    assert await repo.claim(r["run_id"], "worker", "changed") is None
    assert (await repo.get(r["run_id"]))["reason"] == "spec_changed"


async def test_queue_cancel_never_claimed(repo):
    r = await submit(repo)
    first = await repo.stop(r["run_id"], "operator")
    assert first["status"] == "stopped"
    assert (await repo.stop(r["run_id"], "other"))["cancelled_by"] == "operator"
    assert await repo.claim(r["run_id"], "worker", spec_digest(r["name"])) is None


@pytest.fixture
def executor_settings(tmp_path, monkeypatch, repo):
    monkeypatch.setattr("app.core.job_worker.REPO_ROOT", tmp_path)
    return JobSettings(database_url=repo.engine.url.render_as_string(hide_password=False), log_dir=tmp_path / "logs",
                       heartbeat_seconds=.05, terminate_seconds=.1)


async def test_duplicate_messages_start_subprocess_once(repo, executor_settings, tmp_path):
    r = await submit(repo)
    marker = tmp_path / "executions"
    argv = [sys.executable, "-c", f"from pathlib import Path; p=Path({str(marker)!r}); p.open('a').write('started\\n'); print('done')"]
    await asyncio.gather(*(execute_run(repo, r["run_id"], executor_settings, argv_override=argv) for _ in range(5)))
    assert marker.read_text() == "started\n"
    assert (await repo.get(r["run_id"]))["status"] == "ok"
    assert "done" in tail(r["run_id"], executor_settings.log_dir)


async def test_running_cancel_kills_process_group(repo, executor_settings, tmp_path):
    r = await submit(repo)
    marker = tmp_path / "child-finished"
    child = f"import time; from pathlib import Path; time.sleep(2); Path({str(marker)!r}).touch()"
    parent = f"import subprocess,sys,time; subprocess.Popen([sys.executable,'-c',{child!r}]); print('ready',flush=True); time.sleep(60)"
    task = asyncio.create_task(execute_run(repo, r["run_id"], executor_settings,
                                         argv_override=[sys.executable, "-c", parent]))
    for _ in range(100):
        if "ready" in tail(r["run_id"], executor_settings.log_dir):
            break
        await asyncio.sleep(.02)
    else:
        pytest.fail("child did not start")
    assert (await repo.stop(r["run_id"], "operator"))["status"] == "stopping"
    await task
    assert (await repo.get(r["run_id"]))["status"] == "stopped"
    await asyncio.sleep(2.1)
    assert not marker.exists()


async def test_nonzero_exit_is_not_retried(repo, executor_settings):
    r = await submit(repo)
    await execute_run(repo, r["run_id"], executor_settings, argv_override=[sys.executable, "-c", "raise SystemExit(7)"])
    row = await repo.get(r["run_id"])
    assert (row["status"], row["returncode"]) == ("failed", 7)
    assert await repo.reconcile("controller") is None


async def test_missing_executable_failed_before_start(repo, executor_settings):
    r = await submit(repo)
    await execute_run(repo, r["run_id"], executor_settings, argv_override=["/nonexistent-agentops-command"])
    assert (await repo.get(r["run_id"]))["reason"] == "spawn_failed"


async def test_log_bound_and_distinct_history(repo, executor_settings):
    r = await submit(repo)
    await execute_run(repo, r["run_id"], executor_settings,
                      argv_override=[sys.executable, "-c", f"print('x'*{LOG_LIMIT + 5000})"])
    log = executor_settings.log_dir / (r["run_id"] + ".log")
    assert log.stat().st_size <= LOG_LIMIT
    assert "truncated" in tail(r["run_id"], executor_settings.log_dir)
    assert len(tail(r["run_id"], executor_settings.log_dir).encode()) <= 65536
    next_run = await submit(repo, "next")
    await execute_run(repo, next_run["run_id"], executor_settings, argv_override=[sys.executable, "-c", "print('next')"])
    assert log.exists()
    assert tail(next_run["run_id"], executor_settings.log_dir).strip() == "next"


def test_worker_environment_removes_provider_secrets(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "secret")
    monkeypatch.setenv("CHAT_API_KEY", "secret")
    env = child_environment("sqlite+aiosqlite:///test")
    assert "OPENAI_API_KEY" not in env
    assert env["CHAT_API_KEY"] == "disabled"
    assert env["UV_NO_SYNC"] == "1"
    assert env["UV_CACHE_DIR"].startswith("/tmp/")


async def test_exit_before_final_commit_failure_stays_unknown(repo, executor_settings, tmp_path, monkeypatch):
    r = await submit(repo)
    marker = tmp_path / "business-write"
    async def db_unavailable(*args, **kwargs):
        raise ConnectionError("final commit unavailable")
    monkeypatch.setattr(repo, "finish", db_unavailable)
    with pytest.raises(ConnectionError):
        await execute_run(repo, r["run_id"], executor_settings,
                          argv_override=[sys.executable, "-c", f"from pathlib import Path; Path({str(marker)!r}).touch()"])
    assert marker.exists()
    await expire(repo, r["run_id"])
    assert await repo.reconcile("controller") is None
    assert (await repo.get(r["run_id"]))["status"] == "unknown"
    assert await repo.claim(r["run_id"], "another-worker", spec_digest(r["name"])) is None


async def test_partial_business_write_failure_is_not_replayed(repo, executor_settings, tmp_path):
    r = await submit(repo, name="kb-build")
    marker = tmp_path / "partial-write"
    argv = [sys.executable, "-c", f"from pathlib import Path; Path({str(marker)!r}).open('a').write('partial'); raise SystemExit(3)"]
    await execute_run(repo, r["run_id"], executor_settings, argv_override=argv)
    await execute_run(repo, r["run_id"], executor_settings, argv_override=argv)
    assert marker.read_text() == "partial"
    assert (await repo.get(r["run_id"]))["status"] == "failed"


async def test_stop_after_claim_before_spawn(repo, executor_settings, tmp_path, monkeypatch):
    r = await submit(repo)
    marker = tmp_path / "must-not-exist"
    original = repo.pulse
    async def stop_then_pulse(*args, **kwargs):
        await repo.stop(r["run_id"], "operator")
        return await original(*args, **kwargs)
    monkeypatch.setattr(repo, "pulse", stop_then_pulse)
    await execute_run(repo, r["run_id"], executor_settings,
                      argv_override=[sys.executable, "-c", f"from pathlib import Path; Path({str(marker)!r}).touch()"])
    assert not marker.exists()
    assert (await repo.get(r["run_id"]))["status"] == "stopped"
