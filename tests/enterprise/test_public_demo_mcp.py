"""Exercise the Compose-facing MCP adapter over real HTTP."""
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

import httpx
import pytest


@pytest.mark.parametrize(("service", "tool"), [
    ("logistics", "query_logistics"),
    ("aftersales", "query_warranty"),
])
def test_demo_mcp_allows_service_hostname_and_rejects_unknown_hosts(service, tool):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]

    root = Path(__file__).resolve().parents[2]
    with subprocess.Popen([sys.executable, "-m", "demo.mcp", service], cwd=root,
                          env={**os.environ, "PORT": str(port)}) as process:
        try:
            headers = {"Host": f"{service}:{port}", "Accept": "application/json, text/event-stream"}
            initialize = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-03-26", "capabilities": {},
                "clientInfo": {"name": "local-demo-test", "version": "1"},
            }}
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=5) as client:
                deadline = time.monotonic() + 10
                while True:
                    try:
                        response = client.post("/mcp", headers=headers, json=initialize)
                        break
                    except httpx.ConnectError:
                        if process.poll() is not None or time.monotonic() >= deadline:
                            raise
                        time.sleep(0.1)

                assert response.status_code == 200
                headers["Mcp-Session-Id"] = response.headers["Mcp-Session-Id"]
                initialized = {"jsonrpc": "2.0", "method": "notifications/initialized"}
                assert client.post("/mcp", headers=headers, json=initialized).status_code == 202
                listing = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
                response = client.post("/mcp", headers=headers, json=listing)
                assert response.status_code == 200 and tool in response.text
                denied = client.post("/mcp", headers={**headers, "Host": "untrusted.example:8101"},
                                     json=initialize)
                assert denied.status_code == 421
        finally:
            process.terminate()
            process.wait(timeout=5)
