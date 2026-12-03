"""Deterministic HTTP fixtures for the synthetic Phase D corpus."""
from collections import Counter
import json
import time

from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse

app = FastAPI()
calls = Counter()
QUESTION = "D2D 合成软垫的材料标记是什么？"
MARKER = "D2D-CANARY-7"
EMBED_OUTAGE = "D2E-EMBED-DOWN"


@app.get("/stats")
def stats():
    return dict(calls)


@app.post("/v1/embeddings")
def embeddings(body: dict):
    calls["embedding"] += 1
    if any(EMBED_OUTAGE in text for text in body["input"]):
        raise HTTPException(503, "synthetic embedding provider outage")
    return {"object": "list", "model": body["model"], "data": [
        {"index": i, "object": "embedding", "embedding": [1.0] + [0.0] * 1023}
        for i, _ in enumerate(body["input"])]}


@app.post("/v1/rerank")
def rerank(body: dict):
    calls["rerank"] += 1
    return {"results": [{"index": i, "relevance_score": 0.99 if MARKER in doc else 0.01}
                        for i, doc in enumerate(body["documents"])]}


@app.post("/v1/chat/completions")
def chat(body: dict):
    messages = body["messages"]
    prompt = "\n".join(str(m.get("content", "")) for m in messages)
    human = str(next(m["content"] for m in reversed(messages) if m["role"] == "user"))
    choice = body.get("tool_choice")
    name = choice["function"]["name"] if isinstance(choice, dict) else None
    calls[name or "text"] += 1
    if "D2E-HOLD" in human:
        calls["held"] += 1
        time.sleep(3)
    message = {"role": "assistant"}
    if name == "_Intent":
        if "软垫" in human:
            intent = "商品咨询"
        elif "退款" in human:
            intent = "退款退货"
        elif "物流" in human:
            intent = "物流"
        else:
            raise HTTPException(422, "unknown fixture intent")
        result = {"intent": intent, "confidence": 1.0}
    elif name == "LogisticsExtraction":
        result = {"claim_type": "status", "order_id": "1001" if "1001" in human else None,
                  "needs_policy": False, "user_claim": "查询物流"}
    elif name == "LogisticsDraft":
        result = {"issue_summary": "查询物流"}
    elif name == "_Check":
        result = {"useful": MARKER in human, "reason": "fixture evidence check"}
    elif name == "_Rewrite" and "软垫" in human:
        standard = QUESTION + " " + EMBED_OUTAGE if EMBED_OUTAGE in human else QUESTION
        result = {"standard": standard, "expanded": []}
    elif name == "_Expanded" and "退款" in human:
        result = {"queries": ["合成退款规则"]}
    elif name is None and MARKER in prompt:
        message["content"] = "合成软垫的材料标记为 " + MARKER + "。[1]"
    elif name is None and "退款" in prompt:
        message["content"] = "请核实订单，当前仅支持只读调查。"
    else:
        raise HTTPException(422, "unrecognized fixture prompt")
    if name:
        message["tool_calls"] = [{"id": "fixture_call", "type": "function", "function": {
            "name": name, "arguments": json.dumps(result, ensure_ascii=False)}}]
    base = {"id": "fixture-response", "model": body["model"], "created": 1}
    reason = "tool_calls" if name else "stop"
    if not body.get("stream"):
        return {**base, "object": "chat.completion", "choices": [{"index": 0, "message": message, "finish_reason": reason}]}
    if name:
        message["tool_calls"][0]["index"] = 0

    def stream():
        for delta, finish in ((message, None), ({}, reason)):
            chunk = {**base, "object": "chat.completion.chunk",
                     "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
            yield "data: " + json.dumps(chunk) + "\n\n"
        yield "data: [DONE]\n\n"
    return StreamingResponse(stream(), media_type="text/event-stream")
