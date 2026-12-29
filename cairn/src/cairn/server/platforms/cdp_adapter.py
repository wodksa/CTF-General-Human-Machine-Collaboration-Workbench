from __future__ import annotations

import asyncio
import json
import re
import time
import urllib.request
from typing import Any

import websockets

from cairn.server.platforms.base import (
    ContainerStartResult,
    PlatformChallenge,
    SubmitResult,
    normalize_track,
)

CDP_HTTP_BASE = "http://127.0.0.1:9222"


def _cdp_list_pages() -> list[dict[str, Any]]:
    with urllib.request.urlopen(f"{CDP_HTTP_BASE}/json/list", timeout=3) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    return [t for t in data if isinstance(t, dict) and t.get("type") == "page" and t.get("webSocketDebuggerUrl")]


def _pick_page(target_url: str | None = None) -> dict[str, Any]:
    pages = _cdp_list_pages()
    if not pages:
        raise RuntimeError("共享浏览器没有打开的页面标签，请先启动共享浏览器")
    if target_url:
        host = re.sub(r"^https?://", "", target_url).split("/", 1)[0].lower()
        for p in pages:
            if host and host in str(p.get("url") or "").lower():
                return p
    # Prefer non-blank page
    for p in pages:
        u = str(p.get("url") or "")
        if u and not u.startswith(("about:", "chrome:", "devtools:")):
            return p
    return pages[0]


async def _cdp_call(ws, call_id: int, method: str, params: dict[str, Any] | None = None, timeout: float = 15.0) -> dict[str, Any]:
    await ws.send(json.dumps({"id": call_id, "method": method, "params": params or {}}))
    deadline = time.monotonic() + timeout
    while True:
        rem = max(0.1, deadline - time.monotonic())
        raw = await asyncio.wait_for(ws.recv(), timeout=rem)
        msg = json.loads(raw)
        if msg.get("id") == call_id:
            if "error" in msg:
                raise RuntimeError(str(msg["error"]))
            return msg.get("result") or {}


async def _cdp_eval_async(ws_url: str, js_expr: str, timeout: float = 20.0) -> Any:
    async with websockets.connect(ws_url, max_size=16 * 1024 * 1024) as ws:
        res = await _cdp_call(
            ws,
            1,
            "Runtime.evaluate",
            {
                "expression": js_expr,
                "awaitPromise": True,
                "returnByValue": True,
            },
            timeout=timeout,
        )
        if res.get("exceptionDetails"):
            raise RuntimeError(str(res["exceptionDetails"]))
        return (res.get("result") or {}).get("value")


def cdp_open_or_navigate(url: str) -> dict[str, Any]:
    page = _pick_page()
    ws_url = page["webSocketDebuggerUrl"]

    async def _go():
        async with websockets.connect(ws_url, max_size=8 * 1024 * 1024) as ws:
            await _cdp_call(ws, 1, "Page.enable")
            await _cdp_call(ws, 2, "Page.navigate", {"url": url})

    asyncio.run(_go())
    return {"id": page.get("id"), "url": url, "title": page.get("title", "")}


async def _sniff_cdp_async(target_url: str | None, wait_seconds: float) -> dict[str, Any]:
    page = _pick_page(target_url)
    ws_url = page["webSocketDebuggerUrl"]
    captured_reqs: dict[str, dict[str, Any]] = {}
    captured_order: list[str] = []

    async with websockets.connect(ws_url, max_size=16 * 1024 * 1024) as ws:
        cid = 1

        async def send_cmd(method: str, params: dict[str, Any] | None = None) -> int:
            nonlocal cid
            my_id = cid
            cid += 1
            await ws.send(json.dumps({"id": my_id, "method": method, "params": params or {}}))
            return my_id

        await send_cmd("Network.enable")
        await send_cmd("Page.enable")
        if target_url:
            await send_cmd("Page.navigate", {"url": target_url})
        else:
            await send_cmd("Page.reload", {"ignoreCache": False})

        end_at = time.monotonic() + wait_seconds
        while time.monotonic() < end_at:
            rem = max(0.05, end_at - time.monotonic())
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=rem)
            except asyncio.TimeoutError:
                break
            msg = json.loads(raw)
            method = msg.get("method")
            params = msg.get("params") or {}
            if method == "Network.requestWillBeSent":
                rtype = str(params.get("type") or "")
                req = params.get("request") or {}
                url = str(req.get("url") or "")
                if rtype in ("XHR", "Fetch") or "/api" in url.lower() or "challenge" in url.lower():
                    rid = str(params.get("requestId") or "")
                    if rid:
                        captured_reqs[rid] = {
                            "request_id": rid,
                            "method": req.get("method", "GET"),
                            "url": url,
                            "post_data": str(req.get("postData") or "")[:500],
                            "status": 0,
                            "mime": "",
                            "body_preview": "",
                        }
                        captured_order.append(rid)
            elif method == "Network.responseReceived":
                rid = str(params.get("requestId") or "")
                if rid in captured_reqs:
                    resp = params.get("response") or {}
                    captured_reqs[rid]["status"] = resp.get("status", 0)
                    captured_reqs[rid]["mime"] = str(resp.get("mimeType") or "")

        # Fetch JSON response bodies for captured XHR/Fetch calls (up to 12 most interesting)
        for rid in captured_order[:12]:
            entry = captured_reqs[rid]
            if "json" in entry["mime"].lower() or "/api" in entry["url"].lower():
                try:
                    res = await _cdp_call(ws, cid, "Network.getResponseBody", {"requestId": rid}, timeout=3.0)
                    cid += 1
                    body = str(res.get("body") or "")
                    entry["body_preview"] = body[:1200]
                except Exception:
                    pass

        # Extract current URL, title, and visible DOM snapshot
        dom_js = """
        (() => {
            const text = (document.body && document.body.innerText || '').slice(0, 6000);
            const links = Array.from(document.querySelectorAll('a[href]')).slice(0, 40).map(a => ({
                text: (a.innerText || '').trim().slice(0, 60),
                href: a.href
            }));
            return { url: location.href, origin: location.origin, title: document.title, text, links };
        })()
        """
        dom_res = await _cdp_call(
            ws,
            cid,
            "Runtime.evaluate",
            {"expression": dom_js, "returnByValue": True},
            timeout=5.0,
        )
        dom = (dom_res.get("result") or {}).get("value") or {}

    requests_list = [captured_reqs[rid] for rid in captured_order[:20]]
    return {
        "page_url": dom.get("url") or page.get("url", ""),
        "page_origin": dom.get("origin") or "",
        "page_title": dom.get("title") or page.get("title", ""),
        "captured_requests": requests_list,
        "dom_preview": str(dom.get("text") or "")[:3000],
    }


def _heuristic_discover(sniff: dict[str, Any]) -> dict[str, Any]:
    list_url = ""
    submit_url = ""
    container_url = ""
    for req in sniff.get("captured_requests") or []:
        u = str(req.get("url") or "")
        ul = u.lower()
        body = str(req.get("body_preview") or "")
        if not list_url and req.get("method") == "GET" and any(k in ul for k in ("challenge", "problem", "task", "game", "question")) and ("[" in body or "{" in body):
            list_url = u
        if not submit_url and any(k in ul for k in ("submit", "attempt", "flag")):
            submit_url = u
        if not container_url and any(k in ul for k in ("container", "instance", "docker", "env")):
            container_url = u
    return {
        "platform_name": sniff.get("page_title") or "Custom CTF Platform",
        "list_endpoint": {"method": "GET", "url": list_url},
        "submit_endpoint": {"method": "POST", "url_template": submit_url, "body_template": {"challenge_id": "{id}", "flag": "{flag}"}},
        "container_endpoint": {"method": "POST", "url_template": container_url},
        "id_field": "id",
        "title_field": "title",
        "category_field": "category",
        "desc_field": "description",
    }


def sniff_cdp_platform_with_llm(
    ai_profiles: dict[str, Any],
    *,
    target_url: str | None = None,
    wait_seconds: float = 3.0,
) -> dict[str, Any]:
    sniff = asyncio.run(_sniff_cdp_async(target_url, wait_seconds))
    discovered = _heuristic_discover(sniff)

    # Enhance with Decision Layer LLM if configured
    providers = ai_profiles.get("providers") or []
    pid = str(ai_profiles.get("triage_provider_id") or ai_profiles.get("default_provider_id") or "").strip()
    prov = next((p for p in providers if p.get("id") == pid), None) or (providers[0] if providers else None)
    model = str(ai_profiles.get("triage_model") or ai_profiles.get("default_model") or "").strip()
    if prov and model:
        from cairn.server.routers.ciscn import _extract_json_obj
        from cairn.server.routers.workbench import _call_wp_llm

        compact_reqs = [
            {
                "method": r["method"],
                "url": r["url"],
                "status": r["status"],
                "body_preview": r["body_preview"][:500],
            }
            for r in (sniff.get("captured_requests") or [])[:12]
        ]
        sys_p = (
            "你是 CTF 平台 API 逆向识别助手。根据从已登录浏览器抓取的 XHR/Fetch 流量和页面文本，"
            "严格只输出一个 JSON 对象描述该赛事平台的赛题列表接口、提交 Flag 接口与开容器接口：\n"
            '{"platform_name":"...","list_endpoint":{"method":"GET","url":"..."},'
            '"submit_endpoint":{"method":"POST","url_template":"...","body_template":{"challenge_id":"{id}","flag":"{flag}"}},'
            '"container_endpoint":{"method":"POST","url_template":"..."},'
            '"id_field":"id","title_field":"title","category_field":"category","desc_field":"description",'
            '"notes":"简短中文说明识别到的平台类型与接口情况"}'
        )
        usr_p = (
            f"当前页面：{sniff['page_url']} ({sniff['page_title']})\n\n"
            f"抓取到的 XHR/Fetch：\n{json.dumps(compact_reqs, ensure_ascii=False, indent=2)}\n\n"
            f"页面文本摘要：\n{sniff['dom_preview'][:1800]}"
        )
        try:
            raw = _call_wp_llm(prov, model, sys_p, usr_p)
            parsed = _extract_json_obj(raw)
            if isinstance(parsed, dict):
                discovered.update(parsed)
        except Exception as exc:
            discovered["llm_note"] = f"LLM 辅助识别回退启发式: {exc}"

    return {
        "page_url": sniff["page_url"],
        "page_title": sniff["page_title"],
        "captured_count": len(sniff["captured_requests"]),
        "captured_requests": [
            {"method": r["method"], "url": r["url"], "status": r["status"], "mime": r["mime"]}
            for r in sniff["captured_requests"]
        ],
        "discovered": discovered,
    }


def _flatten_challenge_dicts(obj: Any, out: list[dict[str, Any]], depth: int = 0) -> None:
    if depth > 5 or len(out) > 200:
        return
    if isinstance(obj, list):
        for el in obj:
            if isinstance(el, dict) and any(k in el for k in ("title", "name", "challenge_name")):
                out.append(el)
            else:
                _flatten_challenge_dicts(el, out, depth + 1)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, (list, dict)):
                _flatten_challenge_dicts(v, out, depth + 1)


def sync_cdp_challenges(config: dict[str, Any]) -> list[PlatformChallenge]:
    discovered = config.get("discovered") if isinstance(config.get("discovered"), dict) else {}
    list_ep = discovered.get("list_endpoint") if isinstance(discovered.get("list_endpoint"), dict) else {}
    list_url = str(list_ep.get("url") or "").strip()
    target_url = str(config.get("url") or "").strip() or None
    page = _pick_page(target_url)
    ws_url = page["webSocketDebuggerUrl"]

    raw_items: list[dict[str, Any]] = []
    if list_url:
        js = f"""
        (async () => {{
            const resp = await fetch({json.dumps(list_url)}, {{ credentials: 'include' }});
            const text = await resp.text();
            try {{ return {{ ok: resp.ok, status: resp.status, json: JSON.parse(text) }}; }}
            catch (e) {{ return {{ ok: resp.ok, status: resp.status, text: text.slice(0, 4000) }}; }}
        }})()
        """
        res = asyncio.run(_cdp_eval_async(ws_url, js))
        if isinstance(res, dict) and res.get("json") is not None:
            _flatten_challenge_dicts(res["json"], raw_items)

    # Fallback: extract visible challenge cards directly from DOM if API wasn't sniffed yet
    if not raw_items:
        dom_js = """
        (() => {
            const cards = [];
            const els = document.querySelectorAll('[class*="challenge"], [class*="problem"], [class*="card"], tr');
            let idx = 1;
            for (const el of els) {
                const txt = (el.innerText || '').trim();
                if (txt.length >= 4 && txt.length <= 280) {
                    const firstLine = txt.split('\\n')[0].trim();
                    if (firstLine.length >= 2 && firstLine.length <= 80) {
                        cards.push({ id: String(idx++), title: firstLine, description: txt });
                    }
                }
                if (cards.length >= 40) break;
            }
            return cards;
        })()
        """
        dom_cards = asyncio.run(_cdp_eval_async(ws_url, dom_js))
        if isinstance(dom_cards, list):
            raw_items = [c for c in dom_cards if isinstance(c, dict)]

    id_f = str(discovered.get("id_field") or "id")
    title_f = str(discovered.get("title_field") or "title")
    cat_f = str(discovered.get("category_field") or "category")
    desc_f = str(discovered.get("desc_field") or "description")

    results: list[PlatformChallenge] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw_items, 1):
        cid = str(item.get(id_f) or item.get("id") or item.get("cid") or idx)
        if cid in seen_ids:
            continue
        seen_ids.add(cid)
        title = str(item.get(title_f) or item.get("title") or item.get("name") or f"Task-{cid}").strip()
        category = str(item.get(cat_f) or item.get("category") or item.get("type") or item.get("tag") or "").strip()
        desc = str(item.get(desc_f) or item.get("description") or item.get("content") or item.get("desc") or "").strip()
        conn = str(item.get("connection_info") or item.get("url") or item.get("target") or "").strip()

        origin_parts = [f"题目：{title}" + (f"（分类：{category}）" if category else "")]
        if conn:
            origin_parts.append(f"靶机地址：{conn}")
        if desc:
            origin_parts.append(f"题目描述：\n{desc}")

        results.append(
            PlatformChallenge(
                external_id=cid,
                title=title,
                track=normalize_track(category or title),
                origin="\n".join(origin_parts),
                goal=f"解出题目「{title}」并获取真实 Flag",
                extra={"raw_keys": list(item.keys())[:15], "category": category},
            )
        )
    return results


def submit_cdp_flag(config: dict[str, Any], challenge_id: str, flag: str) -> SubmitResult:
    discovered = config.get("discovered") if isinstance(config.get("discovered"), dict) else {}
    sub_ep = discovered.get("submit_endpoint") if isinstance(discovered.get("submit_endpoint"), dict) else {}
    url_tpl = str(sub_ep.get("url_template") or sub_ep.get("url") or "").strip()
    if not url_tpl:
        return SubmitResult(
            status="unsupported",
            message="尚未嗅探到提交 Flag 接口，请先在共享浏览器里打开比赛页点「嗅探当前页接口」，或在大屏手动复制提交。",
        )
    url = url_tpl.replace("{id}", str(challenge_id))
    method = str(sub_ep.get("method") or "POST").upper()
    body_tpl = sub_ep.get("body_template") if isinstance(sub_ep.get("body_template"), dict) else {"challenge_id": "{id}", "flag": "{flag}"}

    def _sub_val(v: Any) -> Any:
        if isinstance(v, str):
            if v == "{id}":
                return int(challenge_id) if str(challenge_id).isdigit() else str(challenge_id)
            return v.replace("{id}", str(challenge_id)).replace("{flag}", flag)
        return v

    body_obj = {k: _sub_val(v) for k, v in body_tpl.items()}
    page = _pick_page(str(config.get("url") or "").strip() or None)
    ws_url = page["webSocketDebuggerUrl"]
    js = f"""
    (async () => {{
        const resp = await fetch({json.dumps(url)}, {{
            method: {json.dumps(method)},
            credentials: 'include',
            headers: {{ 'Content-Type': 'application/json', 'Accept': 'application/json' }},
            body: JSON.stringify({json.dumps(body_obj)})
        }});
        const text = await resp.text();
        return {{ ok: resp.ok, status: resp.status, text: text.slice(0, 800) }};
    }})()
    """
    try:
        res = asyncio.run(_cdp_eval_async(ws_url, js))
    except Exception as exc:
        return SubmitResult(status="failed", message=f"浏览器上下文提交失败: {exc}")

    text = str((res or {}).get("text") or "")
    low = text.lower()
    if any(k in low for k in ("captcha", "verify", "geetest", "turnstile", "验证码")):
        return SubmitResult(status="captcha", message=f"平台要求人机验证，已自动转交大屏人工提交: {text[:180]}")
    if any(k in low for k in ('"correct"', "accepted", "already_solved", "恭喜", "正确", "solved")):
        return SubmitResult(status="correct", message=text[:200])
    if any(k in low for k in ("incorrect", "wrong", "错误", "invalid flag", "fail")):
        return SubmitResult(status="wrong", message=text[:200])
    return SubmitResult(status="failed", message=f"提交返回未识别结果 (HTTP {(res or {}).get('status')}): {text[:200]}")


def start_cdp_container(config: dict[str, Any], challenge_id: str) -> ContainerStartResult:
    discovered = config.get("discovered") if isinstance(config.get("discovered"), dict) else {}
    ep = discovered.get("container_endpoint") if isinstance(discovered.get("container_endpoint"), dict) else {}
    url_tpl = str(ep.get("url_template") or ep.get("url") or "").strip()
    if not url_tpl:
        return ContainerStartResult(ok=False, message="尚未配置或嗅探到动态靶机启动接口")
    url = url_tpl.replace("{id}", str(challenge_id))
    method = str(ep.get("method") or "POST").upper()
    page = _pick_page(str(config.get("url") or "").strip() or None)
    js = f"""
    (async () => {{
        const resp = await fetch({json.dumps(url)}, {{
            method: {json.dumps(method)},
            credentials: 'include',
            headers: {{ 'Content-Type': 'application/json' }},
            body: JSON.stringify({{ challenge_id: {json.dumps(challenge_id)} }})
        }});
        return {{ ok: resp.ok, status: resp.status, text: (await resp.text()).slice(0, 800) }};
    }})()
    """
    try:
        res = asyncio.run(_cdp_eval_async(page["webSocketDebuggerUrl"], js))
    except Exception as exc:
        return ContainerStartResult(ok=False, message=f"浏览器上下文开靶机失败: {exc}")
    text = str((res or {}).get("text") or "")
    m = re.search(r"https?://[^\s\"'<>]+|\b(?:\d{1,3}\.){3}\d{1,3}:\d{2,5}\b", text)
    addr = m.group(0) if m else ""
    return ContainerStartResult(ok=bool(addr or (res or {}).get("ok")), address=addr, message=text[:240])
