"""Check the HTTP/SSE contract when the graph surfaces a dependency failure."""
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
from openai import APIConnectionError
import pytest

from app.api import actions, agent, chat
from app.core.auth import Principal, require_principal
from app.core.retrieval_errors import RetrievalFailure, VectorUnavailable
from app.db import repository
from app.graph import runtime


@pytest.mark.parametrize("error,status,message", [
    (VectorUnavailable("private diagnostic"), 503, "向量检索服务暂时不可用，请稍后重试"),
    (RetrievalFailure("private diagnostic"), 502, "知识检索失败，请稍后重试"),
    (APIConnectionError(request=httpx.Request("POST", "http://127.0.0.1:9/v1")), 502,
     "上游模型暂时不可用,请稍后重试"),
])
def test_execution_entrypoints_report_dependency(error, status, message, monkeypatch):
    async def get_conversation(_cid):
        return SimpleNamespace(user_id="alice")

    async def fail(*args, **kwargs):
        raise error

    async def fail_stream(*args, **kwargs):
        yield await fail()

    monkeypatch.setattr(repository, "get_conversation", get_conversation)
    monkeypatch.setattr(runtime, "run_turn", fail)
    monkeypatch.setattr(runtime, "stream_turn", fail_stream)
    monkeypatch.setattr(runtime, "stream_resume", fail_stream)
    app = FastAPI()
    app.dependency_overrides[require_principal] = lambda: Principal("alice", "customer")
    for module in (actions, agent, chat):
        app.include_router(module.router)
    with TestClient(app) as client:
        for path, body in (("/api/chat", {"message": "实验软垫"}),
                           ("/api/actions/resume", {"conversation_id": 1, "order_id": "1001"})):
            response = client.post(path, json=body)
            assert response.status_code == 200
            assert response.text.startswith("event: error\n")
            assert message in response.text and "[DONE]" not in response.text
            assert "private diagnostic" not in response.text
        response = client.post("/api/agent", json={"message": "实验软垫"})
        assert response.status_code == status
        assert response.json() == {"detail": message}
