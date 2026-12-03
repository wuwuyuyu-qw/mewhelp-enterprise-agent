"""Reconcile durable intent. This process never runs or kills a business command."""
import asyncio
import logging
import os
from uuid import uuid4

from app.core.job_config import get_settings
from app.core.job_worker import celery_app
from app.db.job_repository import JobRepository

logger = logging.getLogger(__name__)


async def tick(repo, owner, settings, publish):
    run_id = await repo.reconcile(owner, lease=settings.controller_lease_seconds,
                                  stale=settings.stale_seconds, dispatch=settings.dispatch_seconds)
    if run_id:
        # Committed dispatch_after bounds duplicate hints after an uncertain broker response.
        await asyncio.to_thread(publish, run_id)


def publish(run_id):
    celery_app.send_task("mewhelp.execute_job", args=[run_id], queue="mewhelp_jobs", retry=False)


async def main():
    logging.basicConfig(level=logging.INFO)
    settings, owner = get_settings(), uuid4().hex
    repo = JobRepository(settings.database_url)
    release_task = None
    if os.environ.get("AGENT_RELEASE_RECONCILE") == "1":
        from app.core.release_reconcile import loop
        release_task = asyncio.create_task(loop(settings.scan_seconds))
    try:
        while True:
            try:
                await tick(repo, owner, settings, publish)
            except Exception as exc:
                logger.error("job reconciliation failed type=%s", type(exc).__name__)
            await asyncio.sleep(settings.scan_seconds)
    finally:
        if release_task is not None:
            release_task.cancel()
            await asyncio.gather(release_task, return_exceptions=True)
        await repo.close()


if __name__ == "__main__":
    asyncio.run(main())
