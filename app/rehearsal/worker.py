"""Private Linux rehearsal interpreter, launched with -I -B and a clean environment."""
import asyncio
import fcntl
import json
import os
from pathlib import Path
import socket
import sqlite3
import sys
from uuid import UUID, uuid4


def send(value):
    print(json.dumps(value), flush=True)


async def main():
    if not sys.flags.isolated or list(Path.cwd().iterdir()):
        raise RuntimeError("isolation required")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    def offline(*args, **kwargs):
        raise RuntimeError("offline")
    socket.socket.connect = socket.socket.connect_ex = socket.getaddrinfo = offline
    from app.schemas.agent_registry import AgentConfig
    from app.core.release_identity import build_identity
    from app.rehearsal.identity import RuntimeConfig
    init = json.loads(sys.stdin.readline())
    snap = RuntimeConfig.model_validate(init["snapshot"])
    volume = Path(init["directory"])
    lock = (volume / "writer.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    for key, value in snap.config.model_dump().items():
        os.environ[key.upper()] = json.dumps(value)
    endpoint = "http://127.0.0.1:9"
    os.environ.update(CHAT_MODEL="fake", CHAT_BASE_URL=endpoint, EMBED_BASE_URL=endpoint, RERANK_BASE_URL=endpoint,
                      CHAT_API_KEY="unused", EMBED_API_KEY="unused", RERANK_API_KEY="unused", MILVUS_URI=endpoint,
                      DATABASE_URL="mysql+asyncmy://disabled@127.0.0.1:9/disabled", MEWHELP_FIXTURE_PROFILE="demo")
    from app.config import settings
    from app.graph.nodes import fetch_order
    from app.graph.routing import should_continue
    from app.graph.state import ConversationState
    from langchain_core.messages import AIMessage, HumanMessage
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langgraph.graph import StateGraph, START, END
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
    from langgraph.types import Command

    def digest():
        return AgentConfig.model_validate({key:getattr(settings,key) for key in AgentConfig.model_fields}).digest()
    if digest() != snap.digest or build_identity() != snap.build:
        raise ValueError("snapshot mismatch")
    stamp = snap.model_dump(exclude={"config"})
    path = volume / "checkpoint.sqlite"
    create = init["new"]
    with sqlite3.connect(path.as_uri()+("?mode=rwc" if create else "?mode=rw"), uri=True) as conn:
        if create:
            conn.execute("CREATE TABLE lab_identity (stamp TEXT NOT NULL, volume TEXT NOT NULL)")
            conn.execute("INSERT INTO lab_identity VALUES (?,?)",(json.dumps(stamp,sort_keys=True),str(uuid4())))
        encoded, volume_id = conn.execute("SELECT stamp, volume FROM lab_identity").fetchone()
    if json.loads(encoded) != stamp:
        raise ValueError("wrong checkpoint volume")
    identity = stamp | {"volume":volume_id}
    instance = str(uuid4())
    fake = FakeMessagesListChatModel(responses=[AIMessage(content="",tool_calls=[{"name":"lab","id":"dry","args":{}}])])
    async def boundary(state):
        response = await fake.ainvoke([HumanMessage(content="fixture")])
        return {"answer":should_continue({"messages":[response],"steps":3})}
    graph = StateGraph(ConversationState)
    graph.add_node("fetch_order",fetch_order)
    graph.add_node("boundary",boundary)
    graph.add_edge(START,"fetch_order")
    graph.add_edge("fetch_order","boundary")
    graph.add_edge("boundary",END)
    async with AsyncSqliteSaver.from_conn_string(str(path)) as saver:
        await saver.setup()
        compiled = graph.compile(checkpointer=saver)
        send(identity | {"instance_id":instance})
        for line in sys.stdin:
            packet = json.loads(line)
            if packet == {"observe":True}:
                send(identity | {"digest":digest(),"instance_id":instance})
                continue
            pin, op = packet["pin"], packet["op"]
            if digest() != snap.digest or any(pin[key]!=value for key,value in identity.items()):
                raise ValueError("binding mismatch")
            cid = str(UUID(pin["id"]))
            thread = {"configurable":{"thread_id":snap.revision_id+":"+cid}}
            meta = {"lab_attempt":op["attempt"],"lab_request":op["request_id"],"lab_instance":instance}
            state = await compiled.aget_state(thread)
            checkpoint = state.config["configurable"].get("checkpoint_id")
            intr = [intr.id for task in state.tasks for intr in task.interrupts]
            if not packet["inspect"]:
                if checkpoint != op["previous"] or intr != ([op["interrupt_id"]] if op["kind"]=="resume" else []):
                    send({"error":"checkpoint_conflict"})
                    continue
                data = Command(resume="1001") if op["kind"]=="resume" else {
                    "user_id":pin["owner"],"messages":[HumanMessage(content="isolated refund")],"task_context":{},
                    "answer":""}
                await compiled.ainvoke(data,thread | {"metadata":meta})
                state = await compiled.aget_state(thread)
                checkpoint = state.config["configurable"].get("checkpoint_id")
                intr = [intr.id for task in state.tasks for intr in task.interrupts]
            stored = state.metadata or {}
            if (not checkpoint or stored.get("lab_attempt")!=op["attempt"] or stored.get("lab_request")!=op["request_id"]
                    or (op["kind"]=="turn" and (len(intr)!=1 or state.next!=("fetch_order",)))
                    or (op["kind"]=="resume" and (state.next or intr or state.values.get("answer") not in ("limit","continue")))):
                send({"error":"unproven"})
                continue
            send(identity | {"conversation_id":cid,"release_id":pin["release_id"],"request_id":op["request_id"],
                             "attempt":op["attempt"],"instance_id":stored["lab_instance"],"observer":instance,
                             "checkpoint":checkpoint,"interrupt_id":intr[0] if intr else None,
                             "route":None if intr else state.values["answer"]})


if __name__ == "__main__":
    asyncio.run(main())
