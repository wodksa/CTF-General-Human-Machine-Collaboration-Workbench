from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal


@dataclass
class PlatformChallenge:
    external_id: str
    title: str
    track: str = "auto"
    origin: str = ""
    goal: str = "获取并验证本题真实 Flag"
    hints: list[str] = field(default_factory=list)
    attachment_urls: list[str] = field(default_factory=list)
    downloaded_files: list[tuple[str, bytes]] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class SubmitResult:
    status: Literal["correct", "wrong", "failed", "captcha", "unsupported"]
    message: str = ""


@dataclass
class ContainerStartResult:
    ok: bool
    address: str = ""
    message: str = ""


def normalize_track(category: str) -> str:
    c = (category or "").strip().lower()
    if not c:
        return "auto"
    if any(k in c for k in ("web", "http", "站点", "网站")):
        return "web"
    if any(k in c for k in ("pwn", "binary", "二进制", "漏洞利用")):
        return "pwn"
    if any(k in c for k in ("crypto", "密码", "cipher", "rsa")):
        return "crypto"
    if any(k in c for k in ("rev", "逆向", "re")):
        if c == "re" or "rev" in c or "逆向" in c:
            return "reverse"
    if any(k in c for k in ("misc", "杂项", "forensic", "取证", "隐写", "流量", "osint")):
        return "misc"
    if any(k in c for k in ("ai", "ml", "llm", "智能", "模型")):
        return "ai"
    return "auto"
