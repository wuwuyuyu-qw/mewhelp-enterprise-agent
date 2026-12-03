"""Fail closed on target mistakes. Phase 1 supports only dedicated agentops_* schemas."""
import re

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool


class UnsafeJobDatabase(ValueError):
    pass


def validate_target(url: str, expected: str):
    try:
        target = make_url(url)
    except Exception:
        raise UnsafeJobDatabase("Invalid AgentOps database URL") from None
    actual = f"{target.host}:{target.port or 3306}/{target.database}"
    if (target.drivername != "mysql+asyncmy" or actual != expected
            or not re.fullmatch(r"agentops_[a-z0-9_]+", target.database or "")
            or not target.username or target.username.lower() in {"root", "admin"}
            or target.query):
        raise UnsafeJobDatabase("AgentOps requires a pinned dedicated schema and non-root account")
    return target


async def verify_knowledge_access(url: str, expected: str):
    """Verify actual account/schema and reject broad/role/DDL/cross-schema grants."""
    target = validate_target(url, expected)
    engine = create_async_engine(url, poolclass=NullPool, connect_args={"connect_timeout": 3})
    try:
        async with engine.connect() as conn:
            database, account, roles = (await conn.execute(text("SELECT DATABASE(), CURRENT_USER(), CURRENT_ROLE()"))).one()
            if database != target.database or account.split("@", 1)[0] != target.username or roles != "NONE":
                raise UnsafeJobDatabase("Knowledge database identity does not match pinned configuration")
            grants = list(await conn.scalars(text("SHOW GRANTS")))
            required = {"SELECT", "INSERT", "UPDATE"}
            observed = set()
            for grant in grants:
                if grant.startswith("GRANT USAGE ON *.* TO ") and "WITH GRANT OPTION" not in grant:
                    continue
                match = re.fullmatch(r"GRANT ([A-Z, ]+) ON `([^`]+)`\.`([^`]+)` TO .+", grant)
                if (not match or match[2] != database or match[3] != "knowledge_chunks"
                        or "WITH GRANT OPTION" in grant):
                    raise UnsafeJobDatabase("Knowledge writer has excessive grants")
                privileges = set(match[1].split(", "))
                if not privileges <= required:
                    raise UnsafeJobDatabase("Knowledge writer may only SELECT, INSERT, UPDATE knowledge_chunks")
                observed |= privileges
            if observed != required:
                raise UnsafeJobDatabase("Knowledge writer is missing required table privileges")
    finally:
        await engine.dispose()
