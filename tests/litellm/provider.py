"""Loopback-only by default, with deterministic OpenAI-compatible responses."""
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import sys
from threading import Lock
import time

counts = Counter()
lock = Lock()


class Fixture(BaseHTTPRequestHandler):
    def reply(self, code, value):
        payload = json.dumps(value).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        try:
            self.wfile.write(payload)
        except BrokenPipeError:
            pass

    def do_GET(self):
        if self.path == "/stats":
            with lock:
                snapshot = dict(counts)
            self.reply(200, snapshot)
        else:
            self.reply(404, {})

    def do_POST(self):
        if self.path != "/v1/chat/completions" or self.headers.get("Authorization") != "Bearer fixture-upstream-only":
            self.reply(404, {})
            return
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        model = request["model"]
        mode = request["messages"][-1]["content"]
        with lock:
            counts[f"{model}:{mode}"] += 1
        if model == "synthetic-primary" and mode == "fallback":
            self.reply(503, {"error": {"message": "synthetic outage", "type": "service_unavailable"}})
            return
        if model == "synthetic-primary" and mode == "timeout":
            time.sleep(4)
        self.reply(200, {"id": "synthetic", "object": "chat.completion", "created": 1700000000, "model": model,
                         "choices": [{"index": 0, "finish_reason": "stop",
                                      "message": {"role": "assistant", "content": model}}],
                         "usage": {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15}})


if __name__ == "__main__":
    ThreadingHTTPServer((sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1", 14611), Fixture).serve_forever()
