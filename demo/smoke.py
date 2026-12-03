"""Run HTTP contracts against local Compose using generated accounts."""
import argparse
import json
import os
from pathlib import Path
from uuid import uuid4

import httpx

from tests.phase2d.provider import MARKER, QUESTION

PREFIX = "/api/enterprise"


def login(client, directory, name, role):
    password = (directory / name).read_text().strip()
    payload = client.post("/api/auth/login", json={"username": name, "password": password}).raise_for_status().json()
    headers = {"Authorization": "Bearer " + payload["access_token"]}
    assert client.get("/api/auth/me", headers=headers).raise_for_status().json()["role"] == role
    return headers


def events(response):
    response.raise_for_status()
    assert response.headers["content-type"].startswith("text/event-stream")
    frame = {}
    for line in response.iter_lines():
        if not line:
            if "id" in frame:
                yield frame
            frame = {}
        elif line.startswith(("id: ", "event: ")):
            field, value = line.split(": ", 1)
            frame[field] = value
        elif line.startswith("data: ") and line != "data: [DONE]":
            frame.update(json.loads(line.removeprefix("data: ")))


def chat(client, headers, message):
    return list(events(client.post(PREFIX + "/chat", headers=headers,
                                   json={"request_id": str(uuid4()), "message": message})))


def verify_rag(client, headers):
    body = {"request_id": str(uuid4()), "message": "D2E-HOLD " + QUESTION}
    with client.stream("POST", PREFIX + "/chat", headers=headers, json=body) as response:
        first = next(events(response))
    location = PREFIX + "/runs/" + first["run_id"]
    reconnected = {**headers, "Last-Event-ID": first["id"]}
    replayed = list(events(client.get(location + "/events", headers=reconnected)))
    assert [frame["seq"] for frame in replayed] == list(range(first["seq"] + 1, replayed[-1]["seq"] + 1))
    assert replayed[-1]["event"] == "done"
    assert any(frame["event"] == "delta" for frame in replayed)
    status = client.get(location, headers=headers).raise_for_status().json()
    assert status["status"] == "completed" and MARKER in status["result"]["answer"]
    assert status["result"]["citations"]
    again = client.post(PREFIX + "/chat", headers=headers, json={**body, "conversation_id": status["conversation_id"]})
    assert again.headers["x-run-id"] == first["run_id"]
    print("RAG marker/citation, SSE disconnect/replay, idempotent admission: OK")


def command(frame, **fields):
    return {"request_id": str(uuid4()), "run_id": frame["run_id"],
            "conversation_id": frame["payload"]["conversation_id"],
            "interrupt_id": frame["payload"]["interrupt_id"], **fields}


def finish(a, b, alice, operator, paused):
    body = command(paused, kind="tool_approval", decisions=[{"type": "approve"}])
    run = body["run_id"]
    location = PREFIX + "/runs/" + run
    approval = PREFIX + "/approvals/" + run
    review_headers = {**operator, "X-Enterprise-Interrupt": body["interrupt_id"]}
    assert b.get(location, headers=operator).status_code == 404
    assert b.get(approval, headers={**alice, "X-Enterprise-Interrupt": body["interrupt_id"]}).status_code == 403
    assert b.get(approval, headers=review_headers).status_code == 200
    assert b.post(PREFIX + "/resume", headers=alice, json=body).status_code == 403
    assert a.post(PREFIX + "/resume", headers=operator, json=body).status_code == 409
    assert b.post(PREFIX + "/resume", headers=operator, json=body).status_code == 202
    order = list(events(b.get(location + "/events", headers={**alice, "Last-Event-ID": paused["id"]})))[-1]
    assert order["event"] == "interrupt" and order["payload"]["kind"] == "select_order"
    selection = command(order, kind="select_order", order_id="1001")
    assert b.post(PREFIX + "/resume", headers=operator, json=selection).status_code == 404
    assert list(events(b.post(PREFIX + "/resume", headers=alice, json=selection)))[-1]["event"] == "done"
    print("Admin-only approval, wrong-version denial, owner-only order selection, checkpoint resume: OK")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--a-port", type=int, default=int(os.getenv("DEMO_A_PORT", "18400")))
    parser.add_argument("--b-port", type=int, default=int(os.getenv("DEMO_B_PORT", "18401")))
    files = parser.add_mutually_exclusive_group()
    files.add_argument("--pause-file", type=Path)
    files.add_argument("--continue-from", type=Path)
    args = parser.parse_args()
    directory = Path(os.environ.get("DEMO_SECRETS_DIR", ".demo/secrets"))
    with (httpx.Client(base_url=f"http://127.0.0.1:{args.a_port}", timeout=60, trust_env=False) as a,
          httpx.Client(base_url=f"http://127.0.0.1:{args.b_port}", timeout=60, trust_env=False) as b):
        for client in (a, b):
            assert client.get("/readyz").raise_for_status().json()["ready"]
            assert client.get("/enterprise").raise_for_status().headers["content-type"].startswith("text/html")
            client.get("/enterprise-assets/enterprise.js").raise_for_status()
        alice = login(a, directory, "alice", "customer")
        customer = login(b, directory, "alice", "customer")
        operator = login(b, directory, "operator", "admin")
        assert a.get(PREFIX + "/ui/capabilities", headers=alice).json() == {"skill_configured": True, "approval_enabled": False}
        assert b.get(PREFIX + "/ui/capabilities", headers=customer).json() == {"skill_configured": True, "approval_enabled": True}
        print("A/B readiness, Enterprise Web and script, roles, Skills profile: OK")
        if args.continue_from:
            paused = json.loads(args.continue_from.read_text())
        else:
            verify_rag(a, alice)
            logistics = chat(a, alice, "D2D 查询订单1001的物流状态")
            assert logistics[-1]["event"] == "done"
            assert any(frame["event"] == "tool" and frame["payload"]["name"] == "query_logistics" for frame in logistics)
            print("MCP logistics HTTP tool call: OK")
            paused = chat(b, customer, "D2D 我要退款，请让我选择订单")[-1]
            assert paused["event"] == "interrupt" and paused["payload"]["kind"] == "tool_approval"
        if args.pause_file:
            with os.fdopen(os.open(args.pause_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
                json.dump(paused, out)
            print("Approval pause persisted. Resume with --continue-from after restarting api-b.")
        else:
            finish(a, b, customer, operator, paused)


if __name__ == "__main__":
    main()
