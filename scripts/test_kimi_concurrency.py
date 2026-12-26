#!/opt/cairn-ciscn/Cairn/cairn/.venv/bin/python
"""8-way async concurrency & TTFT / 429 rate-limit benchmark for kimi-k3.2-flash."""
from __future__ import annotations

import asyncio
import json
import os
import statistics
import sys
import time
from pathlib import Path

import httpx


def load_env_file(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        os.environ.setdefault(k, v)


async def single_request(
    client: httpx.AsyncClient,
    idx: int,
    url: str,
    api_key: str,
    model: str,
) -> dict:
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "stream": True,
        "max_tokens": 256,
        "messages": [
            {
                "role": "system",
                "content": "You are a concise CTF assistant. Use the provided tool when asked to run a command.",
            },
            {
                "role": "user",
                "content": f"[Worker #{idx}] Decode base64 'Q0lTQ057b2t9' by calling run_python or giving a 1-line Python snippet.",
            },
        ],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "run_python",
                    "description": "Execute a short Python one-liner in the CTF sandbox.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "code": {"type": "string", "description": "Python code to execute"}
                        },
                        "required": ["code"],
                    },
                },
            }
        ],
        "tool_choice": "auto",
    }

    t0 = time.perf_counter()
    ttft = None
    status = None
    chunks = 0
    saw_tool_call = False
    saw_text = False
    error = None

    try:
        async with client.stream("POST", url, headers=headers, json=payload) as resp:
            status = resp.status_code
            if status != 200:
                body = (await resp.aread()).decode("utf-8", "replace")[:300]
                return {
                    "idx": idx,
                    "ok": False,
                    "status": status,
                    "rate_limited": status == 429,
                    "ttft": None,
                    "total": time.perf_counter() - t0,
                    "error": body,
                }
            async for line in resp.aiter_lines():
                if not line or not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    obj = json.loads(data)
                except json.JSONDecodeError:
                    continue
                choices = obj.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                has_token = bool(
                    delta.get("content")
                    or delta.get("reasoning_content")
                    or delta.get("tool_calls")
                )
                if has_token:
                    chunks += 1
                    if ttft is None:
                        ttft = time.perf_counter() - t0
                    if delta.get("tool_calls"):
                        saw_tool_call = True
                    if delta.get("content") or delta.get("reasoning_content"):
                        saw_text = True
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"

    total = time.perf_counter() - t0
    ok = (status == 200) and (chunks > 0) and (error is None)
    return {
        "idx": idx,
        "ok": ok,
        "status": status,
        "rate_limited": status == 429,
        "ttft": ttft,
        "total": total,
        "chunks": chunks,
        "tool_call": saw_tool_call,
        "text": saw_text,
        "error": error,
    }


async def main() -> int:
    load_env_file(Path("/opt/cairn-ciscn/configs/.env"))
    base_url = (
        os.environ.get("PI_BASE_URL")
        or os.environ.get("CODEX_BASE_URL")
        or os.environ.get("OPENAI_BASE_URL")
        or "https://api.example.com/v1"
    ).rstrip("/")
    api_key = (
        os.environ.get("PI_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
        or os.environ.get("ANTHROPIC_AUTH_TOKEN")
        or ""
    )
    model = (
        os.environ.get("PI_MODEL")
        or os.environ.get("CODEX_MODEL")
        or os.environ.get("ANTHROPIC_MODEL")
        or "kimi-k3.2-flash"
    )
    concurrency = int(sys.argv[1]) if len(sys.argv) > 1 else 8
    url = f"{base_url}/chat/completions"

    if not api_key:
        print("ERROR: API key not found in env or /opt/cairn-ciscn/configs/.env", file=sys.stderr)
        return 1

    print(f"=== Kimi Concurrency Benchmark ===")
    print(f"Endpoint   : {url}")
    print(f"Model      : {model}")
    print(f"Concurrency: {concurrency} parallel requests (stream + tool_calling)")
    print("-" * 60)

    t_start = time.perf_counter()
    timeout = httpx.Timeout(connect=15.0, read=90.0, write=30.0, pool=30.0)
    limits = httpx.Limits(max_connections=concurrency + 4, max_keepalive_connections=concurrency + 4)
    async with httpx.AsyncClient(timeout=timeout, limits=limits) as client:
        results = await asyncio.gather(
            *(single_request(client, i + 1, url, api_key, model) for i in range(concurrency))
        )
    wall = time.perf_counter() - t_start

    for r in results:
        ttft_s = f"{r['ttft']:.2f}s" if r["ttft"] is not None else "N/A"
        mode = "tool_call" if r.get("tool_call") else ("text" if r.get("text") else "empty")
        err_s = f" err={r['error']}" if r.get("error") else ""
        print(
            f"  [#{r['idx']:02d}] ok={str(r['ok']):5s} http={r['status']} "
            f"ttft={ttft_s:>6s} total={r['total']:.2f}s chunks={r.get('chunks', 0):3d} mode={mode}{err_s}"
        )

    ok_count = sum(1 for r in results if r["ok"])
    rl_count = sum(1 for r in results if r["rate_limited"])
    ttfts = [r["ttft"] for r in results if r["ttft"] is not None]
    totals = [r["total"] for r in results if r["ok"]]

    print("-" * 60)
    print(f"Success Rate : {ok_count}/{concurrency} ({ok_count / concurrency * 100:.1f}%)")
    print(f"429 RateLimit: {rl_count}")
    if ttfts:
        print(
            f"TTFT (s)     : avg={statistics.mean(ttfts):.2f}s  "
            f"min={min(ttfts):.2f}s  max={max(ttfts):.2f}s"
        )
    if totals:
        print(
            f"Total (s)    : avg={statistics.mean(totals):.2f}s  "
            f"min={min(totals):.2f}s  max={max(totals):.2f}s"
        )
    print(f"Wall Time    : {wall:.2f}s")
    return 0 if ok_count == concurrency else 2


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
