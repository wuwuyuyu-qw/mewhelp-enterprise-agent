"""Enterprise Web UI HTTP contracts."""
from uuid import uuid4

import pytest

from tests.enterprise.test_service import COMPLAINT, frames, lab, login  # noqa: F401


@pytest.mark.parametrize("lab", [True], indirect=True)
async def test_approval_handoff_exposes_only_current_admin_summary(lab):
    client = lab.client
    alice, bob, admin = [await login(client, name) for name in ("alice", "bob", "operator")]
    sse = (await client.post("/api/enterprise/chat", headers=alice, json={
        "request_id": str(uuid4()), "message": COMPLAINT,
    })).raise_for_status()
    _, name, event = frames(sse)[-1]
    assert name == "approval"
    run = event["run_id"]
    payload = event["payload"]
    owner_path = f"/api/enterprise/runs/{run}"
    path = f"/api/enterprise/approvals/{run}"
    proof = {"X-Enterprise-Interrupt": payload["interrupt_id"]}

    assert (await client.get(path, headers=proof)).status_code == 401
    for customer in (alice, bob):
        assert (await client.get(path, headers={**customer, **proof})).status_code == 403
    assert (await client.get(path, headers={**admin, "X-Enterprise-Interrupt": "other"})).status_code == 404
    response = (await client.get(path, headers={**admin, **proof})).raise_for_status()
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"run_id": run, **payload}
    assert (await client.get(owner_path, headers=admin)).status_code == 404
    assert (await client.get(owner_path + "/events", headers=admin)).status_code == 404
    choice = {"run_id": run, "conversation_id": payload["conversation_id"], "interrupt_id": payload["interrupt_id"],
              "request_id": str(uuid4()), "kind": "tool_approval", "decisions": [{"type": "reject"}]}
    assert (await client.post("/api/enterprise/resume", headers=admin, json=choice)).status_code == 202
    assert (await client.get(path, headers={**admin, **proof})).status_code == 404


async def test_enterprise_page_and_assets_preserve_api_application(lab):
    client = lab.client
    page = (await client.get("/enterprise")).raise_for_status()
    assert "text/html" in page.headers["content-type"]
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert "/enterprise-assets/enterprise.js" in page.text
    assert (await client.get("/enterprise-assets/enterprise.js")).status_code == 200
    assert (await client.get("/enterprise-assets/enterprise.css")).status_code == 200
    assert (await client.get("/enterprise-assets/index.html")).status_code == 404
    assert (await client.get("/")).status_code == 404
    assert (await client.get("/docs")).status_code == 200
