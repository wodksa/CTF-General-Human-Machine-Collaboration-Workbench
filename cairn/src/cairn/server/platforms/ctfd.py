from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from cairn.server.platforms.base import (
    ContainerStartResult,
    PlatformChallenge,
    SubmitResult,
    normalize_track,
)

MAX_ATTACHMENT_BYTES = 30 * 1024 * 1024


def _build_client(config: dict[str, Any]) -> tuple[httpx.Client, str]:
    base_url = str(config.get("url") or "").strip().rstrip("/")
    if not base_url:
        raise ValueError("CTFd 平台地址 (url) 不能为空")
    headers = {
        "User-Agent": "Cairn-CTF-Workbench/2.0",
        "Accept": "application/json",
    }
    token = str(config.get("token") or "").strip()
    cookie = str(config.get("cookie") or "").strip()
    if token:
        headers["Authorization"] = f"Token {token}"
    if cookie:
        headers["Cookie"] = cookie
    return httpx.Client(headers=headers, timeout=20.0, follow_redirects=True, verify=False), base_url


def _fetch_csrf_nonce(client: httpx.Client, base_url: str) -> str:
    try:
        resp = client.get(f"{base_url}/challenges")
        m = re.search(r"csrfNonce['\"]?\s*[:=]\s*['\"]([a-fA-F0-9]{16,128})['\"]", resp.text)
        if m:
            return m.group(1)
    except Exception:
        pass
    return ""


def sync_ctfd_challenges(config: dict[str, Any]) -> list[PlatformChallenge]:
    client, base_url = _build_client(config)
    results: list[PlatformChallenge] = []
    try:
        resp = client.get(f"{base_url}/api/v1/challenges")
        resp.raise_for_status()
        payload = resp.json()
        items = payload.get("data") if isinstance(payload, dict) else []
        if not isinstance(items, list):
            return results

        for item in items:
            if not isinstance(item, dict) or item.get("solved_by_me"):
                continue
            cid = str(item.get("id") or "")
            if not cid:
                continue
            detail = item
            try:
                dresp = client.get(f"{base_url}/api/v1/challenges/{cid}")
                if dresp.is_success:
                    dp = dresp.json()
                    if isinstance(dp, dict) and isinstance(dp.get("data"), dict):
                        detail = dp["data"]
            except Exception:
                pass

            title = str(detail.get("name") or item.get("name") or f"Challenge-{cid}").strip()
            category = str(detail.get("category") or item.get("category") or "").strip()
            desc = str(detail.get("description") or "").strip()
            conn_info = str(detail.get("connection_info") or "").strip()
            value = detail.get("value") or item.get("value") or ""

            origin_parts = [f"题目：{title}（分类：{category or '未分类'}，分值：{value}）"]
            if conn_info:
                origin_parts.append(f"靶机连接：{conn_info}")
            if desc:
                origin_parts.append(f"题目描述：\n{desc}")

            hints: list[str] = []
            for h in detail.get("hints") or []:
                if isinstance(h, dict) and h.get("content"):
                    hints.append(str(h["content"]))

            downloaded: list[tuple[str, bytes]] = []
            att_urls: list[str] = []
            for fref in detail.get("files") or []:
                if not isinstance(fref, str) or not fref.strip():
                    continue
                full_url = urljoin(base_url + "/", fref.lstrip("/"))
                att_urls.append(full_url)
                try:
                    fresp = client.get(full_url)
                    if fresp.is_success and 0 < len(fresp.content) <= MAX_ATTACHMENT_BYTES:
                        fname = Path(urlparse(full_url).path).name or f"file_{cid}"
                        downloaded.append((fname, fresp.content))
                except Exception:
                    pass

            results.append(
                PlatformChallenge(
                    external_id=cid,
                    title=title,
                    track=normalize_track(category),
                    origin="\n".join(origin_parts),
                    goal=f"解出题目「{title}」并获取真实 Flag",
                    hints=hints,
                    attachment_urls=att_urls,
                    downloaded_files=downloaded,
                    extra={"category": category, "value": value, "connection_info": conn_info},
                )
            )
    finally:
        client.close()
    return results


def submit_ctfd_flag(config: dict[str, Any], challenge_id: str, flag: str) -> SubmitResult:
    if not challenge_id:
        return SubmitResult(status="unsupported", message="本题未绑定 CTFd 题目 ID，请手动提交")
    client, base_url = _build_client(config)
    try:
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if not config.get("token") and config.get("cookie"):
            nonce = _fetch_csrf_nonce(client, base_url)
            if nonce:
                headers["CSRF-Token"] = nonce
        cid_val: Any = int(challenge_id) if challenge_id.isdigit() else challenge_id
        resp = client.post(
            f"{base_url}/api/v1/challenges/attempt",
            headers=headers,
            json={"challenge_id": cid_val, "submission": flag},
        )
        if resp.status_code == 429:
            return SubmitResult(status="failed", message="CTFd 触发频率限制 (429)")
        if resp.status_code in (401, 403):
            return SubmitResult(status="failed", message=f"CTFd 鉴权失败 ({resp.status_code})，请更新 Token/Cookie")
        data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
        inner = data.get("data") if isinstance(data, dict) and isinstance(data.get("data"), dict) else {}
        st = str(inner.get("status") or "").lower()
        msg = str(inner.get("message") or data.get("message") or resp.text[:200])
        if st in ("correct", "already_solved"):
            return SubmitResult(status="correct", message=msg or "Correct")
        if st == "incorrect":
            return SubmitResult(status="wrong", message=msg or "Incorrect")
        if st == "ratelimited":
            return SubmitResult(status="failed", message=f"频率受限: {msg}")
        return SubmitResult(status="failed", message=f"CTFd 返回未知状态 ({resp.status_code}): {msg}")
    except Exception as exc:
        return SubmitResult(status="failed", message=f"CTFd 提交异常: {exc}")
    finally:
        client.close()


def start_ctfd_container(_config: dict[str, Any], _challenge_id: str) -> ContainerStartResult:
    return ContainerStartResult(
        ok=False,
        message="标准 CTFd 无统一动态容器接口（若使用 CTFd-Whale/定制插件，可切换为「共享浏览器 CDP 模式」嗅探开靶机接口）。",
    )
