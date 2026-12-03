import sys
from types import SimpleNamespace

import pytest

from app.core import agent_registry
from app.core.job_database import UnsafeJobDatabase
from app.db.agent_repository import AgentRepository


def test_runtime_projection_does_not_probe_or_serialize_secrets(monkeypatch, config):
    from app.config import settings
    for key, value in config.model_dump().items():
        monkeypatch.setattr(settings, key, value)
    monkeypatch.setattr(settings, "chat_api_key", "DO-NOT-EXPOSE")
    monkeypatch.setattr(settings, "database_url", "DO-NOT-EXPOSE")
    monkeypatch.setitem(sys.modules, "app.graph.runtime", SimpleNamespace(runtime_overview=lambda: {
        "initialized": False, "active_conversation_count": 0, "provider_and_mcp": "not_probed"}))
    snapshot = agent_registry.runtime_snapshot()
    assert "DO-NOT-EXPOSE" not in str(snapshot)
    assert snapshot["config"] == config.model_dump()
    assert snapshot["applied_revision_id"] is None
    assert snapshot["runtime"]["initialized"] is False


@pytest.mark.parametrize("url,target", [
    ("mysql+asyncmy://root:x@test-mysql/agentops_registry", "test-mysql:3306/agentops_registry"),
    ("mysql+asyncmy://user:x@test-mysql/mewhelp", "test-mysql:3306/mewhelp"),
    ("mysql+asyncmy://user:x@test-mysql/agentops_registry", "other:3306/agentops_registry"),
    ("sqlite+aiosqlite:///business.sqlite", ""), ("", "")])
def test_unsafe_database_targets_fail_before_connect(url, target):
    with pytest.raises(UnsafeJobDatabase):
        AgentRepository(url, target)


def test_no_environment_file_or_job_database_fallback(monkeypatch):
    monkeypatch.delenv("AGENT_REGISTRY_DATABASE_URL", raising=False)
    monkeypatch.setenv("AGENTOPS_DATABASE_URL", "mysql+asyncmy://secret@business/mewhelp")
    monkeypatch.setenv("DATABASE_URL", "mysql+asyncmy://secret@business/mewhelp")
    assert agent_registry.RegistrySettings().database_url == ""


def test_minimal_grants_and_excess_grants_fail_closed():
    good = ["GRANT USAGE ON *.* TO `runtime`@`%`",
            "GRANT SELECT, INSERT, UPDATE ON `agentops_registry`.`agent_definitions` TO `runtime`@`%`",
            "GRANT SELECT, INSERT ON `agentops_registry`.`agent_config_revisions` TO `runtime`@`%`"]
    agent_registry.validate_grants(good, "agentops_registry")
    for extra in ["GRANT ALL PRIVILEGES ON *.* TO `runtime`@`%`",
                  "GRANT SELECT ON `mewhelp`.`knowledge_chunks` TO `runtime`@`%`",
                  "GRANT UPDATE ON `agentops_registry`.`agent_config_revisions` TO `runtime`@`%`",
                  "GRANT `admin_role`@`%` TO `runtime`@`%`", good[2]+" WITH GRANT OPTION"]:
        with pytest.raises(UnsafeJobDatabase):
            agent_registry.validate_grants(good+[extra], "agentops_registry")
    with pytest.raises(UnsafeJobDatabase):
        agent_registry.validate_grants(good[:2], "agentops_registry")
