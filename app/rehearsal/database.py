"""Explicit opt-in to a dedicated rehearsal schema; no .env or fallback."""
import argparse
import asyncio
import os
import re
from sqlalchemy import text
from app.core.job_database import validate_target, UnsafeJobDatabase
from app.db.agent_repository import AgentRepository
from app.rehearsal import store


def repository():
    url = os.environ.get("REHEARSAL_DATABASE_URL","")
    target = os.environ.get("REHEARSAL_DATABASE_TARGET","")
    parsed = validate_target(url,target)
    if not re.fullmatch("agentops_rehearsal_[a-z0-9_]+",parsed.database):
        raise UnsafeJobDatabase("dedicated rehearsal schema required")
    return AgentRepository(url,target)


async def connect():
    repo = repository()
    try:
        allowed = {"lab_mutex":{"SELECT","UPDATE"}, "agent_config_revisions":{"SELECT"}, "agent_releases":{"SELECT"},
                   "lab_route":{"SELECT","INSERT"}, "lab_pins":{"SELECT","INSERT"}, "lab_operations":{"SELECT","INSERT","UPDATE"}}
        observed = {table:set() for table in allowed}
        async with repo.engine.connect() as conn:
            schema,account,roles = (await conn.execute(text("SELECT DATABASE(), CURRENT_USER(), CURRENT_ROLE()"))).one()
            if schema!=repo.engine.url.database or account.split("@")[0]!=repo.engine.url.username or roles!="NONE":
                raise UnsafeJobDatabase("identity mismatch")
            for grant in await conn.scalars(text("SHOW GRANTS")):
                if grant.startswith("GRANT USAGE ON *.* TO ") and "WITH GRANT OPTION" not in grant:
                    continue
                match = re.fullmatch(r"GRANT ([A-Z, ]+) ON `([^`]+)`\.`([^`]+)` TO .+",grant)
                if not match or match[2]!=schema or match[3] not in allowed or "WITH GRANT OPTION" in grant:
                    raise UnsafeJobDatabase("unexpected rehearsal privileges")
                observed[match[3]].update(match[1].split(", "))
            if observed!=allowed:
                raise UnsafeJobDatabase("incorrect rehearsal privileges")
        return repo
    except BaseException:
        await repo.close()
        raise


async def migrate(target):
    repo = repository()
    try:
        if target!=os.environ["REHEARSAL_DATABASE_TARGET"]:
            raise UnsafeJobDatabase("target mismatch")
        await store.migrate(repo)
    finally:
        await repo.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--confirm-target",required=True)
    asyncio.run(migrate(parser.parse_args().confirm_target))
