# 来源：公众号@小林coding
# 后端八股网站：xiaolincoding.com
# Agent网站：xiaolinnote.com
# 简历模版：jianli.xiaolinnote.com
"""作业 API:后台管理页上那些「重跑」按钮的唯一入口。发起 / 查状态与日志尾 / 停止。

白名单在 app/core/job_registry.py,argv 写死在那边。这里只负责把作业名换成一次运行——
名字不在注册表里就 404,连命令都拼不出来。知识库建库(ch03)与分类器验收(ch10)共用这一套。
"""
from fastapi import APIRouter, HTTPException, Header, Query
from sqlalchemy.exc import SQLAlchemyError

from app.core import jobs

from fastapi import Depends
from app.core.auth import Principal, require_admin
from app.schemas.jobs import ResolveJob, RunStatus

router = APIRouter(dependencies=[Depends(require_admin)])


async def _call(operation):
    try:
        import asyncio
        async with asyncio.timeout(5):
            return await operation
    except jobs.JobUnavailable as exc:
        raise HTTPException(503, "作业服务未配置") from exc
    except jobs.JobConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except jobs.JobNotFound as exc:
        raise HTTPException(404, "运行不存在") from exc
    except (SQLAlchemyError, TimeoutError) as exc:
        raise HTTPException(503, "作业数据库暂时不可用") from exc


async def _run_operation(method, *args, **kwargs):
    return await getattr(jobs.get_repository(), method)(*args, **kwargs)


def _known(name: str) -> None:
    if name not in jobs.JOBS:
        raise HTTPException(status_code=404, detail=f"未注册的作业:{name}")


@router.get("/api/jobs")
async def jobs_list() -> dict:
    return {"jobs": await jobs.status_all()}


@router.post("/api/jobs/{name}", status_code=202)
async def job_start(name: str, principal: Principal = Depends(require_admin),
                    idempotency_key: str | None = Header(default=None, min_length=1, max_length=128,
                                                        pattern=r"^[A-Za-z0-9_.:-]+$")) -> dict:
    _known(name)
    return await _call(jobs.start(name, principal.user_id, idempotency_key))


@router.get("/api/jobs/{name}")
async def job_status(name: str) -> dict:
    _known(name)
    return await jobs.status(name, with_log=True)


@router.post("/api/jobs/{name}/stop", status_code=202)
async def job_stop(name: str, principal: Principal = Depends(require_admin)) -> dict:
    _known(name)
    return await _call(jobs.stop(name, principal.user_id))


@router.get("/api/job-runs")
async def runs_list(name: str | None = None, status: RunStatus | None = None,
                    limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0)):
    if name is not None:
        _known(name)
    rows = await _call(_run_operation("list", name=name, status=status, limit=limit + 1, offset=offset))
    return {"runs": [jobs.public_run(r) for r in rows[:limit]], "has_more": len(rows) > limit}


@router.get("/api/job-runs/{run_id}")
async def run_detail(run_id: str):
    return jobs.public_run(await _call(_run_operation("get", run_id)), with_log=True)


@router.post("/api/job-runs/{run_id}/stop", status_code=202)
async def run_stop(run_id: str, principal: Principal = Depends(require_admin)):
    return jobs.public_run(await _call(_run_operation("stop", run_id, principal.user_id)), with_log=True)


@router.post("/api/job-runs/{run_id}/resolve")
async def run_resolve(run_id: str, body: ResolveJob, principal: Principal = Depends(require_admin)):
    return jobs.public_run(await _call(_run_operation("resolve", run_id, principal.user_id, body.note)))
