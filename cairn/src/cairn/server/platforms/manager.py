from __future__ import annotations

from typing import Any

from fastapi import HTTPException

from cairn.server.platforms.base import ContainerStartResult, PlatformChallenge, SubmitResult
from cairn.server.platforms.cdp_adapter import (
    sniff_cdp_platform_with_llm,
    start_cdp_container,
    submit_cdp_flag,
    sync_cdp_challenges,
)
from cairn.server.platforms.ctfd import start_ctfd_container, submit_ctfd_flag, sync_ctfd_challenges
from cairn.server.platforms.gzctf import start_gzctf_container, submit_gzctf_flag, sync_gzctf_challenges


def assert_compliance(comp: dict[str, Any], operation: str) -> None:
    """Enforce 3-tier competition compliance switch:
    - manual: HARD BLOCK all platform operations (read / container / submit)
    - semi_auto: allow read & container, BLOCK submit
    - full_auto: allow read, container, submit
    """
    mode = str(comp.get("compliance_mode") or "manual").strip().lower()
    if mode == "manual":
        raise HTTPException(
            403,
            "当前赛事处于「纯手动安全模式 (manual)」，系统已硬性阻断一切对竞赛平台的自动化请求。如需使用平台同步/自动化，请在「赛事与平台设置」中切换合规档位。",
        )
    if mode == "semi_auto" and operation == "submit":
        raise HTTPException(
            403,
            "当前赛事处于「半自动模式 (semi_auto)」，禁止自动提交 Flag，请在大屏复制 Flag 后手动提交确认。",
        )


def sniff_cdp_platform(
    comp: dict[str, Any],
    ai_profiles: dict[str, Any],
    *,
    target_url: str | None = None,
    wait_seconds: float = 3.0,
) -> dict[str, Any]:
    assert_compliance(comp, "read")
    try:
        return sniff_cdp_platform_with_llm(ai_profiles, target_url=target_url, wait_seconds=wait_seconds)
    except Exception as exc:
        raise HTTPException(502, f"CDP 平台嗅探失败（请确认已启动共享浏览器并打开比赛页面）: {exc}") from exc


def sync_challenges_for_competition(comp: dict[str, Any]) -> list[PlatformChallenge]:
    assert_compliance(comp, "read")
    ptype = str(comp.get("platform_type") or "none").strip().lower()
    pc = dict(comp.get("platform_config") or {})
    try:
        if ptype == "ctfd":
            return sync_ctfd_challenges(pc)
        if ptype == "gzctf":
            return sync_gzctf_challenges(pc)
        if ptype == "cdp_browser":
            return sync_cdp_challenges(pc)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(502, f"同步平台赛题失败 ({ptype}): {exc}") from exc
    raise HTTPException(400, "当前赛事未配置平台类型（请先在赛事设置中选择 CTFd / GZCTF / 共享浏览器 CDP）")


def start_container_for_project(comp: dict[str, Any], meta: dict[str, Any], _title: str = "") -> ContainerStartResult:
    assert_compliance(comp, "container")
    ptype = str(comp.get("platform_type") or "none").strip().lower()
    pc = dict(comp.get("platform_config") or {})
    ext_id = str(meta.get("platform_challenge_id") or "").strip()
    if ptype == "ctfd":
        return start_ctfd_container(pc, ext_id)
    if ptype == "gzctf":
        return start_gzctf_container(pc, ext_id)
    if ptype == "cdp_browser":
        return start_cdp_container(pc, ext_id)
    return ContainerStartResult(ok=False, message="未配置平台类型")


def submit_flag_for_project(comp: dict[str, Any], meta: dict[str, Any], flag: str, _title: str = "") -> SubmitResult:
    assert_compliance(comp, "submit")
    ptype = str(comp.get("platform_type") or "none").strip().lower()
    pc = dict(comp.get("platform_config") or {})
    ext_id = str(meta.get("platform_challenge_id") or "").strip()
    if ptype == "ctfd":
        return submit_ctfd_flag(pc, ext_id, flag)
    if ptype == "gzctf":
        return submit_gzctf_flag(pc, ext_id, flag)
    if ptype == "cdp_browser":
        return submit_cdp_flag(pc, ext_id, flag)
    return SubmitResult(status="unsupported", message="未配置平台自动提交适配器")
