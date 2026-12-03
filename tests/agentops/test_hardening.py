import asyncio
import os
from pathlib import Path
import shutil
import signal
import sys

import pytest

from app.core.job_config import JobSettings
from app.core.job_database import UnsafeJobDatabase, validate_target
from app.core.job_registry import REPO_ROOT, spec_digest
from app.core.job_worker import execute_run
from app.db.job_repository import JobConflict


@pytest.fixture
def release(tmp_path):
    root = tmp_path / "release"
    for directory in ("app", "scripts", "data/kb"):
        (root / directory).mkdir(parents=True)
    for name in ("Makefile", "pyproject.toml", "uv.lock", "app/dependency.py", "scripts/build_kb.py", "data/kb/example.md"):
        (root / name).write_text("original")
    return root


@pytest.mark.parametrize("name", ["Makefile", "uv.lock", "scripts/build_kb.py", "app/dependency.py", "data/kb/example.md"])
def test_digest_covers_executable_dependencies_and_inputs(release, name):
    before = spec_digest("kb-build", root=release)
    (release / name).write_text("changed")
    assert spec_digest("kb-build", root=release) != before


def test_digest_detects_file_addition_removal_and_missing_release(release):
    before = spec_digest("kb-build", root=release)
    added = release / "app/another.py"
    added.write_text("new dependency")
    assert spec_digest("kb-build", root=release) != before
    added.unlink()
    assert spec_digest("kb-build", root=release) == before
    (release / "scripts/build_kb.py").unlink()
    assert spec_digest("kb-build", root=release) != before
    (release / "uv.lock").unlink()
    with pytest.raises(OSError):
        spec_digest("kb-build", root=release)


async def test_script_changes_between_submit_and_claim_never_launch(repo, release, tmp_path, monkeypatch):
    monkeypatch.setattr("app.core.job_registry.REPO_ROOT", release)
    row = await repo.submit("kb-preview", spec_digest("kb-preview"), "admin", "release-change")
    (release / "scripts/build_kb.py").write_text("changed without changing argv")
    marker = tmp_path / "not-launched"
    await execute_run(repo, row["run_id"], JobSettings(log_dir=tmp_path),
                      argv_override=[sys.executable, "-c", f"open({str(marker)!r},'w').close()"])
    assert (await repo.get(row["run_id"]))["reason"] == "spec_changed"
    assert not marker.exists()


@pytest.mark.parametrize("url,target", [
    ("mysql+asyncmy://worker:x@mewhelp-mysql:3306/mewhelp", "mewhelp-mysql:3306/mewhelp"),
    ("mysql+asyncmy://root:x@test-mysql:3306/agentops_test", "test-mysql:3306/agentops_test"),
    ("mysql+asyncmy://worker:x@other:3306/agentops_test", "test-mysql:3306/agentops_test"),
    ("mysql+asyncmy://worker:x@test-mysql:3306/agentops_other", "test-mysql:3306/agentops_test"),
    ("mysql+asyncmy://worker:x@test-mysql:3306/agentops_test", ""),
    ("mysql+asyncmy://worker:x@test-mysql:3306/agentops_test?unix_socket=/tmp/mysql", "test-mysql:3306/agentops_test"),
])
def test_wrong_or_unpinned_database_rejected_before_connect(url, target):
    with pytest.raises(UnsafeJobDatabase):
        validate_target(url, target)


@pytest.mark.parametrize("event", ["cancel", "natural_exit", "task_cancel", "supervisor_kill"])
async def test_detached_double_fork_is_never_safe_completion(repo, tmp_path, monkeypatch, event):
    monkeypatch.setattr("app.core.job_worker.REPO_ROOT", tmp_path)
    ready, effect = tmp_path / "detached.pid", tmp_path / "late-effect"
    parent_file = tmp_path / "command.pid"
    program = f'''
import os, time
from pathlib import Path
Path({str(parent_file)!r}).write_text(str(os.getpid()))
if os.fork() == 0:
    os.setsid()
    if os.fork() != 0: os._exit(0)
    for fd in (0, 1, 2):
        os.dup2(os.open(os.devnull, os.O_RDWR), fd)
    Path({str(ready)!r}).write_text(str(os.getpid()))
    time.sleep(3)
    Path({str(effect)!r}).touch()
    os._exit(0)
while not Path({str(ready)!r}).exists(): time.sleep(.01)
time.sleep({'.2' if event == 'natural_exit' else '20'})
'''
    row = await repo.submit("kb-preview", spec_digest("kb-preview"), "admin", "escape")
    cfg = JobSettings(log_dir=tmp_path / "logs", heartbeat_seconds=.05, terminate_seconds=.1)
    task = asyncio.create_task(execute_run(repo, row["run_id"], cfg, argv_override=[sys.executable, "-c", program]))
    child = None
    try:
        for _ in range(200):
            if ready.exists() and ready.read_text():
                child = int(ready.read_text())
                break
            await asyncio.sleep(.02)
        assert child, "daemon did not start"
        if event == "cancel":
            await repo.stop(row["run_id"], "admin")
        elif event == "task_cancel":
            task.cancel()
        elif event == "supervisor_kill":
            supervisor = (await repo.get(row["run_id"]))["pid"]
            assert supervisor
            os.kill(supervisor, signal.SIGKILL)
        try:
            await asyncio.wait_for(task, 8)
        except asyncio.CancelledError:
            assert event == "task_cancel"
        assert (await repo.get(row["run_id"]))["status"] == "unknown"
        with pytest.raises(JobConflict):
            await repo.submit("kb-preview", spec_digest("kb-preview"), "admin", "blocked")
        if event != "supervisor_kill":
            await asyncio.sleep(.1)
            assert not Path(f"/proc/{child}").exists(), "subreaper must reap even setsid/double-fork descendants"
            assert not effect.exists()
        else:
            # The test proves uncertainty, not successful cleanup: daemon can still write.
            await asyncio.sleep(3.1)
            assert effect.exists()
    finally:
        if not task.done():
            task.cancel()
        if child:
            try:
                os.kill(child, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if parent_file.exists():
            try:
                os.killpg(int(parent_file.read_text()), signal.SIGKILL)
            except ProcessLookupError:
                pass
