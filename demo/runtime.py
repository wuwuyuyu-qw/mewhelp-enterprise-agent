"""Isolated public demo wiring. Never import application Settings before configuration."""
import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from uuid import NAMESPACE_URL, uuid5

PROVIDER = "http://provider:8000/v1"
COLLECTION = "public_demo_knowledge"
SCHEMA_FILES = (
    "ch02-ddl", "ch03-ddl", "ch03-staging-review", "ch04-ddl", "ch06-ticket-type",
    "ch07-ddl", "ch07-layers", "ch08-ddl", "ch09-ddl", "ch10-ddl", "conversation-bindings",
)


def secret(name):
    value = (Path("/run/secrets") / name).read_text().strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", value):
        raise RuntimeError(f"Invalid local demo credential file: {name}")
    return value


def configure(path):
    if not Path("/.dockerenv").exists() or os.getenv("MEWHELP_PUBLIC_DEMO") != "1":
        raise RuntimeError("Start the public demo through its Compose project.")
    from sqlalchemy import URL

    os.environ.update(
        DATABASE_URL=URL.create("mysql+asyncmy", username="mewhelp_demo", password=secret("mysql_app"),
                                host="mysql", port=3306, database="mewhelp_demo").render_as_string(hide_password=False),
        CHAT_MODEL="synthetic-demo", CHAT_BASE_URL=PROVIDER,
        EMBED_BASE_URL=PROVIDER, RERANK_BASE_URL=PROVIDER,
        INTENT_BASE_URL=PROVIDER, SUMMARY_BASE_URL=PROVIDER,
        CHAT_THINKING="disabled", MODEL_CONTEXT_WINDOW="131072",
        SKIP_COREF_WITHOUT_HISTORY="true", SUBQUERY_SPLIT="false",
        EVIDENCE_CONFIDENCE_THRESHOLD="0.0",
        MILVUS_URI="http://vector:19530", RETRIEVAL_COLLECTION=COLLECTION,
        AUTH_DB_PATH="/auth/demo.sqlite", CHECKPOINTER_DB_PATH=str(path),
        MCP_LOGISTICS_URL="http://logistics:8101/mcp", MCP_AFTERSALES_URL="http://aftersales:8102/mcp",
        MEWHELP_FIXTURE_PROFILE="demo", LANGSMITH_TRACING="false", LANGCHAIN_TRACING_V2="false",
    )
    # Only the local deterministic endpoint sees these non-secret protocol placeholders.
    for purpose in ("CHAT", "EMBED", "RERANK", "INTENT", "SUMMARY"):
        os.environ[purpose + "_API_KEY"] = "local-fixture"


def ddl_statements():
    for name in SCHEMA_FILES:
        source = Path("sql", name + ".sql").read_text(encoding="utf-8")
        source = "\n".join(line for line in source.splitlines() if not line.lstrip().startswith("--"))
        # The checked-in migrations use simple single-quoted SQL literals. A
        # semicolon inside a COMMENT literal must stay in its statement.
        for item in re.split(r";(?=(?:[^']*'[^']*')*[^']*$)", source):
            statement = item.strip()
            if statement.startswith(("CREATE TABLE", "ALTER TABLE")):
                yield statement


async def database():
    from sqlalchemy import inspect, select

    from app.db import base
    from app.db.models import KnowledgeChunk
    from app.harness.store import metadata, migrate
    from app.kb import dualwrite
    from app.kb.documents import Chunk
    from tests.phase2d.provider import MARKER, QUESTION

    async with base.engine.begin() as conn:
        existing = set(await conn.run_sync(lambda sync: inspect(sync).get_table_names()))
        if not existing:
            for statement in ddl_statements():
                await conn.exec_driver_sql(statement.replace("%", "%%"))
            await migrate(conn)
        elif not (set(metadata.tables) | {"conversation_bindings", "knowledge_chunks"}) <= existing:
            raise RuntimeError("Incomplete demo schema. Inspect init logs before using this volume.")
    async with base.async_session() as session:
        known = await session.scalar(select(KnowledgeChunk.id).where(KnowledgeChunk.section_path == "合成知识/软垫"))
    if known is None:
        await dualwrite.write_pending([Chunk(
            "商品咨询", QUESTION, f"合成软垫的材料标记为 {MARKER}。", "合成知识/软垫", "faq",
        )])
    await dualwrite.vectorize_pending(collection=COLLECTION)
    await base.engine.dispose()


def profile(label):
    from app.harness.context_budget import ContextBudget
    from app.harness.service import EnterpriseProfile
    from app.harness.skills import load_skill
    from tests.enterprise.lab_model import SkillLabParent

    model = SkillLabParent()
    return model, EnterpriseProfile.freeze(model, label == "b", load_skill(), ContextBudget())


def expected(label):
    from app.config import settings
    from app.core.release_identity import build_identity
    from app.schemas.agent_registry import AgentConfig

    digest = AgentConfig.model_validate({key: getattr(settings, key) for key in AgentConfig.model_fields}).digest()
    build = build_identity()
    revision = str(uuid5(NAMESPACE_URL, f"mewhelp-public-demo/{label}/{build}/{digest}"))
    return {"revision_id": revision, "digest": digest, "build": build}


def load_identity(path):
    from app.graph.session_binding import Identity

    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        (encoded,), = conn.execute("SELECT identity FROM runtime_identity").fetchall()
    record = json.loads(encoded)
    return Identity(**{k: record[k] for k in Identity.__dataclass_fields__})


def provision():
    from app.core.auth import _connect, _verify_password, create_demo_account
    from app.graph.session_binding import provision as provision_checkpoint

    for user, role in (("alice", "customer"), ("operator", "admin")):
        password = secret(user)
        with closing(_connect()) as conn:
            account = conn.execute("SELECT role, password_hash, enabled FROM demo_accounts WHERE user_id = ?",
                                   (user,)).fetchone()
        if account is None:
            create_demo_account(user, password, role)
        elif account["role"] != role or not account["enabled"] or not _verify_password(password, account["password_hash"]):
            raise RuntimeError("Local credentials do not match the existing demo auth volume.")

    for label in ("a", "b"):
        path = Path("/checkpoints", label, "checkpoints.sqlite")
        _, settings = profile(label)
        receipt = expected(label)
        if not path.exists():
            provision_checkpoint(path, receipt, checkpoint_format="enterprise-v1", profile_digest=settings.digest)
        else:
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
                (encoded,), = conn.execute("SELECT identity FROM runtime_identity").fetchall()
            stored = json.loads(encoded)
            if any(stored.get(key) != value for key, value in {**receipt, "profile_digest": settings.digest}.items()):
                raise RuntimeError("Use the original build and profile with this demo checkpoint.")


def serve(label, path):
    import uvicorn
    from app.api.enterprise import create_app

    model, settings = profile(label)
    identity = load_identity(path)
    if any(getattr(identity, key) != value for key, value in expected(label).items()):
        raise RuntimeError("Public demo checkpoint does not belong to this service.")
    uvicorn.run(create_app(model, identity=identity, approval=settings.approval,
                           skill=settings.skill, context_budget=settings.context_budget),
                host="0.0.0.0", port=8000, access_log=False)


if __name__ == "__main__":
    action, = sys.argv[1:]
    checkpoint = Path("/state/checkpoints.sqlite")
    configure(checkpoint)
    if action == "init":
        asyncio.run(database())
        provision()
    elif action in {"a", "b"}:
        serve(action, checkpoint)
    else:
        raise SystemExit("Expected init, a, or b")
