"""Private child protocol. Invoke only from the release reconciler in a new empty cwd."""
import asyncio
import json
import os
import signal
from pathlib import Path
import socket
import sys
from uuid import uuid4


async def probe():
    if list(Path.cwd().iterdir()) or not sys.flags.isolated:
        raise RuntimeError("invalid isolation")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

    def deny(*args, **kwargs):
        raise RuntimeError("network disabled")

    socket.socket.connect = socket.socket.connect_ex = socket.getaddrinfo = deny
    from app.schemas.agent_registry import AgentConfig
    from app.core.release_identity import build_identity

    message = json.loads(sys.stdin.buffer.read(8192))
    config = AgentConfig.model_validate(message["config"])
    for key, value in config.model_dump().items():
        os.environ[key.upper()] = json.dumps(value)
    endpoint = "http://127.0.0.1:9"
    os.environ.update(CHAT_MODEL="fake", CHAT_BASE_URL=endpoint, EMBED_BASE_URL=endpoint, RERANK_BASE_URL=endpoint,
                      CHAT_API_KEY="unused", EMBED_API_KEY="unused", RERANK_API_KEY="unused", MILVUS_URI=endpoint,
                      MCP_LOGISTICS_URL=endpoint, MCP_AFTERSALES_URL=endpoint,
                      DATABASE_URL="mysql+asyncmy://disabled@127.0.0.1:9/disabled",
                      CHECKPOINTER_DB_PATH=str(Path.cwd()/"probe.sqlite"), HOME=str(Path.cwd()))
    from app.config import settings
    from app.graph import runtime, routing
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langchain_core.messages import AIMessage, HumanMessage

    await runtime.init_graph()
    try:
        instance = str(uuid4())
        fake = FakeMessagesListChatModel(responses=[AIMessage(content="", tool_calls=[
            {"name": "probe", "args": {}, "id": "dry"}])])
        response = await fake.ainvoke([HumanMessage(content="isolated probe")])
        observed = AgentConfig.model_validate({key: getattr(settings, key) for key in AgentConfig.model_fields})
        limit = observed.max_agent_steps
        if [routing.should_continue({"messages": [response], "steps": steps}) for steps in (limit-1, limit)] != ["continue", "limit"]:
            raise ValueError("routing mismatch")
        thread = {"configurable": {"thread_id": instance}}
        graph = runtime.get_graph()
        await graph.ainvoke({"messages": [HumanMessage(content="probe")], "task_context": {"cancelled": True}}, thread)
        state = await graph.aget_state(thread)
        if (state.next or state.values["task_context"].get("termination_reason") != "cancelled"
                or not Path("probe.sqlite").is_file()):
            raise ValueError("checkpoint mismatch")
        return {"attempt": message["attempt"], "release_id": message["id"], "instance_id": instance,
                "observed_digest": observed.digest(), "observed_build": build_identity(),
                "checkpoint_roundtrip": True, "fake_route_checked": True, "scope": "isolated_rehearsal"}
    finally:
        await runtime.close_graph()


if __name__ == "__main__":
    if hasattr(signal, "alarm"):
        signal.alarm(75)
    try:
        receipt = asyncio.run(probe())
    except ValueError:
        raise SystemExit(42) from None
    print(json.dumps(receipt), flush=True)
