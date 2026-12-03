# 来源：公众号@小林coding
# 后端八股网站：xiaolincoding.com
# Agent网站：xiaolinnote.com
# 简历模版：jianli.xiaolinnote.com
"""Persistent management service; command definitions live in job_registry."""
from datetime import datetime, timezone
import asyncio
from functools import lru_cache
from uuid import uuid4

from sqlalchemy.exc import SQLAlchemyError

from app.core.job_config import get_settings
from app.core.job_registry import JOBS, ENABLED_JOBS, REPO_ROOT, spec_digest
from app.core.job_worker import tail
from app.db.job_repository import JobRepository, JobConflict, JobNotFound


class JobUnavailable(RuntimeError):
    pass


@lru_cache(maxsize=4)
def _repository(url):
    return JobRepository(url)


def get_repository():
    url = get_settings().database_url
    if not url:
        raise JobUnavailable("作业服务未配置")
    return _repository(url)


def catalog(name):
    spec = JOBS[name]
    enabled = name in ENABLED_JOBS and bool(get_settings().database_url)
    reason = None if enabled else ("首批暂未迁移，原 CLI 保留" if name not in ENABLED_JOBS else "作业服务未配置")
    return {"name": name, "title": spec.title, "cmd": " ".join(spec.argv), "needs": spec.needs,
            "heavy": spec.heavy, "enabled": enabled, "disabled_reason": reason,
            "status": "idle", "run_id": None, "pid": None, "started_at": None,
            "finished_at": None, "returncode": None, "log_mtime": None}


def public_run(row, with_log=False):
    out = catalog(row["name"])
    out.update({k: v for k, v in row.items() if k not in {"owner", "spec_digest", "idempotency_key", "dispatch_after"}})
    for key in ("created_at", "started_at", "finished_at", "heartbeat_at"):
        out[key] = datetime.fromtimestamp(row[key], timezone.utc).isoformat() if row.get(key) is not None else None
    if with_log:
        out["log"] = tail(row["run_id"], get_settings().log_dir)
    return out


async def status(name, with_log=False):
    out = catalog(name)
    if not get_settings().database_url:
        return out
    try:
        async with asyncio.timeout(3):
            rows = await get_repository().list(name=name, limit=1)
    except (SQLAlchemyError, JobConflict, TimeoutError):
        return out | {"status": "unavailable", "enabled": False, "disabled_reason": "作业数据库不可用"}
    return public_run(rows[0], with_log) if rows else out


async def status_all():
    if not get_settings().database_url:
        return [catalog(name) for name in JOBS]
    try:
        async with asyncio.timeout(3):
            rows = await get_repository().latest_all()
    except (SQLAlchemyError, JobConflict, TimeoutError):
        return [catalog(name) | {"status": "unavailable", "enabled": False,
                                 "disabled_reason": "作业数据库不可用"} for name in JOBS]
    return [public_run(rows[name]) if name in rows else catalog(name) for name in JOBS]


async def start(name, user, key=None):
    if name not in ENABLED_JOBS:
        raise JobConflict("首批暂未迁移，原 CLI 保留")
    try:
        digest = spec_digest(name)
    except (OSError, ValueError) as exc:
        raise JobConflict("作业发布文件不完整，拒绝提交") from exc
    row = await get_repository().submit(name, digest, user, key or uuid4().hex)
    return public_run(row, with_log=True)


async def stop(name, user):
    rows = await get_repository().list(name=name, limit=1)
    if not rows:
        raise JobConflict("该作业尚无运行记录")
    return public_run(await get_repository().stop(rows[0]["run_id"], user), with_log=True)
