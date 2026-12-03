"""Explicit additive registry migration. Uses AGENT_REGISTRY_* only, never .env."""
import argparse
import asyncio

from app.core.agent_registry import RegistrySettings
from app.core.job_database import validate_target
from app.db.agent_repository import AgentRepository


async def migrate(confirmation: str):
    config = RegistrySettings()
    validate_target(config.database_url, config.database_target)
    if confirmation != config.database_target:
        raise ValueError("Migration requires exact target confirmation")
    repo = AgentRepository(config.database_url, config.database_target)
    try:
        await repo.initialize()
    finally:
        await repo.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm-target", required=True)
    args = parser.parse_args()
    try:
        asyncio.run(migrate(args.confirm_target))
    except Exception:
        raise SystemExit("Registry migration failed; verify isolated target, migration permissions and schema") from None
    print("Agent registry migration complete (definitions, immutable revisions and isolated releases)")
