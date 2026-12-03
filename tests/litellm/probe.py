"""Exercise the optional Proxy against the deterministic upstream."""
import json
import os
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def get(url):
    with urlopen(url, timeout=4) as response:
        return json.load(response)


def complete(gateway, model, message="normal"):
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": message}],
                       "max_tokens": 32}).encode()
    endpoint = f"http://{gateway}:14610/v1/chat/completions"
    try:
        headers = {"Content-Type": "application/json", "Authorization": "Bearer " + os.environ["LITELLM_MASTER_KEY"]}
        with urlopen(Request(endpoint, data=body, headers=headers), timeout=16) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        return error.code, json.load(error)


def run(gateway, provider):
    for _ in range(25):
        try:
            get(f"http://{gateway}:14610/health/liveliness")
            break
        except (URLError, ValueError):
            time.sleep(1)
    results = {}
    for model, message, expected in (
        ("fixture-primary", "normal", "synthetic-primary"),
        ("fixture-secondary", "normal", "synthetic-secondary"),
        ("fixture-primary", "fallback", "synthetic-secondary"),
        ("fixture-primary", "timeout", "synthetic-secondary"),
    ):
        status, output = complete(gateway, model, message)
        assert status == 200, output
        assert output["choices"][0]["message"]["content"] == expected, output
        assert output["usage"]["total_tokens"] == 15
        results[f"{model}/{message}"] = expected
    counts = get(f"http://{provider}:14611/stats")
    assert 1 <= counts["synthetic-primary:fallback"] <= 2, counts
    assert counts["synthetic-secondary:fallback"] == 1
    rpm = [complete(gateway, "fixture-limited", f"request {index}")[0] for index in range(3)]
    tpm = complete(gateway, "fixture-token-limited", "synthetic word " * 1000)[0]
    # Usage-based v2 rejects when the projected count reaches the configured cap.
    assert rpm == [200, 429, 429], rpm
    assert tpm == 429, tpm
    limiter_calls = get(f"http://{provider}:14611/stats")
    assert {key: value for key, value in limiter_calls.items() if key.startswith("synthetic-limited:")} == {
        "synthetic-limited:request 0": 1,
    }
    assert not any(key.startswith("synthetic-token-limited:") for key in limiter_calls)
    print(json.dumps({"routes": results, "usage": {"total_tokens": 15}, "upstream_counts": counts,
                      "rpm_statuses": rpm, "tpm_status": tpm}, indent=2))


if __name__ == "__main__":
    run(*(sys.argv[1:] or ["127.0.0.1", "127.0.0.1"]))
