from __future__ import annotations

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


def _build_client(config: dict[str, Any]) -> tuple[httpx.Client, str, str]:
    base_url = str(config.get("url") or "").strip().rstrip("/")
    game_id = str(config.get("game_id") or "").strip()
    if not base_url:
        raise ValueError("GZCTF 平台地址 (url) 不能为空")
    if not game_id:
        raise ValueError("GZCTF 比赛 ID (game_id) 不能为空")
    headers = {
        "User-Agent": "Cairn-CTF-Workbench/2.0",
        "Accept": "application/json",
    }
    cookie = str(config.get("cookie") or "").strip()
    if cookie:
        headers["Cookie"] = cookie
    return httpx.Client(headers=headers, timeout=20.0, follow_redirects=True, verify=False), base_url, game_id


def sync_gzctf_challenges(config: dict[str, Any]) -> list[PlatformChallenge]:
    client, base_url, game_id = _build_client(config)
    results: list[PlatformChallenge] = []
    try:
        resp = client.get(f"{base_url}/api/game/{game_id}/details")
        resp.raise_for_status()
        data = resp.json()
        challenges_map = data.get("challenges") if isinstance(data, dict) else {}
        if not isinstance(challenges_map, dict):
            return results

        for category, items in challenges_map.items():
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict) or item.get("solved"):
                    continue
                cid = str(item.get("id") or "")
                if not cid:
                    continue
                detail = item
                try:
                    dresp = client.get(f"{base_url}/api/game/{game_id}/challenges/{cid}")
                    if dresp.is_success:
                        dp = dresp.json()
                        if isinstance(dp, dict):
                            detail = dp
                except Exception:
                    pass

                title = str(detail.get("title") or item.get("title") or f"GZ-{cid}").strip()
                desc = str(detail.get("content") or detail.get("description") or "").strip()
                score = detail.get("score") or item.get("score") or ""
                ctx = detail.get("context") if isinstance(detail.get("context"), dict) else {}
                entry = str(ctx.get("instanceEntry") or "").strip()

                origin_parts = [f"题目：{title}（分类：{category}，分值：{score}）"]
                if entry:
                    origin_parts.append(f"靶机地址：{entry}")
                if desc:
                    origin_parts.append(f"题目描述：\n{desc}")

                hints = [str(h) for h in (detail.get("hints") or []) if h]
                downloaded: list[tuple[str, bytes]] = []
                att_urls: list[str] = []
                att_url = ctx.get("url")
                if isinstance(att_url, str) and att_url.strip():
                    full_url = urljoin(base_url + "/", att_url.lstrip("/"))
                    att_urls.append(full_url)
                    try:
                        fresp = client.get(full_url)
                        if fresp.is_success and 0 < len(fresp.content) <= MAX_ATTACHMENT_BYTES:
                            fname = Path(urlparse(full_url).path).name or f"attachment_{cid}"
                            downloaded.append((fname, fresp.content))
                    except Exception:
                        pass

                results.append(
                    PlatformChallenge(
                        external_id=cid,
                        title=title,
                        track=normalize_track(str(category)),
                        origin="\n".join(origin_parts),
                        goal=f"解出题目「{title}」并获取真实 Flag",
                        hints=hints,
                        attachment_urls=att_urls,
                        downloaded_files=downloaded,
                        extra={"category": category, "score": score, "game_id": game_id, "instanceEntry": entry},
                    )
                )
    finally:
        client.close()
    return results


def start_gzctf_container(config: dict[str, Any], challenge_id: str) -> ContainerStartResult:
    if not challenge_id:
        return ContainerStartResult(ok=False, message="本题未绑定 GZCTF 题目 ID")
    client, base_url, game_id = _build_client(config)
    try:
        resp = client.post(f"{base_url}/api/game/{game_id}/challenges/{challenge_id}/container")
        if not resp.is_success:
            return ContainerStartResult(ok=False, message=f"GZCTF 启动容器失败 ({resp.status_code}): {resp.text[:200]}")
        data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
        entry = str(data.get("entry") or data.get("instanceEntry") or "").strip()
        if not entry and data.get("ip") and data.get("port"):
            entry = f"{data['ip']}:{data['port']}"
        return ContainerStartResult(ok=bool(entry), address=entry, message="容器已启动" if entry else str(data)[:200])
    except Exception as exc:
        return ContainerStartResult(ok=False, message=f"GZCTF 容器请求异常: {exc}")
    finally:
        client.close()


def submit_gzctf_flag(config: dict[str, Any], challenge_id: str, flag: str) -> SubmitResult:
    if not challenge_id:
        return SubmitResult(status="unsupported", message="本题未绑定 GZCTF 题目 ID，请手动提交")
    client, base_url, game_id = _build_client(config)
    try:
        resp = client.post(
            f"{base_url}/api/game/{game_id}/challenges/{challenge_id}",
            json={"flag": flag},
        )
        if resp.status_code in (401, 403):
            return SubmitResult(status="failed", message=f"GZCTF 登录态失效 ({resp.status_code})，请刷新 Cookie")
        text = resp.text.strip()
        low = text.lower()
        if resp.is_success and ("accepted" in low or "correct" in low or text.isdigit()):
            # GZCTF may return submission ID int when queued; poll /status/{id} once if int
            if text.isdigit():
                sub_id = text
                try:
                    import time

                    for _ in range(5):
                        time.sleep(0.8)
                        sresp = client.get(f"{base_url}/api/game/{game_id}/challenges/{challenge_id}/status/{sub_id}")
                        st = sresp.text.strip().strip('"').lower()
                        if st == "accepted":
                            return SubmitResult(status="correct", message="GZCTF 验证通过 (Accepted)")
                        if st in ("wronganswer", "wrong", "cheatdetected"):
                            return SubmitResult(status="wrong", message=f"GZCTF 判定错误 ({st})")
                except Exception:
                    pass
                return SubmitResult(status="failed", message=f"GZCTF 已接收提交 #{sub_id}，等待人工核验结果")
            return SubmitResult(status="correct", message=text[:200])
        if "wrong" in low or "incorrect" in low or resp.status_code == 400:
            return SubmitResult(status="wrong", message=text[:200])
        return SubmitResult(status="failed", message=f"GZCTF 提交返回 ({resp.status_code}): {text[:200]}")
    except Exception as exc:
        return SubmitResult(status="failed", message=f"GZCTF 提交异常: {exc}")
    finally:
        client.close()
