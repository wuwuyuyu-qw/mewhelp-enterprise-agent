"""Control-plane projection only. No path here can apply a draft to LangGraph."""
import re
import time

from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import text

from app.core.job_database import UnsafeJobDatabase, validate_target
from app.db.agent_repository import AgentRepository
from app.schemas.agent_registry import AgentConfig


class RegistrySettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENT_REGISTRY_", env_file=None, extra="ignore")
    database_url: str = ""
    database_target: str = ""


def validate_grants(grants: list[str], database: str):
    required = {"agent_definitions": {"SELECT", "INSERT", "UPDATE"},
                "agent_config_revisions": {"SELECT", "INSERT"}}
    observed = {table: set() for table in required}
    release_grants = set()
    for grant in grants:
        if grant.startswith("GRANT USAGE ON *.* TO ") and "WITH GRANT OPTION" not in grant:
            continue
        match = re.fullmatch(r"GRANT ([A-Z, ]+) ON `([^`]+)`\.`([^`]+)` TO .+", grant)
        if match and match[2] == database and match[3] == "agent_releases" and "WITH GRANT OPTION" not in grant:
            release_grants.update(match[1].split(", "))
            continue
        if (not match or match[2] != database or match[3] not in required
                or "WITH GRANT OPTION" in grant):
            raise UnsafeJobDatabase("Registry account must have only registry table privileges")
        privileges = set(match[1].split(", "))
        if not privileges <= required[match[3]]:
            raise UnsafeJobDatabase("Registry account has excessive privileges")
        observed[match[3]].update(privileges)
    if observed != required or release_grants not in (set(), {"SELECT", "INSERT", "UPDATE"}):
        raise UnsafeJobDatabase("Registry account is missing required privileges")


async def open_repository():
    config = RegistrySettings()
    target = validate_target(config.database_url, config.database_target)
    repo = AgentRepository(config.database_url, config.database_target)
    try:
        async with repo.engine.connect() as conn:
            database, account, roles = (await conn.execute(text("SELECT DATABASE(), CURRENT_USER(), CURRENT_ROLE()"))).one()
            if database != target.database or account.split("@", 1)[0] != target.username or roles != "NONE":
                raise UnsafeJobDatabase("Registry database identity mismatch")
            validate_grants(list(await conn.scalars(text("SHOW GRANTS"))), database)
        return repo
    except BaseException:
        await repo.close()
        raise


def runtime_snapshot():
    from app.config import settings
    from app.graph.runtime import runtime_overview

    # Never dump Settings; new secret fields cannot enter this projection implicitly.
    config = AgentConfig.model_validate({key: getattr(settings, key) for key in AgentConfig.model_fields})
    return {"agent_id": "mewhelp", "observed_at": int(time.time()),
            "observation": "process_settings_projection", "schema_version": 1,
            "config": config.model_dump(), "digest": config.digest(),
            "runtime": runtime_overview(), "applied_revision_id": None,
            "activation_supported": False,
            "scope": "single_api_process; partial configuration, not a deployment attestation"}
