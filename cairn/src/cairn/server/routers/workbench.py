from __future__ import annotations

import io
import json
import os
import re
import subprocess
import tarfile
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import quote
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import docker
from docker.errors import DockerException
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, PlainTextResponse, Response
from pydantic import BaseModel

from cairn.server.db import get_conn
from cairn.server.routers.ciscn import (
    _call_triage_llm,
    _container_name,
    _extract_codex_traces,
    _extract_json_obj,
    _extract_pi_traces,
    _get_dispatcher_status,
    _get_docker_container,
    _list_container_workspace_files,
    _load_ai_profiles,
    _load_human_requests,
    _load_project_models,
    _project_upload_dir,
    _read_container_workspace_file,
    _resilient_ai_http,
    _safe_label,
    _save_human_requests,
    _save_project_models,
    generate_writeup as generate_rule_writeup,
)
from cairn.server.routers.export import _export_timeline, _load_project_data, format_export_timestamp
from cairn.server.services import (
    clear_project_reason,
    get_completion_intent_or_409,
    get_project_or_404,
    next_fact_id,
    next_hint_id,
    next_intent_id,
    next_project_id,
    utcnow,
)

router = APIRouter(prefix="/ciscn", tags=["workbench"])

DEFAULT_FLAG_REGEX = r"(?:CISCN|ciscn|flag|FLAG|ctf|CTF|DASCTF|QWB)\{[^}\r\n]{3,160}\}"

DEFAULT_WP_TEMPLATE = """# {title} WriteUp

> **赛事**：{competition} | **赛道**：{track} | **生成时间**：{generated_at}

## 一、题目信息
- **题目名称**：{title}
- **起点（Origin）**：{origin}
- **目标（Goal）**：{goal}

## 二、解题思路与关键发现
（请在此总结核心漏洞点、分析路径与关键突破）

## 三、关键步骤与验证过程
（按时间线清晰还原复现步骤）

## 四、完整利用 / 解题脚本
（附上可直接复现的 Exp / Solve 代码并简述用法）

## 五、获取到的 Flag
```text
{flag}
```
"""

PLACEHOLDER_FLAG_WORDS = (
    "example",
    "placeholder",
    "your_flag",
    "dummy",
    "fake_flag",
    "xxx",
    "flag_here",
    "test_flag",
)

VALID_TRACKS = ("auto", "web", "pwn", "crypto", "reverse", "misc", "ai")
VALID_PRIORITIES = ("high", "normal", "low")
VALID_COMPLIANCE_MODES = ("manual", "semi_auto", "full_auto")
VALID_PLATFORM_TYPES = ("none", "ctfd", "gzctf", "cdp_browser")

_TRACE_CACHE_LOCK = threading.Lock()
# container_name -> (fetched_mono, status, last_events)
_TRACE_CACHE: dict[str, tuple[float, str, list[dict[str, Any]]]] = {}
TRACE_CACHE_TTL = 4.0

_STORE_LOCK = threading.Lock()


def _base_dir() -> Path:
    return Path(os.environ.get("CAIRN_CISCN_ROOT", "/opt/cairn-ciscn"))


def _configs_dir() -> Path:
    d = _base_dir() / "configs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _writeups_dir() -> Path:
    d = _base_dir() / "writeups"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _submissions_dir() -> Path:
    d = _base_dir() / "submissions"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _read_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data
    except Exception:
        return default


def _write_json(path: Path, data: Any, *, chmod_600: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    if chmod_600:
        try:
            path.chmod(0o600)
        except OSError:
            pass


# ═══════════ 1. DYNAMIC CONCURRENCY LIMITS & HARDWARE ESTIMATOR ═══════════


class RuntimeLimitsIn(BaseModel):
    max_running_projects: int
    max_project_workers: int
    max_workers: int


def _read_host_hardware() -> dict[str, Any]:
    cpus = os.cpu_count() or 2
    total_kb = 0
    avail_kb = 0
    load_1m = 0.0
    try:
        load_1m = round(os.getloadavg()[0], 2)
    except (OSError, AttributeError):
        pass

    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        for line in meminfo.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("MemTotal:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    total_kb = int(parts[1])
            elif line.startswith("MemAvailable:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    avail_kb = int(parts[1])
    total_gb = round(total_kb / (1024 * 1024), 2) if total_kb else 8.0
    avail_gb = round(avail_kb / (1024 * 1024), 2) if avail_kb else round(total_gb * 0.6, 2)
    used_gb = round(max(0.0, total_gb - avail_gb), 2)

    running_containers = 0
    try:
        client = docker.from_env()
        try:
            running_containers = len(
                [c for c in client.containers.list() if (c.name or "").startswith("cairn-dispatch-")]
            )
        finally:
            client.close()
    except DockerException:
        pass

    return {
        "cpus": cpus,
        "load_1m": load_1m,
        "ram_total_gb": total_gb,
        "ram_avail_gb": avail_gb,
        "ram_used_gb": used_gb,
        "ram_used_pct": round((used_gb / total_gb) * 100, 1) if total_gb > 0 else 0.0,
        "running_cairn_containers": running_containers,
    }


def _load_runtime_limits() -> dict[str, int]:
    limits_file = _configs_dir() / "runtime_limits.json"
    raw = _read_json(limits_file, {})
    if not isinstance(raw, dict):
        raw = {}
    mrp = max(1, min(30, int(raw.get("max_running_projects", 4))))
    mpw = max(1, min(8, int(raw.get("max_project_workers", 2))))
    mw = max(1, min(64, int(raw.get("max_workers", 8))))
    mpw = min(mpw, mw)
    return {
        "max_running_projects": mrp,
        "max_project_workers": mpw,
        "max_workers": mw,
    }


def _evaluate_capacity(limits: dict[str, int], hw: dict[str, Any]) -> dict[str, Any]:
    # Empirically: host + server + shared browser ~ 1.1GB; each active challenge container ~ 0.35GB (shared COW layers);
    # each active Pi worker subprocess ~ 0.12GB (LLM calls are I/O-bound, local tools burst CPU).
    mrp = limits["max_running_projects"]
    mw = limits["max_workers"]
    est_ram_gb = round(1.1 + mrp * 0.35 + mw * 0.12, 2)
    total_gb = float(hw.get("ram_total_gb") or 8.0)
    cpus = max(1, int(hw.get("cpus") or 2))

    ram_ratio = est_ram_gb / total_gb if total_gb > 0 else 0.0
    cpu_ratio = mw / (cpus * 4.0)  # LLM workers are mostly network I/O bound (~4 workers per vCPU comfortable)

    recommended_projects = max(2, min(30, int(max(1.0, total_gb - 1.3) / 0.59)))
    recommended_workers = max(2, min(64, min(recommended_projects * 2, cpus * 5)))

    if ram_ratio >= 0.95 or est_ram_gb > total_gb:
        level = "overload"
        message = (
            f"过载警告：预计峰值内存 {est_ram_gb} GB 已接近或超出宿主机总内存 {total_gb} GB，"
            f"建议调回同时 ≤{recommended_projects} 题 / 全局 ≤{recommended_workers} 并发（迁移至 32GB 服务器可直接拉满）。"
        )
    elif ram_ratio >= 0.72 or cpu_ratio > 1.25:
        level = "warn"
        message = (
            f"高负载提示：预计峰值内存 {est_ram_gb} GB / {total_gb} GB（{cpus} 核），"
            "如果题目大量运行无头浏览器或本地爆破可能偏紧，请留意实时内存余量。"
        )
    else:
        level = "safe"
        message = (
            f"负载健康：预计峰值内存 {est_ram_gb} GB / {total_gb} GB（当前可用 {hw.get('ram_avail_gb')} GB，{cpus} 核），"
            f"当前宿主机推荐舒适档：{recommended_projects} 题并发 / {recommended_workers} 路 Worker。"
        )

    return {
        "est_ram_gb": est_ram_gb,
        "ram_ratio_pct": round(min(200.0, ram_ratio * 100), 1),
        "level": level,
        "message": message,
        "recommended_projects": recommended_projects,
        "recommended_workers": recommended_workers,
    }


@router.get("/runtime/limits")
def get_runtime_limits():
    limits = _load_runtime_limits()
    hw = _read_host_hardware()
    return {
        "limits": limits,
        "hardware": hw,
        "assessment": _evaluate_capacity(limits, hw),
    }


@router.put("/runtime/limits")
def set_runtime_limits(body: RuntimeLimitsIn):
    mrp = max(1, min(30, int(body.max_running_projects)))
    mw = max(1, min(64, int(body.max_workers)))
    mpw = max(1, min(8, min(int(body.max_project_workers), mw)))
    limits = {
        "max_running_projects": mrp,
        "max_project_workers": mpw,
        "max_workers": mw,
    }
    with _STORE_LOCK:
        _write_json(_configs_dir() / "runtime_limits.json", limits)
    hw = _read_host_hardware()
    return {
        "limits": limits,
        "hardware": hw,
        "assessment": _evaluate_capacity(limits, hw),
    }


# ═══════════ 2. COMPETITIONS & PROJECT METADATA ═══════════


class CompetitionIn(BaseModel):
    id: str | None = None
    name: str
    flag_regex: str = DEFAULT_FLAG_REGEX
    compliance_mode: str = "manual"
    platform_type: str = "none"
    platform_config: dict[str, Any] = {}
    wp_template: str = DEFAULT_WP_TEMPLATE


class ProjectMetaIn(BaseModel):
    competition_id: str | None = None
    track: str | None = None
    priority: str | None = None
    platform_challenge_id: str | None = None


def _default_competition() -> dict[str, Any]:
    return {
        "id": "default_ctf",
        "name": "通用 CTF 实战",
        "flag_regex": DEFAULT_FLAG_REGEX,
        "compliance_mode": "manual",
        "platform_type": "none",
        "platform_config": {},
        "wp_template": DEFAULT_WP_TEMPLATE,
        "created_at": utcnow(),
    }


def _load_competitions_store() -> dict[str, Any]:
    path = _configs_dir() / "competitions.json"
    data = _read_json(path, None)
    if not isinstance(data, dict) or not isinstance(data.get("competitions"), list) or not data["competitions"]:
        data = {
            "active_competition_id": "default_ctf",
            "competitions": [_default_competition()],
        }
        _write_json(path, data, chmod_600=True)
    return data


def _save_competitions_store(data: dict[str, Any]) -> None:
    _write_json(_configs_dir() / "competitions.json", data, chmod_600=True)


def _get_competition(comp_id: str) -> dict[str, Any]:
    store = _load_competitions_store()
    for c in store["competitions"]:
        if isinstance(c, dict) and c.get("id") == comp_id:
            return c
    return store["competitions"][0]


def _load_project_meta_store() -> dict[str, dict[str, Any]]:
    path = _configs_dir() / "project_meta.json"
    data = _read_json(path, {})
    return data if isinstance(data, dict) else {}


def _save_project_meta_store(data: dict[str, dict[str, Any]]) -> None:
    _write_json(_configs_dir() / "project_meta.json", data)


def _default_meta(comp_id: str = "default_ctf") -> dict[str, Any]:
    return {
        "competition_id": comp_id,
        "track": "auto",
        "priority": "normal",
        "difficulty": "",
        "difficulty_label": "",
        "auto_workers": 0,
        "auto_thinking": "",
        "auto_reason": "",
        "flag_status": "none",
        "candidate_flag": "",
        "confirmed_flag": "",
        "rejected_flags": [],
        "submit_message": "",
        "platform_challenge_id": "",
        "wp_status": "none",
        "wp_updated_at": "",
        "wp_error": "",
    }


def _get_project_meta(project_id: str) -> dict[str, Any]:
    store = _load_project_meta_store()
    entry = store.get(project_id)
    base = _default_meta()
    if isinstance(entry, dict):
        base.update(entry)
    return base


def _update_project_meta(project_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    with _STORE_LOCK:
        store = _load_project_meta_store()
        entry = _default_meta()
        if isinstance(store.get(project_id), dict):
            entry.update(store[project_id])
        entry.update(patch)
        store[project_id] = entry
        _save_project_meta_store(store)
        return entry


def _sanitize_competition_for_ui(comp: dict[str, Any]) -> dict[str, Any]:
    out = dict(comp)
    pc = dict(comp.get("platform_config") or {})
    # Never expose raw secrets unnecessarily, keep editable indicator
    if pc.get("token"):
        t = str(pc["token"])
        pc["token_masked"] = f"{t[:4]}...{t[-4:]}" if len(t) > 10 else "***"
    if pc.get("cookie"):
        c = str(pc["cookie"])
        pc["cookie_masked"] = f"{c[:8]}...({len(c)} chars)" if len(c) > 12 else "***"
    out["platform_config"] = pc
    return out


@router.get("/competitions")
def list_competitions():
    store = _load_competitions_store()
    return {
        "active_competition_id": store.get("active_competition_id", "default_ctf"),
        "competitions": [_sanitize_competition_for_ui(c) for c in store["competitions"]],
    }


@router.post("/competitions")
def upsert_competition(body: CompetitionIn):
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "赛事名称不能为空")
    try:
        re.compile(body.flag_regex or DEFAULT_FLAG_REGEX)
    except re.error as exc:
        raise HTTPException(400, f"Flag 正则语法错误: {exc}") from exc

    cm = body.compliance_mode.strip().lower()
    if cm not in VALID_COMPLIANCE_MODES:
        raise HTTPException(400, f"compliance_mode 必须是 {VALID_COMPLIANCE_MODES}")
    pt = body.platform_type.strip().lower()
    if pt not in VALID_PLATFORM_TYPES:
        raise HTTPException(400, f"platform_type 必须是 {VALID_PLATFORM_TYPES}")

    with _STORE_LOCK:
        store = _load_competitions_store()
        comps = list(store["competitions"])
        cid = (body.id or "").strip() or f"comp_{uuid.uuid4().hex[:8]}"
        existing = next((c for c in comps if c.get("id") == cid), None)

        merged_pc = dict(existing.get("platform_config") or {}) if existing else {}
        for k, v in (body.platform_config or {}).items():
            if k in ("token_masked", "cookie_masked"):
                continue
            # Keep existing secret if client sent masked placeholder or empty string on update
            if k in ("token", "cookie") and existing and (not v or "..." in str(v) or str(v) == "***"):
                continue
            merged_pc[k] = v

        entry = {
            "id": cid,
            "name": name,
            "flag_regex": (body.flag_regex or DEFAULT_FLAG_REGEX).strip(),
            "compliance_mode": cm,
            "platform_type": pt,
            "platform_config": merged_pc,
            "wp_template": (body.wp_template or DEFAULT_WP_TEMPLATE),
            "created_at": existing.get("created_at", utcnow()) if existing else utcnow(),
            "updated_at": utcnow(),
        }
        if existing:
            comps = [entry if c.get("id") == cid else c for c in comps]
        else:
            comps.append(entry)
        store["competitions"] = comps
        store["active_competition_id"] = cid
        _save_competitions_store(store)
        return _sanitize_competition_for_ui(entry)


@router.put("/competitions/{comp_id}/activate")
def activate_competition(comp_id: str):
    with _STORE_LOCK:
        store = _load_competitions_store()
        if not any(c.get("id") == comp_id for c in store["competitions"]):
            raise HTTPException(404, "赛事不存在")
        store["active_competition_id"] = comp_id
        _save_competitions_store(store)
    return {"active_competition_id": comp_id}


@router.delete("/competitions/{comp_id}", status_code=204)
def delete_competition(comp_id: str):
    if comp_id == "default_ctf":
        raise HTTPException(400, "默认赛事不可删除")
    with _STORE_LOCK:
        store = _load_competitions_store()
        comps = [c for c in store["competitions"] if c.get("id") != comp_id]
        if len(comps) == len(store["competitions"]):
            raise HTTPException(404, "赛事不存在")
        store["competitions"] = comps
        if store.get("active_competition_id") == comp_id:
            store["active_competition_id"] = comps[0]["id"]
        _save_competitions_store(store)
        # Reassign projects from deleted competition back to default_ctf so none become orphaned
        meta_store = _load_project_meta_store()
        changed = False
        for _pid, m in meta_store.items():
            if isinstance(m, dict) and m.get("competition_id") == comp_id:
                m["competition_id"] = "default_ctf"
                changed = True
        if changed:
            _save_project_meta_store(meta_store)


def cleanup_project_sidecar_state(project_id: str) -> None:
    """Remove sidecar metadata, model override, human requests, and cached WP when a project is deleted."""
    with _STORE_LOCK:
        meta_store = _load_project_meta_store()
        if project_id in meta_store:
            meta_store.pop(project_id, None)
            _save_project_meta_store(meta_store)
    pm = _load_project_models()
    if project_id in pm:
        pm.pop(project_id, None)
        _save_project_models(pm)
    hr = _load_human_requests()
    if project_id in hr:
        hr.pop(project_id, None)
        _save_human_requests(hr)
    wp_path = _writeups_dir() / f"{project_id}_WP.md"
    try:
        if wp_path.is_file():
            wp_path.unlink()
    except OSError:
        pass


@router.get("/projects/{project_id}/meta")
def get_project_meta(project_id: str):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)
    return _get_project_meta(project_id)


@router.put("/projects/{project_id}/meta")
def set_project_meta(project_id: str, body: ProjectMetaIn):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)
    patch: dict[str, Any] = {}
    if body.competition_id is not None and body.competition_id.strip():
        patch["competition_id"] = body.competition_id.strip()
    if body.track is not None:
        tr = body.track.strip().lower()
        if tr not in VALID_TRACKS:
            raise HTTPException(400, f"track 必须是 {VALID_TRACKS}")
        patch["track"] = tr
    if body.priority is not None:
        pr = body.priority.strip().lower()
        if pr not in VALID_PRIORITIES:
            raise HTTPException(400, f"priority 必须是 {VALID_PRIORITIES}")
        patch["priority"] = pr
    if body.platform_challenge_id is not None:
        patch["platform_challenge_id"] = body.platform_challenge_id.strip()
    return _update_project_meta(project_id, patch)


# ═══════════ 3. FLAG STATE MACHINE & AI TEMPLATE WRITEUP ENGINE ═══════════


class InternalFlagFoundIn(BaseModel):
    project_id: str
    from_facts: list[str] = []
    description: str = ""
    text: str = ""
    worker: str = ""
    is_complete: bool = False


class FlagConfirmIn(BaseModel):
    flag: str | None = None
    generate_wp: bool = True


class FlagRejectIn(BaseModel):
    note: str = ""
    flag: str | None = None


def _extract_candidate_flags(text: str, flag_regex: str, rejected: list[str]) -> list[str]:
    if not text:
        return []
    try:
        rx = re.compile(flag_regex or DEFAULT_FLAG_REGEX)
    except re.error:
        rx = re.compile(DEFAULT_FLAG_REGEX)
    found: list[str] = []
    rejected_set = {r.strip() for r in rejected if r}
    for m in rx.findall(text):
        val = (m[0] if isinstance(m, tuple) else m).strip()
        if not val or val in rejected_set:
            continue
        lower = val.lower()
        if any(w in lower for w in PLACEHOLDER_FLAG_WORDS):
            continue
        if val not in found:
            found.append(val)
    return found


def _collect_project_context_for_wp(project_id: str) -> dict[str, Any]:
    with get_conn() as conn:
        proj, facts, hints, intents, _ = _load_project_data(conn, project_id)
        timeline = _export_timeline(conn, project_id)
    meta = _get_project_meta(project_id)
    comp = _get_competition(meta.get("competition_id", "default_ctf"))
    facts_by_id = {f["id"]: f["description"] for f in facts}
    scripts: list[tuple[str, str]] = []
    client, container = _get_docker_container(project_id)
    if container is not None:
        try:
            for item in _list_container_workspace_files(container):
                rel = item["path"]
                if rel.startswith("attachments/"):
                    continue
                if item["size"] <= 64 * 1024 and Path(rel).suffix.lower() in (
                    ".py",
                    ".sh",
                    ".c",
                    ".cpp",
                    ".js",
                    ".rb",
                    ".go",
                    ".txt",
                    ".md",
                ):
                    try:
                        raw = _read_container_workspace_file(container, rel, max_bytes=64 * 1024)
                        scripts.append((rel, raw.decode("utf-8", errors="replace")))
                    except HTTPException:
                        pass
        finally:
            if client is not None:
                client.close()

    return {
        "proj": dict(proj),
        "meta": meta,
        "comp": comp,
        "origin": facts_by_id.get("origin", ""),
        "goal": facts_by_id.get("goal", ""),
        "facts": [dict(f) for f in facts if f["id"] not in ("origin", "goal")],
        "hints": [dict(h) for h in hints],
        "timeline": timeline,
        "scripts": scripts,
    }


def _render_fallback_template_wp(ctx: dict[str, Any]) -> str:
    proj = ctx["proj"]
    meta = ctx["meta"]
    comp = ctx["comp"]
    flag = meta.get("confirmed_flag") or meta.get("candidate_flag") or "（待补充）"
    facts_md = "\n\n".join(f"### `{f['id']}`\n{f['description']}" for f in ctx["facts"]) or "（暂无）"
    scripts_md = (
        "\n\n".join(
            f"### `{rel}`\n```{Path(rel).suffix.lstrip('.') or 'text'}\n{content.rstrip()}\n```"
            for rel, content in ctx["scripts"]
        )
        or "（无脚本）"
    )
    tpl = str(comp.get("wp_template") or DEFAULT_WP_TEMPLATE)
    replacements = {
        "{title}": str(proj.get("title") or proj.get("id")),
        "{competition}": str(comp.get("name") or "CTF"),
        "{track}": str(meta.get("track") or "auto").upper(),
        "{flag}": str(flag),
        "{origin}": str(ctx["origin"]),
        "{goal}": str(ctx["goal"]),
        "{facts}": facts_md,
        "{timeline}": ctx["timeline"].strip(),
        "{scripts}": scripts_md,
        "{generated_at}": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
    }
    rendered = tpl
    for k, v in replacements.items():
        rendered = rendered.replace(k, v)
    if "{facts}" not in tpl and ctx["facts"]:
        rendered += f"\n\n## 附录：关键事实记录\n{facts_md}\n"
    if "{scripts}" not in tpl and ctx["scripts"]:
        rendered += f"\n\n## 附录：解题脚本\n{scripts_md}\n"
    return rendered


def _call_wp_llm(provider: dict[str, Any], model: str, system_prompt: str, user_prompt: str) -> str:
    base_url = str(provider.get("base_url") or "").strip().rstrip("/")
    api_key = str(provider.get("api_key") or "").strip()
    api_type = str(provider.get("provider_api") or "openai-completions").strip()
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "User-Agent": "Cairn-Workbench-WP/1.0",
    }
    if "anthropic" in api_type:
        url = f"{base_url}/v1/messages" if not base_url.endswith("/v1") else f"{base_url}/messages"
        headers["anthropic-version"] = "2023-06-01"
        payload = {
            "model": model,
            "max_tokens": 4096,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_prompt}],
        }
    elif "responses" in api_type:
        url = f"{base_url}/responses"
        payload = {
            "model": model,
            "stream": False,
            "input": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
    else:
        url = f"{base_url}/chat/completions"
        payload = {
            "model": model,
            "temperature": 0.25,
            "max_tokens": 4096,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
    resp = _resilient_ai_http("POST", url, headers=headers, json_body=payload, timeout=25.0)
    if not (200 <= resp.status_code < 300):
        raise RuntimeError(f"WP LLM HTTP {resp.status_code}: {resp.text[:200]}")
    data = resp.json()
    if "anthropic" in api_type:
        parts = [b.get("text", "") for b in (data.get("content") or []) if isinstance(b, dict) and b.get("type") == "text"]
        return "\n".join(parts).strip()
    if "responses" in api_type:
        parts = []
        for item in data.get("output") or []:
            if isinstance(item, dict) and item.get("type") == "message":
                for c in item.get("content") or []:
                    if isinstance(c, dict) and c.get("text"):
                        parts.append(str(c["text"]))
        return "\n".join(parts).strip()
    choices = data.get("choices") or []
    if choices and isinstance(choices[0], dict):
        msg = choices[0].get("message") or {}
        text = str(msg.get("content") or "").strip()
        return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    raise RuntimeError("LLM returned empty WP response")


def _generate_ai_wp_worker(project_id: str) -> None:
    try:
        _update_project_meta(project_id, {"wp_status": "generating", "wp_error": ""})
        ctx = _collect_project_context_for_wp(project_id)
        profiles = _load_ai_profiles()
        providers = profiles.get("providers") or []
        pid = str(profiles.get("triage_provider_id") or profiles.get("default_provider_id") or "").strip()
        prov = next((p for p in providers if p.get("id") == pid), None) or (providers[0] if providers else None)
        model = str(profiles.get("triage_model") or profiles.get("default_model") or "").strip()
        if not model and prov and prov.get("models"):
            model = str(prov["models"][0])

        wp_md = ""
        if prov and model:
            comp = ctx["comp"]
            meta = ctx["meta"]
            proj = ctx["proj"]
            flag = meta.get("confirmed_flag") or meta.get("candidate_flag") or ""
            facts_txt = "\n\n".join(f"[{f['id']}]\n{f['description']}" for f in ctx["facts"])[:12000]
            scripts_txt = "\n\n".join(f"--- {rel} ---\n{content[:6000]}" for rel, content in ctx["scripts"])[:16000]
            hints_txt = "\n".join(f"- {h['creator']}: {h['content']}" for h in ctx["hints"])[:3000]
            system_prompt = (
                "你是资深 CTF 选手与技术文档作者。请严格依据下方提供的「WriteUp 模板」结构，"
                "结合真实解题事实图谱、时间线与利用脚本，用清晰专业的中文撰写一份可直接提交比赛评审的完整 Markdown WriteUp。"
                "严禁编造未出现的步骤或假代码；保留关键命令、载荷要点、完整可复现脚本与真实 Flag。直接输出最终 Markdown，不要用额外代码块包裹整篇文章。"
            )
            user_prompt = (
                f"### 目标 WriteUp 模板（请严格遵循其标题结构）：\n{comp.get('wp_template') or DEFAULT_WP_TEMPLATE}\n\n"
                f"### 题目基础信息\n- 赛事：{comp.get('name')}\n- 题名：{proj.get('title')}\n- 赛道：{meta.get('track')}\n"
                f"- 起点：{ctx['origin']}\n- 目标：{ctx['goal']}\n- 已确认 Flag：{flag}\n\n"
                f"### 人工提示\n{hints_txt or '无'}\n\n"
                f"### 已验证事实图谱\n{facts_txt or '无'}\n\n"
                f"### 解题时间线\n{ctx['timeline'][:6000]}\n\n"
                f"### 工作区脚本\n{scripts_txt or '无'}\n"
            )
            try:
                wp_md = _call_wp_llm(prov, model, system_prompt, user_prompt)
            except Exception as exc:
                _update_project_meta(project_id, {"wp_error": f"LLM 生成回退至模板填充: {exc}"})
                wp_md = _render_fallback_template_wp(ctx)
        else:
            wp_md = _render_fallback_template_wp(ctx)

        if not wp_md.strip():
            wp_md = _render_fallback_template_wp(ctx)

        out_path = _writeups_dir() / f"{project_id}_WP.md"
        out_path.write_text(wp_md, encoding="utf-8")
        _update_project_meta(
            project_id,
            {
                "wp_status": "ready",
                "wp_updated_at": utcnow(),
            },
        )
    except Exception as exc:
        _update_project_meta(project_id, {"wp_status": "failed", "wp_error": str(exc)[:300]})


def spawn_ai_wp_generation(project_id: str) -> None:
    t = threading.Thread(target=_generate_ai_wp_worker, args=(project_id,), daemon=True)
    t.start()


def _complete_project_in_db(project_id: str, from_facts: list[str], description: str, worker: str) -> None:
    with get_conn() as conn:
        proj = get_project_or_404(conn, project_id)
        if proj["status"] == "completed":
            return
        valid_ids = {
            r["id"]
            for r in conn.execute("SELECT id FROM facts WHERE project_id = ? AND id != 'goal'", (project_id,)).fetchall()
        }
        sources = [fid for fid in (from_facts or []) if fid in valid_ids]
        if not sources:
            sources = ["origin"] if "origin" in valid_ids else list(valid_ids)[:1]
        now = utcnow()
        iid = next_intent_id(conn, project_id)
        conn.execute(
            "INSERT INTO intents (id, project_id, to_fact_id, description, creator, worker, last_heartbeat_at, created_at, concluded_at) "
            "VALUES (?, ?, 'goal', ?, ?, ?, ?, ?, ?)",
            (iid, project_id, description or "Flag 已人工确认正确，任务完成", worker or "Human", worker or "Human", now, now, now),
        )
        for fid in sources:
            conn.execute(
                "INSERT OR IGNORE INTO intent_sources (intent_id, project_id, fact_id) VALUES (?, ?, ?)",
                (iid, project_id, fid),
            )
        conn.execute(
            "UPDATE projects SET status = 'completed', reason_worker = NULL, reason_trigger = NULL, "
            "reason_started_at = NULL, reason_last_heartbeat_at = NULL WHERE id = ?",
            (project_id,),
        )


@router.post("/internal/flag-found")
def internal_flag_found(body: InternalFlagFoundIn):
    with get_conn() as conn:
        proj = get_project_or_404(conn, body.project_id)
        all_fact_text = "\n".join(
            r["description"] for r in conn.execute("SELECT description FROM facts WHERE project_id = ?", (body.project_id,)).fetchall()
        )
    meta = _get_project_meta(body.project_id)
    comp = _get_competition(meta.get("competition_id", "default_ctf"))
    rejected = list(meta.get("rejected_flags") or [])

    combined = f"{body.text}\n{body.description}\n{all_fact_text}"
    flags = _extract_candidate_flags(combined, str(comp.get("flag_regex") or DEFAULT_FLAG_REGEX), rejected)
    flag = flags[0] if flags else ""

    if not body.is_complete:
        # Opportunistically surface candidate flag on War Room without interrupting ongoing reasoning
        if flag and meta.get("flag_status") in ("none", "marked_wrong", ""):
            _update_project_meta(
                body.project_id,
                {
                    "candidate_flag": flag,
                    "flag_status": "pending_confirm",
                    "flag_found_at": utcnow(),
                },
            )
        return {"action": "continue", "flag": flag}

    # Completion triggered!
    compliance = str(comp.get("compliance_mode") or "manual").lower()
    platform_type = str(comp.get("platform_type") or "none").lower()

    if flag and compliance == "full_auto" and platform_type != "none":
        from cairn.server.platforms.manager import submit_flag_for_project

        try:
            sub = submit_flag_for_project(comp, meta, flag, proj["title"])
            if sub.status == "correct":
                _update_project_meta(
                    body.project_id,
                    {
                        "candidate_flag": flag,
                        "confirmed_flag": flag,
                        "flag_status": "confirmed_correct",
                        "submit_message": sub.message or "平台自动提交验证通过！",
                        "flag_found_at": utcnow(),
                    },
                )
                spawn_ai_wp_generation(body.project_id)
                return {"action": "complete", "flag": flag, "submit_status": "correct", "message": sub.message}
            if sub.status == "wrong":
                if flag not in rejected:
                    rejected.append(flag)
                _update_project_meta(
                    body.project_id,
                    {
                        "candidate_flag": "",
                        "rejected_flags": rejected,
                        "flag_status": "marked_wrong",
                        "submit_message": sub.message or "平台判定 Flag 错误",
                    },
                )
                with get_conn() as conn:
                    hid = next_hint_id(conn, body.project_id)
                    conn.execute(
                        "INSERT INTO hints (id, project_id, content, creator, created_at) VALUES (?, ?, ?, ?, ?)",
                        (
                            hid,
                            body.project_id,
                            f"【平台自动交 Flag 失败】提交 `{flag}` 返回错误（{sub.message}）。请排除此假 Flag，继续排查真实 Flag！",
                            "PlatformAuto",
                            utcnow(),
                        ),
                    )
                return {"action": "reject_continue", "flag": flag, "submit_status": "wrong", "message": sub.message}
            # Submit failed / CAPTCHA / unsupported -> pause AI and escalate to War Room!
            _update_project_meta(
                body.project_id,
                {
                    "candidate_flag": flag,
                    "flag_status": "submit_failed",
                    "submit_message": sub.message or "自动提交失败或遇验证码，请在大屏手工提交并确认",
                    "pending_complete": {
                        "from_facts": body.from_facts,
                        "description": body.description,
                        "worker": body.worker,
                    },
                    "flag_found_at": utcnow(),
                },
            )
            with get_conn() as conn:
                conn.execute("UPDATE projects SET status = 'stopped' WHERE id = ?", (body.project_id,))
                conn.execute("UPDATE intents SET worker = NULL WHERE project_id = ? AND concluded_at IS NULL", (body.project_id,))
                clear_project_reason(conn, body.project_id)
            return {"action": "pause_for_human", "flag": flag, "submit_status": "failed", "message": sub.message}
        except Exception as exc:
            _update_project_meta(
                body.project_id,
                {
                    "candidate_flag": flag,
                    "flag_status": "submit_failed",
                    "submit_message": f"自动提交异常（已暂停等待人工处理）: {exc}",
                    "pending_complete": {
                        "from_facts": body.from_facts,
                        "description": body.description,
                        "worker": body.worker,
                    },
                    "flag_found_at": utcnow(),
                },
            )
            with get_conn() as conn:
                conn.execute("UPDATE projects SET status = 'stopped' WHERE id = ?", (body.project_id,))
                conn.execute("UPDATE intents SET worker = NULL WHERE project_id = ? AND concluded_at IS NULL", (body.project_id,))
                clear_project_reason(conn, body.project_id)
            return {"action": "pause_for_human", "flag": flag, "submit_status": "error"}

    # Manual / semi_auto / no platform: ALWAYS pause immediately when Flag found (zero token burn!) and alert War Room!
    _update_project_meta(
        body.project_id,
        {
            "candidate_flag": flag or body.description[:180],
            "flag_status": "pending_confirm",
            "submit_message": "AI 已提取到候选结果并自动暂停，请提交核验后点击「Flag 正确」或「Flag 错误」",
            "pending_complete": {
                "from_facts": body.from_facts,
                "description": body.description,
                "worker": body.worker,
            },
            "flag_found_at": utcnow(),
        },
    )
    with get_conn() as conn:
        conn.execute("UPDATE projects SET status = 'stopped' WHERE id = ?", (body.project_id,))
        conn.execute("UPDATE intents SET worker = NULL WHERE project_id = ? AND concluded_at IS NULL", (body.project_id,))
        clear_project_reason(conn, body.project_id)
    return {"action": "pause_for_human", "flag": flag}


@router.post("/projects/{project_id}/flag/confirm")
def confirm_project_flag(project_id: str, body: FlagConfirmIn):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)
    meta = _get_project_meta(project_id)
    flag = (body.flag or "").strip() or str(meta.get("candidate_flag") or meta.get("confirmed_flag") or "").strip()
    pending = meta.get("pending_complete") if isinstance(meta.get("pending_complete"), dict) else {}

    _complete_project_in_db(
        project_id,
        list(pending.get("from_facts") or []),
        str(pending.get("description") or f"Flag 已确认正确：{flag}"),
        str(pending.get("worker") or "Human"),
    )
    updated = _update_project_meta(
        project_id,
        {
            "candidate_flag": flag,
            "confirmed_flag": flag,
            "flag_status": "confirmed_correct",
            "submit_message": "已确认 Flag 正确（AK），正在自动按模板撰写 WriteUp...",
            "pending_complete": None,
        },
    )
    if body.generate_wp:
        spawn_ai_wp_generation(project_id)
    return {"project_id": project_id, "confirmed": True, "flag": flag, "meta": updated}


@router.post("/projects/{project_id}/flag/reject")
def reject_project_flag(project_id: str, body: FlagRejectIn):
    meta = _get_project_meta(project_id)
    bad_flag = (body.flag or "").strip() or str(meta.get("candidate_flag") or "").strip()
    rejected = list(meta.get("rejected_flags") or [])
    if bad_flag and bad_flag not in rejected:
        rejected.append(bad_flag)

    note = (body.note or "").strip()
    feedback = (
        f"【人工确认 Flag 错误】候选 Flag `{bad_flag}` 提交平台后判定无效。"
        + (f" 补充说明：{note}。" if note else "")
        + "请勿重复该结果，彻底复查漏洞利用链路或解密逻辑，继续找到真实 Flag！"
    )

    with get_conn() as conn:
        proj = get_project_or_404(conn, project_id)
        now = utcnow()
        if proj["status"] == "completed":
            # Reopen cleanly like /reopen
            try:
                completion = get_completion_intent_or_409(conn, project_id)
                source_rows = conn.execute(
                    "SELECT fact_id FROM intent_sources WHERE intent_id = ? AND project_id = ? ORDER BY rowid",
                    (completion["id"], project_id),
                ).fetchall()
                source_ids = [r["fact_id"] for r in source_rows] or ["origin"]
                fid = next_fact_id(conn, project_id)
                iid = next_intent_id(conn, project_id)
                conn.execute("DELETE FROM intents WHERE id = ? AND project_id = ?", (completion["id"], project_id))
                conn.execute("INSERT INTO facts (id, project_id, description) VALUES (?, ?, ?)", (fid, project_id, feedback))
                conn.execute(
                    "INSERT INTO intents (id, project_id, to_fact_id, description, creator, worker, last_heartbeat_at, created_at, concluded_at) "
                    "VALUES (?, ?, ?, 'external_feedback', 'Human', 'Human', ?, ?, ?)",
                    (iid, project_id, fid, now, now, now),
                )
                for sid in source_ids:
                    conn.execute(
                        "INSERT OR IGNORE INTO intent_sources (intent_id, project_id, fact_id) VALUES (?, ?, ?)",
                        (iid, project_id, sid),
                    )
            except HTTPException:
                pass
        hid = next_hint_id(conn, project_id)
        conn.execute(
            "INSERT INTO hints (id, project_id, content, creator, created_at) VALUES (?, ?, ?, 'Human', ?)",
            (hid, project_id, feedback, now),
        )
        clear_project_reason(conn, project_id)
        conn.execute("UPDATE projects SET status = 'active' WHERE id = ?", (project_id,))

    updated = _update_project_meta(
        project_id,
        {
            "candidate_flag": "",
            "confirmed_flag": "",
            "rejected_flags": rejected,
            "flag_status": "marked_wrong",
            "submit_message": f"已驳回错误 Flag `{bad_flag}`，AI 已恢复继续解题",
            "pending_complete": None,
        },
    )
    return {"project_id": project_id, "rejected": True, "resumed": True, "meta": updated}


@router.post("/projects/{project_id}/wp/generate")
def trigger_ai_wp_generation(project_id: str, sync: bool = Query(default=False)):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)
    if sync:
        _generate_ai_wp_worker(project_id)
        wp_path = _writeups_dir() / f"{project_id}_WP.md"
        return {
            "project_id": project_id,
            "wp_status": _get_project_meta(project_id).get("wp_status"),
            "markdown": wp_path.read_text(encoding="utf-8") if wp_path.is_file() else "",
        }
    spawn_ai_wp_generation(project_id)
    return {"project_id": project_id, "wp_status": "generating"}


@router.get("/projects/{project_id}/wp/ai")
def get_ai_wp(project_id: str):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)
    meta = _get_project_meta(project_id)
    wp_path = _writeups_dir() / f"{project_id}_WP.md"
    return {
        "project_id": project_id,
        "wp_status": meta.get("wp_status", "none"),
        "wp_updated_at": meta.get("wp_updated_at", ""),
        "wp_error": meta.get("wp_error", ""),
        "exists": wp_path.is_file(),
        "markdown": wp_path.read_text(encoding="utf-8") if wp_path.is_file() else "",
    }


def _extract_raw_session_jsonl(project_id: str) -> tuple[str, int]:
    """Extract raw AI session JSONL lines from the challenge's isolated Docker container
    (Pi Agent /tmp/cairn-pi/*/sessions/*.jsonl and Codex /home/kali/.codex/sessions/*.jsonl).
    Returns (merged_jsonl_text, session_file_count).
    """
    client, container = _get_docker_container(project_id)
    if container is None:
        return "", 0
    collected: list[tuple[str, bytes]] = []
    try:
        for arc_path, marker in (("/tmp/cairn-pi", "/sessions/"), ("/home/kali/.codex/sessions", "")):
            try:
                bits, _ = container.get_archive(arc_path)
            except DockerException:
                continue
            buf = io.BytesIO()
            for chunk in bits:
                buf.write(chunk)
            buf.seek(0)
            try:
                with tarfile.open(fileobj=buf, mode="r:*") as tf:
                    for member in tf.getmembers():
                        if not member.isfile() or not member.name.endswith(".jsonl"):
                            continue
                        if marker and marker not in member.name:
                            continue
                        f = tf.extractfile(member)
                        if f is not None:
                            collected.append((member.name, f.read()))
            except tarfile.TarError:
                continue
    finally:
        if client is not None:
            client.close()

    if not collected:
        return "", 0
    collected.sort(key=lambda item: item[0])
    lines_out: list[str] = []
    for _fname, raw in collected:
        for line in raw.decode("utf-8", errors="replace").splitlines():
            stripped = line.strip()
            if stripped:
                lines_out.append(stripped)
    return ("\n".join(lines_out) + ("\n" if lines_out else "")), len(collected)


def _attachment_header(filename: str) -> str:
    suffix = Path(filename).suffix
    stem = Path(filename).stem
    ascii_stem = re.sub(r"[^a-zA-Z0-9._-]", "_", stem).strip("_") or "cairn_export"
    ascii_name = f"{ascii_stem}{suffix}"
    encoded = quote(filename, safe="")
    return f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{encoded}'


@router.get("/projects/{project_id}/session-jsonl")
def download_project_session_jsonl(project_id: str, check: bool = Query(default=False)):
    with get_conn() as conn:
        proj = get_project_or_404(conn, project_id)
    content, file_count = _extract_raw_session_jsonl(project_id)
    if check:
        return {
            "project_id": project_id,
            "available": bool(content),
            "session_files": file_count,
            "bytes": len(content.encode("utf-8")),
        }
    if not content:
        raise HTTPException(404, "当前题目尚未产生 AI 会话日志（.jsonl），请等待 AI 启动执行后再下载")
    fname = f"{_safe_label(proj['title'])}_session.jsonl"
    return Response(
        content=content.encode("utf-8"),
        media_type="application/x-ndjson; charset=utf-8",
        headers={"Content-Disposition": _attachment_header(fname)},
    )


def _heuristic_auto_tune(title: str, origin: str, goal: str, attachments: list[str]) -> dict[str, Any]:
    blob = f"{title} {origin} {goal} {' '.join(attachments)}".lower()
    track = "auto"
    if any(k in blob for k in ("pwn", "libc", "elf", "rop", "heap", "stack", "glibc", "nc ", "canary", "seccomp", "ret2")):
        track = "pwn"
    elif any(k in blob for k in ("crypto", "rsa", "aes", "ecc", "cipher", "modulus", "prime", "hash", "ecdsa", "lcg", "密码")):
        track = "crypto"
    elif any(k in blob for k in ("reverse", "rev", "ida", "apk", "wasm", "pe32", "crackme", "upx", "逆向", ".exe")):
        track = "reverse"
    elif any(k in blob for k in ("onnx", "torch", ".pt", ".pth", "safetensors", "llm", "prompt", "model", "adversarial", "ai安全")):
        track = "ai"
    elif any(k in blob for k in ("misc", "pcap", "pcapng", "wireshark", "png", "jpg", "wav", "zip", "forensic", "隐写", "流量", "取证")):
        track = "misc"
    elif any(k in blob for k in ("http://", "https://", "web", "php", "flask", "node", "java", "sql", "jwt", "cookie", "api", "xss", "ssti")):
        track = "web"

    if track == "pwn":
        return {
            "track": "pwn",
            "difficulty": "hard",
            "difficulty_label": "深度攻坚",
            "difficulty_score": 7,
            "recommended_thinking": "xhigh",
            "recommended_workers": 3,
            "recommended_bootstrap": True,
            "priority": "normal",
            "reason": "自动识别为 Pwn 二进制题型，已自动分配高深度思考 (xhigh) 与 3 路并发探索。",
            "first_step_hint": "",
        }
    if track in ("reverse", "crypto", "ai"):
        return {
            "track": track,
            "difficulty": "medium",
            "difficulty_label": "中等深度",
            "difficulty_score": 6,
            "recommended_thinking": "high",
            "recommended_workers": 2,
            "recommended_bootstrap": True,
            "priority": "normal",
            "reason": f"自动识别为 {track.upper()} 题型，已自动分配 high 思考深度与 2 路并发。",
            "first_step_hint": "",
        }
    return {
        "track": track if track != "auto" else "web",
        "difficulty": "medium",
        "difficulty_label": "快速突破",
        "difficulty_score": 4,
        "recommended_thinking": "medium",
        "recommended_workers": 2,
        "recommended_bootstrap": True,
        "priority": "high",
        "reason": "自动识别为 Web/常规题型，优先高优快速验证突破（medium 思考 + 2 路并发）。",
        "first_step_hint": "",
    }


class AutoTuneIn(BaseModel):
    use_llm: bool = True
    force_track: str | None = None


@router.post("/projects/{project_id}/auto-tune")
def auto_tune_project(project_id: str, body: AutoTuneIn):
    """Automatically classify track & difficulty with the Decision Layer Brain (falling back to fast heuristics),
    then auto-configure track rules, thinking depth, per-project concurrency, and priority without manual tier picking."""
    with get_conn() as conn:
        proj = get_project_or_404(conn, project_id)
        facts = {
            r["id"]: r["description"]
            for r in conn.execute("SELECT id, description FROM facts WHERE project_id = ?", (project_id,)).fetchall()
        }
        hints = [
            r["content"]
            for r in conn.execute("SELECT content FROM hints WHERE project_id = ?", (project_id,)).fetchall()
        ]
    up_dir = _project_upload_dir(project_id)
    att_names = [f.name for f in up_dir.iterdir() if f.is_file()] if up_dir.is_dir() else []
    origin = facts.get("origin", "")
    goal = facts.get("goal", "")

    verdict = _heuristic_auto_tune(proj["title"], origin, goal, att_names)
    if body.force_track and body.force_track.strip().lower() in VALID_TRACKS and body.force_track.strip().lower() != "auto":
        verdict["track"] = body.force_track.strip().lower()
    source = "heuristic"

    # Immediately persist heuristic baseline (<5ms) so UI track badge & scheduler take effect right away
    _update_project_meta(
        project_id,
        {
            "track": verdict["track"],
            "priority": verdict.get("priority", "normal"),
            "difficulty": verdict["difficulty"],
            "difficulty_label": verdict["difficulty_label"],
            "auto_workers": verdict["recommended_workers"],
            "auto_thinking": verdict["recommended_thinking"],
            "auto_reason": verdict["reason"][:300],
        },
    )

    if body.use_llm:
        profiles = _load_ai_profiles()
        providers = profiles.get("providers") or []
        pid = str(profiles.get("triage_provider_id") or profiles.get("default_provider_id") or "").strip()
        prov = next((p for p in providers if p.get("id") == pid), None) or (providers[0] if providers else None)
        model = str(profiles.get("triage_model") or profiles.get("default_model") or "").strip()
        if prov and model:
            user_prompt = (
                f"题目名称：{proj['title']}\n"
                f"起点：{origin}\n"
                f"目标：{goal}\n"
                f"已有提示：{'; '.join(hints) or '无'}\n"
                f"附件：{', '.join(att_names) or '无'}\n"
                "请自动判断赛道题型、难度并给出最优思考深度与单题并发数。"
            )
            try:
                raw = _call_triage_llm(prov, model, user_prompt, timeout=15.0)
                parsed = _extract_json_obj(raw)
                if isinstance(parsed, dict):
                    tr = str(parsed.get("track") or verdict["track"]).strip().lower()
                    if tr in VALID_TRACKS and tr != "auto":
                        verdict["track"] = tr
                    diff = str(parsed.get("difficulty") or verdict["difficulty"]).strip().lower()
                    if diff in ("easy", "medium", "hard", "hell"):
                        verdict["difficulty"] = diff
                    th = str(parsed.get("recommended_thinking") or verdict["recommended_thinking"]).strip().lower()
                    if th in ("off", "low", "medium", "high", "xhigh"):
                        verdict["recommended_thinking"] = th
                    try:
                        verdict["recommended_workers"] = max(1, min(4, int(parsed.get("recommended_workers", verdict["recommended_workers"]))))
                    except Exception:
                        pass
                    verdict["difficulty_label"] = str(parsed.get("difficulty_label") or verdict["difficulty_label"])
                    verdict["reason"] = str(parsed.get("reason") or verdict["reason"])
                    verdict["first_step_hint"] = str(parsed.get("first_step_hint") or "").strip()
                    verdict["priority"] = "high" if diff in ("easy", "medium") else "normal"
                    if isinstance(parsed.get("recommended_bootstrap"), bool):
                        verdict["recommended_bootstrap"] = parsed["recommended_bootstrap"]
                    source = f"llm:{model}"
            except Exception:
                pass

    if body.force_track and body.force_track.strip().lower() in VALID_TRACKS and body.force_track.strip().lower() != "auto":
        verdict["track"] = body.force_track.strip().lower()

    # Persist auto-tuned metadata
    meta = _update_project_meta(
        project_id,
        {
            "track": verdict["track"],
            "priority": verdict.get("priority", "normal"),
            "difficulty": verdict["difficulty"],
            "difficulty_label": verdict["difficulty_label"],
            "auto_workers": verdict["recommended_workers"],
            "auto_thinking": verdict["recommended_thinking"],
            "auto_reason": verdict["reason"][:300],
        },
    )

    # Persist execution thinking depth override while keeping default/selected model
    profiles = _load_ai_profiles()
    pm = _load_project_models()
    existing_pm = pm.get(project_id) if isinstance(pm.get(project_id), dict) else {}
    exec_pid = str(existing_pm.get("provider_id") or profiles.get("default_provider_id") or "")
    exec_model = str(existing_pm.get("model") or profiles.get("default_model") or "")
    if exec_pid and exec_model:
        pm[project_id] = {
            **existing_pm,
            "provider_id": exec_pid,
            "model": exec_model,
            "thinking": verdict["recommended_thinking"],
            "updated_at": utcnow(),
        }
        _save_project_models(pm)

    # Persist bootstrap preference and optional DecisionBrain first-step hint
    with get_conn() as conn:
        if isinstance(verdict.get("recommended_bootstrap"), bool):
            conn.execute(
                "UPDATE projects SET bootstrap_enabled = ? WHERE id = ?",
                (1 if verdict["recommended_bootstrap"] else 0, project_id),
            )
        fsh = str(verdict.get("first_step_hint") or "").strip()
        if fsh and not any(fsh in h for h in hints):
            hid = next_hint_id(conn, project_id)
            conn.execute(
                "INSERT INTO hints (id, project_id, content, creator, created_at) VALUES (?, ?, ?, 'DecisionBrain', ?)",
                (hid, project_id, f"【决策大脑首步策略 · {verdict['track'].upper()} / {verdict['recommended_thinking']}】{fsh}", utcnow()),
            )

    return {
        "project_id": project_id,
        "source": source,
        "verdict": verdict,
        "meta": meta,
    }


@router.get("/competitions/{comp_id}/export-all")
def export_competition_bundle(comp_id: str):
    comp = _get_competition(comp_id)
    meta_store = _load_project_meta_store()
    with get_conn() as conn:
        rows = conn.execute("SELECT id, title, status, created_at FROM projects ORDER BY created_at").fetchall()

    matched = []
    for r in rows:
        m = meta_store.get(r["id"]) or {}
        if (m.get("competition_id") or "default_ctf") == comp_id:
            matched.append((dict(r), m))

    buf = io.BytesIO()
    summary_lines = [
        f"# {comp['name']} — 赛事战果、WriteUp 与 AI 会话日志总汇",
        "",
        f"- 导出时间：{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}",
        f"- 题目总数：{len(matched)}",
        "",
        "| 编号 | 题目 | 赛道 | 状态 | Flag | AI会话(.jsonl) |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for proj, m in matched:
            pid = proj["id"]
            label = _safe_label(proj["title"] or pid)
            flag = m.get("confirmed_flag") or m.get("candidate_flag") or "-"

            wp_path = _writeups_dir() / f"{pid}_WP.md"
            if wp_path.is_file():
                wp_bytes = wp_path.read_bytes()
            else:
                resp = generate_rule_writeup(pid, download=False)
                wp_bytes = resp.body if hasattr(resp, "body") else str(resp).encode("utf-8")
            info = tarfile.TarInfo(f"{label}/WriteUp.md")
            info.size = len(wp_bytes)
            tf.addfile(info, io.BytesIO(wp_bytes))

            # Include raw AI session JSONL for competition submission!
            jsonl_text, _cnt = _extract_raw_session_jsonl(pid)
            has_jsonl = bool(jsonl_text)
            if has_jsonl:
                jb = jsonl_text.encode("utf-8")
                jinfo = tarfile.TarInfo(f"{label}/{label}_session.jsonl")
                jinfo.size = len(jb)
                tf.addfile(jinfo, io.BytesIO(jb))

            with get_conn() as conn:
                tl = _export_timeline(conn, pid).encode("utf-8")
            tinfo = tarfile.TarInfo(f"{label}/timeline.txt")
            tinfo.size = len(tl)
            tf.addfile(tinfo, io.BytesIO(tl))

            summary_lines.append(
                f"| `{pid}` | {proj['title']} | {str(m.get('track') or 'auto').upper()} | {proj['status']} | `{flag}` | {'已附带' if has_jsonl else '无'} |"
            )

        sum_bytes = ("\n".join(summary_lines) + "\n").encode("utf-8")
        sinfo = tarfile.TarInfo("README_SUMMARY.md")
        sinfo.size = len(sum_bytes)
        tf.addfile(sinfo, io.BytesIO(sum_bytes))

    fname = f"{_safe_label(comp['name'])}_WP_and_JSONL.tar.gz"
    return Response(
        content=buf.getvalue(),
        media_type="application/gzip",
        headers={"Content-Disposition": _attachment_header(fname)},
    )


# ═══════════ 4. WAR ROOM AGGREGATED ENDPOINT ═══════════


def _get_recent_container_events(project_id: str, limit: int = 3) -> tuple[str, list[dict[str, Any]]]:
    cname = _container_name(project_id)
    now = time.monotonic()
    with _TRACE_CACHE_LOCK:
        cached = _TRACE_CACHE.get(cname)
        if cached is not None and (now - cached[0]) < TRACE_CACHE_TTL:
            return cached[1], cached[2][-limit:]

    status = "not_created"
    events: list[dict[str, Any]] = []
    client, container = _get_docker_container(project_id)
    if container is not None:
        try:
            container.reload()
            status = str(container.attrs.get("State", {}).get("Status") or "unknown")
            merged = _extract_pi_traces(container) + _extract_codex_traces(container)
            merged.sort(key=lambda e: e.get("ts") or "")
            events = merged[-12:]
        except DockerException:
            pass
        finally:
            if client is not None:
                client.close()

    with _TRACE_CACHE_LOCK:
        _TRACE_CACHE[cname] = (now, status, events)
    return status, events[-limit:]


def _browser_status_snapshot() -> dict[str, Any]:
    cdp_ok = False
    tabs: list[dict[str, Any]] = []
    browser_ver = ""
    try:
        with urllib.request.urlopen("http://127.0.0.1:9222/json/version", timeout=1.5) as resp:
            info = json.loads(resp.read().decode("utf-8", errors="replace"))
            browser_ver = str(info.get("Browser") or "")
            cdp_ok = True
        with urllib.request.urlopen("http://127.0.0.1:9222/json/list", timeout=1.5) as resp:
            raw_tabs = json.loads(resp.read().decode("utf-8", errors="replace"))
            if isinstance(raw_tabs, list):
                for t in raw_tabs:
                    if isinstance(t, dict) and t.get("type") == "page":
                        tabs.append(
                            {
                                "id": t.get("id", ""),
                                "title": t.get("title", ""),
                                "url": t.get("url", ""),
                            }
                        )
    except Exception:
        pass

    svc_status = "inactive"
    try:
        res = subprocess.run(
            ["systemctl", "is-active", "cairn-shared-browser.service"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        svc_status = (res.stdout or res.stderr or "inactive").strip()
    except Exception:
        pass

    return {
        "service_status": svc_status,
        "running": cdp_ok,
        "cdp_url": "http://127.0.0.1:9222",
        "novnc_port": 6080,
        "browser": browser_ver,
        "tabs": tabs,
    }


@router.get("/warroom")
def get_warroom(competition_id: str | None = Query(default=None)):
    comps_store = _load_competitions_store()
    active_comp_id = competition_id or comps_store.get("active_competition_id", "default_ctf")
    meta_store = _load_project_meta_store()
    pm_store = _load_project_models()
    profiles = _load_ai_profiles()
    human_reqs = _load_human_requests()

    global_d_enabled = bool(profiles.get("decision_enabled", True))
    global_d_model = str(profiles.get("triage_model") or profiles.get("default_model") or "")
    default_exec_model = str(profiles.get("default_model") or "kimi-k3.2-flash")

    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT p.*,
                (SELECT COUNT(*) FROM facts WHERE project_id = p.id) AS fact_count,
                (SELECT COUNT(*) FROM intents WHERE project_id = p.id) AS intent_count,
                (SELECT COUNT(*) FROM intents WHERE project_id = p.id AND concluded_at IS NULL AND worker IS NOT NULL) AS working_intent_count,
                (SELECT COUNT(*) FROM intents WHERE project_id = p.id AND concluded_at IS NULL AND worker IS NULL) AS unclaimed_intent_count,
                (SELECT COUNT(*) FROM hints WHERE project_id = p.id) AS hint_count
            FROM projects p
            ORDER BY p.created_at DESC
            """
        ).fetchall()

    now_utc = datetime.now(timezone.utc)
    cards: list[dict[str, Any]] = []
    flag_alerts: list[dict[str, Any]] = []
    live_feed: list[dict[str, Any]] = []
    pending_humans: list[dict[str, Any]] = []

    for row in rows:
        pid = row["id"]
        meta = _default_meta()
        if isinstance(meta_store.get(pid), dict):
            meta.update(meta_store[pid])
        if competition_id and competition_id != "all" and meta.get("competition_id") != competition_id:
            continue

        pm = pm_store.get(pid) if isinstance(pm_store.get(pid), dict) else {}
        exec_model = str(pm.get("model") or default_exec_model)
        dec_model = str(pm.get("decision_model") or (global_d_model if global_d_enabled else exec_model))

        elapsed_sec = 0
        try:
            created = datetime.fromisoformat(str(row["created_at"]).replace("Z", "+00:00"))
            elapsed_sec = max(0, int((now_utc - created).total_seconds()))
        except Exception:
            pass

        # Only fetch live container traces for active/pending_confirm projects (fast!)
        c_status = "idle"
        recent: list[dict[str, Any]] = []
        if row["status"] == "active" or meta.get("flag_status") in ("pending_confirm", "submit_failed"):
            c_status, recent = _get_recent_container_events(pid, limit=3)
            for ev in recent:
                live_feed.append(
                    {
                        "project_id": pid,
                        "title": row["title"],
                        "track": meta.get("track", "auto"),
                        "ts": ev.get("ts", ""),
                        "kind": ev.get("kind", "info"),
                        "event_title": ev.get("title", ""),
                        "body": str(ev.get("body") or "")[:240],
                    }
                )

        hr = human_reqs.get(pid)
        need_human = isinstance(hr, dict) and hr.get("status") == "pending" and row["status"] != "completed"
        if need_human:
            pending_humans.append(
                {
                    "project_id": pid,
                    "title": row["title"],
                    "reason": hr.get("reason", ""),
                    "needed_info": hr.get("needed_info", ""),
                    "created_at": hr.get("created_at", ""),
                }
            )

        card = {
            "id": pid,
            "title": row["title"],
            "status": row["status"],
            "created_at": row["created_at"],
            "elapsed_seconds": elapsed_sec,
            "fact_count": row["fact_count"],
            "intent_count": row["intent_count"],
            "working_intent_count": row["working_intent_count"],
            "unclaimed_intent_count": row["unclaimed_intent_count"],
            "hint_count": row["hint_count"],
            "reason_worker": row["reason_worker"],
            "container_status": c_status,
            "exec_model": exec_model,
            "decision_model": dec_model,
            "need_human": need_human,
            "meta": meta,
            "recent_events": [
                {
                    "ts": ev.get("ts", ""),
                    "kind": ev.get("kind", ""),
                    "title": ev.get("title", ""),
                    "body": str(ev.get("body") or "")[:180],
                }
                for ev in recent
            ],
        }
        cards.append(card)

        fs = meta.get("flag_status", "none")
        if fs in ("pending_confirm", "submit_failed", "confirmed_correct", "auto_submitted"):
            flag_alerts.append(
                {
                    "project_id": pid,
                    "title": row["title"],
                    "track": meta.get("track", "auto"),
                    "competition_id": meta.get("competition_id", "default_ctf"),
                    "flag_status": fs,
                    "flag": meta.get("confirmed_flag") or meta.get("candidate_flag") or "",
                    "submit_message": meta.get("submit_message", ""),
                    "wp_status": meta.get("wp_status", "none"),
                    "found_at": meta.get("flag_found_at") or row["created_at"],
                }
            )

    # Sort flag alerts: action-needed (pending_confirm / submit_failed) first!
    order_map = {"submit_failed": 0, "pending_confirm": 1, "auto_submitted": 2, "confirmed_correct": 3}
    flag_alerts.sort(key=lambda x: (order_map.get(x["flag_status"], 9), -(len(x["found_at"]))), reverse=False)
    live_feed.sort(key=lambda x: x.get("ts") or "", reverse=True)

    limits = _load_runtime_limits()
    hw = _read_host_hardware()

    # Compute per-competition progress counts across all projects
    comp_stats: dict[str, dict[str, int]] = {}
    for c in comps_store["competitions"]:
        comp_stats[c["id"]] = {"total": 0, "active": 0, "solved": 0, "pending": 0}
    for card in cards:
        cid = card["meta"].get("competition_id") or "default_ctf"
        bucket = comp_stats.setdefault(cid, {"total": 0, "active": 0, "solved": 0, "pending": 0})
        bucket["total"] += 1
        if card["status"] == "active":
            bucket["active"] += 1
        fs = card["meta"].get("flag_status", "none")
        if card["status"] == "completed" or fs == "confirmed_correct":
            bucket["solved"] += 1
        elif fs in ("pending_confirm", "submit_failed"):
            bucket["pending"] += 1

    return {
        "active_competition_id": active_comp_id,
        "competitions": [_sanitize_competition_for_ui(c) for c in comps_store["competitions"]],
        "comp_stats": comp_stats,
        "dispatcher": _get_dispatcher_status(),
        "limits": limits,
        "hardware": hw,
        "assessment": _evaluate_capacity(limits, hw),
        "browser": _browser_status_snapshot(),
        "flag_alerts": flag_alerts,
        "human_requests": pending_humans,
        "projects": cards,
        "live_feed": live_feed[:40],
        "stats": {
            "total": len(cards),
            "active": sum(1 for c in cards if c["status"] == "active"),
            "pending_confirm": sum(1 for a in flag_alerts if a["flag_status"] in ("pending_confirm", "submit_failed")),
            "solved": sum(1 for c in cards if c["status"] == "completed" or c["meta"].get("flag_status") == "confirmed_correct"),
            "working_slots": sum(c["working_intent_count"] + (1 if c["reason_worker"] else 0) for c in cards),
        },
    }


# ═══════════ 5. SHARED BROWSER CONTROL (noVNC + CDP 9222) ═══════════


class BrowserNavigateIn(BaseModel):
    url: str


@router.get("/browser/status")
def get_browser_status():
    return _browser_status_snapshot()


@router.post("/browser/control")
def control_shared_browser(action: str = Query(..., pattern="^(start|stop|restart)$")):
    res = subprocess.run(
        ["systemctl", action, "cairn-shared-browser.service"],
        capture_output=True,
        text=True,
        timeout=20,
    )
    if res.returncode != 0:
        raise HTTPException(500, f"systemctl {action} cairn-shared-browser failed: {(res.stderr or res.stdout).strip()}")
    if action in ("start", "restart"):
        for _ in range(15):
            snap = _browser_status_snapshot()
            if snap["running"]:
                return snap
            time.sleep(0.4)
    return _browser_status_snapshot()


@router.post("/browser/navigate")
def navigate_shared_browser(body: BrowserNavigateIn):
    url = body.url.strip()
    if not url:
        raise HTTPException(400, "URL 不能为空")
    if not re.match(r"^https?://", url, re.I):
        url = "http://" + url
    from cairn.server.platforms.cdp_adapter import cdp_open_or_navigate

    try:
        tab = cdp_open_or_navigate(url)
        return {"ok": True, "tab": tab}
    except Exception as exc:
        raise HTTPException(502, f"共享浏览器跳转失败（请确认已启动共享浏览器）: {exc}") from exc


# ═══════════ 6. CTF PLATFORM AUTOMATION ROUTES ═══════════


class PlatformSniffIn(BaseModel):
    target_url: str | None = None
    wait_seconds: float = 3.0


class FlagSubmitManualIn(BaseModel):
    flag: str | None = None


@router.post("/competitions/{comp_id}/platform/sniff")
def sniff_platform_via_cdp(comp_id: str, body: PlatformSniffIn):
    comp = _get_competition(comp_id)
    from cairn.server.platforms.manager import assert_compliance, sniff_cdp_platform

    assert_compliance(comp, "read")
    profiles = _load_ai_profiles()
    result = sniff_cdp_platform(
        comp,
        profiles,
        target_url=(body.target_url or "").strip() or None,
        wait_seconds=max(1.0, min(12.0, float(body.wait_seconds))),
    )
    # Persist discovered config onto the competition
    with _STORE_LOCK:
        store = _load_competitions_store()
        for c in store["competitions"]:
            if c.get("id") == comp_id:
                pc = dict(c.get("platform_config") or {})
                pc["discovered"] = result.get("discovered", {})
                if result.get("page_url"):
                    pc["url"] = result["page_url"]
                c["platform_config"] = pc
                if c.get("platform_type") == "none":
                    c["platform_type"] = "cdp_browser"
                break
        _save_competitions_store(store)
    return result


@router.post("/competitions/{comp_id}/platform/sync")
def sync_platform_challenges(comp_id: str, auto_start: bool = Query(default=False)):
    comp = _get_competition(comp_id)
    from cairn.server.platforms.manager import assert_compliance, sync_challenges_for_competition

    assert_compliance(comp, "read")
    challenges = sync_challenges_for_competition(comp)

    meta_store = _load_project_meta_store()
    existing_by_ext: dict[str, str] = {}
    for pid, m in meta_store.items():
        if isinstance(m, dict) and m.get("competition_id") == comp_id and m.get("platform_challenge_id"):
            existing_by_ext[str(m["platform_challenge_id"])] = pid

    created: list[dict[str, Any]] = []
    skipped = 0
    for ch in challenges:
        if ch.external_id in existing_by_ext:
            skipped += 1
            continue
        with get_conn() as conn:
            pid = next_project_id(conn)
            now = utcnow()
            initial_status = "active" if auto_start else "stopped"
            conn.execute(
                "INSERT INTO projects (id, title, status, bootstrap_enabled, created_at) VALUES (?, ?, ?, 1, ?)",
                (pid, ch.title, initial_status, now),
            )
            conn.execute("INSERT INTO facts (id, project_id, description) VALUES ('origin', ?, ?)", (pid, ch.origin))
            conn.execute("INSERT INTO facts (id, project_id, description) VALUES ('goal', ?, ?)", (pid, ch.goal))
            for h_txt in ch.hints:
                if h_txt and h_txt.strip():
                    hid = next_hint_id(conn, pid)
                    conn.execute(
                        "INSERT INTO hints (id, project_id, content, creator, created_at) VALUES (?, ?, ?, 'PlatformSync', ?)",
                        (hid, pid, h_txt.strip(), now),
                    )
        # Save downloaded attachment bytes if adapter fetched any
        saved_files: list[str] = []
        if ch.downloaded_files:
            up_dir = _project_upload_dir(pid)
            for fname, fbytes in ch.downloaded_files:
                safe = Path(fname).name
                if safe and safe not in (".", ".."):
                    (up_dir / safe).write_bytes(fbytes)
                    saved_files.append(safe)
            if saved_files:
                with get_conn() as conn:
                    hid = next_hint_id(conn, pid)
                    listing = ", ".join(f"`/home/kali/workspace/attachments/{f}`" for f in saved_files)
                    conn.execute(
                        "INSERT INTO hints (id, project_id, content, creator, created_at) VALUES (?, ?, ?, 'PlatformSync', ?)",
                        (hid, pid, f"[平台附件已自动下载] {listing}", utcnow()),
                    )

        _update_project_meta(
            pid,
            {
                "competition_id": comp_id,
                "track": ch.track if ch.track in VALID_TRACKS else "auto",
                "priority": "normal",
                "platform_challenge_id": ch.external_id,
                "platform_meta": ch.extra,
            },
        )
        created.append({"project_id": pid, "title": ch.title, "track": ch.track, "attachments": saved_files})

    return {
        "competition_id": comp_id,
        "fetched": len(challenges),
        "created_count": len(created),
        "skipped_existing": skipped,
        "created": created,
    }


@router.post("/projects/{project_id}/platform/start-container")
def start_challenge_container(project_id: str):
    with get_conn() as conn:
        proj = get_project_or_404(conn, project_id)
    meta = _get_project_meta(project_id)
    comp = _get_competition(meta.get("competition_id", "default_ctf"))
    from cairn.server.platforms.manager import assert_compliance, start_container_for_project

    assert_compliance(comp, "container")
    res = start_container_for_project(comp, meta, proj["title"])
    if res.ok and res.address:
        with get_conn() as conn:
            hid = next_hint_id(conn, project_id)
            conn.execute(
                "INSERT INTO hints (id, project_id, content, creator, created_at) VALUES (?, ?, ?, 'PlatformAuto', ?)",
                (hid, project_id, f"【动态靶机已启动】最新访问地址：`{res.address}`", utcnow()),
            )
            cur = conn.execute("SELECT description FROM facts WHERE project_id = ? AND id = 'origin'", (project_id,)).fetchone()
            if cur and res.address not in cur["description"]:
                new_origin = cur["description"].rstrip() + f"\n最新靶机地址：{res.address}"
                conn.execute("UPDATE facts SET description = ? WHERE project_id = ? AND id = 'origin'", (new_origin, project_id))
    return {"ok": res.ok, "address": res.address, "message": res.message}


@router.post("/projects/{project_id}/flag/submit")
def manual_trigger_flag_submit(project_id: str, body: FlagSubmitManualIn):
    with get_conn() as conn:
        proj = get_project_or_404(conn, project_id)
    meta = _get_project_meta(project_id)
    comp = _get_competition(meta.get("competition_id", "default_ctf"))
    flag = (body.flag or "").strip() or str(meta.get("candidate_flag") or meta.get("confirmed_flag") or "").strip()
    if not flag:
        raise HTTPException(400, "没有可提交的 Flag")

    from cairn.server.platforms.manager import assert_compliance, submit_flag_for_project

    assert_compliance(comp, "submit")
    res = submit_flag_for_project(comp, meta, flag, proj["title"])
    if res.status == "correct":
        confirm_project_flag(project_id, FlagConfirmIn(flag=flag, generate_wp=True))
    elif res.status == "wrong":
        _update_project_meta(project_id, {"submit_message": res.message or "平台返回 Flag 错误"})
    else:
        _update_project_meta(project_id, {"flag_status": "submit_failed", "submit_message": res.message or "提交失败"})
    return {"status": res.status, "message": res.message, "flag": flag}
