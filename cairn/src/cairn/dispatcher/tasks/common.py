from __future__ import annotations

import json
import re
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import time
import uuid
from dataclasses import dataclass

from cairn.dispatcher.config import DispatchConfig, WorkerConfig
from cairn.dispatcher.protocol.client import CairnClient
from cairn.dispatcher.runtime.cancellation import TaskCancellation
from cairn.dispatcher.runtime.containers import ContainerManager
from cairn.dispatcher.runtime.heartbeat import HeartbeatLease
from cairn.dispatcher.runtime.process import ProcessResult

PROCESS_COMMUNICATE_GRACE_SECONDS = 15
LOG_PREVIEW_LIMIT = 1200
GRAPH_SNAPSHOT_ROOT = "/tmp/cairn-prompts"
LOG = logging.getLogger(__name__)


@dataclass(slots=True)
class ConcludeWriteResult:
    status: str
    fact_id: str | None = None


def preview(text: str, limit: int = LOG_PREVIEW_LIMIT) -> str:
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return compact[:limit] + "..."


def did_timeout(result: ProcessResult) -> bool:
    return not result.cancelled and (result.timed_out or result.returncode in (124, 137))


def cancel_reason(result: ProcessResult, cancellation: TaskCancellation | None = None) -> str | None:
    if result.cancelled:
        return result.cancel_reason or "cancelled"
    if cancellation is not None:
        return cancellation.reason
    return None


def communicate_timeout(timeout_seconds: int, grace_seconds: int = PROCESS_COMMUNICATE_GRACE_SECONDS) -> int:
    return timeout_seconds + grace_seconds


def task_healthcheck_enabled(config: DispatchConfig) -> bool:
    if config.runtime.execution == "local":
        return False
    return config.runtime.worker_healthcheck == "startup_and_task"


def write_graph_snapshot_reference(
    container_manager: ContainerManager,
    container_name: str,
    graph_yaml: str,
    *,
    phase: str,
) -> str:
    path = f"{GRAPH_SNAPSHOT_ROOT}/{phase}-{uuid.uuid4().hex[:12]}/graph.yaml"
    container_manager.write_text_file(container_name, path, graph_yaml)
    return (
        "The graph YAML snapshot is stored in this file inside the current container:\n\n"
        f"{path}\n\n"
        "Before using the graph, read the entire file and treat its contents as the YAML snapshot "
        "for this Graph section."
    )


def run_worker_process(
    container_manager: ContainerManager,
    container_name: str,
    worker: WorkerConfig,
    argv: list[str],
    *,
    phase: str,
    timeout_seconds: int,
    lease: HeartbeatLease | None = None,
    cancellation: TaskCancellation | None = None,
) -> ProcessResult:
    LOG.info(
        "starting container exec container=%s worker=%s phase=%s timeout=%ss",
        container_name,
        worker.name,
        phase,
        timeout_seconds,
    )
    process = container_manager.build_exec_process(
        container_name,
        dict(worker.env),
        argv,
        timeout_seconds=timeout_seconds,
    )
    process.start()
    if lease is not None:
        lease.attach_process(process)
    if cancellation is not None:
        cancellation.attach_process(process)
    try:
        return process.communicate(timeout=communicate_timeout(timeout_seconds))
    finally:
        if lease is not None:
            lease.attach_process(None)
        if cancellation is not None:
            cancellation.attach_process(None)


def project_allows_conclude_fallback(client: CairnClient, project_id: str, *, worker_name: str, intent_id: str) -> bool:
    project = client.get_project(project_id)
    if project.project.status == "active":
        return True
    LOG.info(
        "skip conclude fallback because project is no longer active project=%s intent=%s worker=%s status=%s",
        project_id,
        intent_id,
        worker_name,
        project.project.status,
    )
    return False


def best_effort_release_reason(client: CairnClient, project_id: str, worker_name: str) -> None:
    response = client.release_reason(project_id, worker_name)
    if not response.ok and response.status_code not in (403, 409):
        LOG.warning(
            "reason release failed project=%s worker=%s status=%s",
            project_id,
            worker_name,
            response.status_code,
        )
    elif response.ok:
        LOG.info("released reason project=%s worker=%s", project_id, worker_name)
    else:
        LOG.info(
            "reason release skipped project=%s worker=%s status=%s",
            project_id,
            worker_name,
            response.status_code,
        )


def write_conclude_result(
    client: CairnClient,
    project_id: str,
    intent_id: str,
    worker_name: str,
    description: str,
    *,
    source: str,
    phase_ms: int,
    total_ms: int | None = None,
) -> str:
    return write_conclude_result_with_fact_id(
        client,
        project_id,
        intent_id,
        worker_name,
        description,
        source=source,
        phase_ms=phase_ms,
        total_ms=total_ms,
    ).status


def write_conclude_result_with_fact_id(
    client: CairnClient,
    project_id: str,
    intent_id: str,
    worker_name: str,
    description: str,
    *,
    source: str,
    phase_ms: int,
    total_ms: int | None = None,
) -> ConcludeWriteResult:
    response = client.conclude(project_id, intent_id, worker_name, description)
    if response.ok:
        fact_id: str | None = None
        if isinstance(response.data, dict):
            fact = response.data.get("fact")
            if isinstance(fact, dict):
                candidate = fact.get("id")
                if isinstance(candidate, str) and candidate:
                    fact_id = candidate
        if total_ms is None:
            LOG.info(
                "intent concluded project=%s intent=%s worker=%s source=%s phase_ms=%s",
                project_id,
                intent_id,
                worker_name,
                source,
                phase_ms,
            )
        else:
            LOG.info(
                "intent concluded project=%s intent=%s worker=%s source=%s phase_ms=%s total_ms=%s",
                project_id,
                intent_id,
                worker_name,
                source,
                phase_ms,
                total_ms,
            )
        maybe_trigger_human_intervention(client, project_id, description, worker_name=worker_name)
        return ConcludeWriteResult(status="success", fact_id=fact_id)
    if response.status_code == 403:
        LOG.info(
            "project became inactive during conclude project=%s intent=%s worker=%s",
            project_id,
            intent_id,
            worker_name,
        )
    else:
        LOG.warning(
            "conclude write failed project=%s intent=%s worker=%s status=%s body=%s",
            project_id,
            intent_id,
            worker_name,
            response.status_code,
            response.text,
        )
    best_effort_release(client, project_id, intent_id, worker_name)
    return ConcludeWriteResult(status="failed", fact_id=None)


def best_effort_release(client: CairnClient, project_id: str, intent_id: str, worker_name: str) -> None:
    response = client.release(project_id, intent_id, worker_name)
    if not response.ok and response.status_code not in (403, 409):
        LOG.warning(
            "release failed project=%s intent=%s worker=%s status=%s",
            project_id,
            intent_id,
            worker_name,
            response.status_code,
        )
    elif response.ok:
        LOG.info("released intent project=%s intent=%s worker=%s", project_id, intent_id, worker_name)
    else:
        LOG.info(
            "release skipped project=%s intent=%s worker=%s status=%s",
            project_id,
            intent_id,
            worker_name,
            response.status_code,
        )


def resolve_project_worker_override(
    project_id: str,
    worker: WorkerConfig,
    *,
    task_type: str = "explore",
) -> WorkerConfig:
    """Two-layer dynamic model routing for Pi workers:
    - Decision Layer (task_type == "reason"): uses per-project decision override if set,
      else global decision/triage model when decision_enabled is true, else project execution model.
    - Execution Layer (task_type in ("bootstrap", "explore")): uses per-project execution override if set.
    """
    if worker.type != "pi":
        return worker
    ciscn_root = os.environ.get("CAIRN_CISCN_ROOT", "").strip()
    if not ciscn_root:
        return worker
    cfg_dir = Path(ciscn_root) / "configs"
    pm_file = cfg_dir / "project_models.json"
    profiles_file = cfg_dir / "ai_profiles.json"
    if not profiles_file.is_file():
        return worker
    try:
        profiles_data = json.loads(profiles_file.read_text(encoding="utf-8"))
        providers = profiles_data.get("providers") or []
        overrides = json.loads(pm_file.read_text(encoding="utf-8")) if pm_file.is_file() else {}
        override = overrides.get(project_id) if isinstance(overrides, dict) else None
        if not isinstance(override, dict):
            override = {}

        provider_id = ""
        model = ""
        thinking = ""
        layer = "execution"

        if task_type == "reason":
            # 1) Per-project decision layer override
            d_pid = str(override.get("decision_provider_id") or "").strip()
            d_model = str(override.get("decision_model") or "").strip()
            d_think = str(override.get("decision_thinking") or "").strip()
            if d_pid and d_model:
                provider_id, model, thinking, layer = d_pid, d_model, d_think, "decision(project)"
            # 2) Global decision layer brain (if enabled, defaults to True)
            elif profiles_data.get("decision_enabled", True):
                g_pid = str(profiles_data.get("triage_provider_id") or profiles_data.get("default_provider_id") or "").strip()
                g_model = str(profiles_data.get("triage_model") or "").strip()
                g_think = str(profiles_data.get("decision_thinking") or "high").strip()
                if g_pid and g_model:
                    provider_id, model, thinking, layer = g_pid, g_model, g_think, "decision(global)"

        # Fallback to per-project execution layer override
        if not provider_id or not model:
            e_pid = str(override.get("provider_id") or "").strip()
            e_model = str(override.get("model") or "").strip()
            e_think = str(override.get("thinking") or "").strip()
            if e_pid and e_model:
                provider_id, model, thinking = e_pid, e_model, e_think

        if not provider_id or not model:
            return worker

        provider = next((p for p in providers if isinstance(p, dict) and p.get("id") == provider_id), None)
        if not provider:
            return worker
        base_url = str(provider.get("base_url") or "").strip()
        api_key = str(provider.get("api_key") or "").strip()
        provider_api = str(provider.get("provider_api") or "openai-completions").strip()
        if not base_url or not api_key:
            return worker

        new_env = dict(worker.env)
        new_env["PI_BASE_URL"] = base_url
        new_env["PI_API_KEY"] = api_key
        new_env["PI_MODEL"] = model
        new_env["PI_PROVIDER_API"] = provider_api
        if thinking and thinking != "auto":
            new_env["PI_THINKING"] = thinking
        LOG.info(
            "two-layer route project=%s task=%s layer=%s worker=%s provider=%s model=%s thinking=%s",
            project_id,
            task_type,
            layer,
            worker.name,
            provider_id,
            model,
            new_env.get("PI_THINKING", ""),
        )
        return worker.model_copy(update={"env": new_env})
    except Exception as exc:
        LOG.warning("failed to resolve two-layer override project=%s task=%s error=%s", project_id, task_type, exc)
        return worker


_NEED_HUMAN_EXPLICIT_RE = re.compile(r"\[NEED_HUMAN\]", re.I)
_NEED_HUMAN_HINT_RE = re.compile(
    r"(?:需要人工|请人工|请重启靶机|请重启容器|请提供新的?.{0,12}(?:IP|端口|链接|地址|URL|容器|环境)|靶机.{0,12}(?:已销毁|已过期|已关闭|无法连接)|容器.{0,12}(?:已销毁|已过期|到期))",
    re.I,
)


def detect_need_human_message(text: str) -> tuple[str, str] | None:
    """Return (reason, needed_info) if text requests human intervention, else None."""
    if not text:
        return None
    stripped = text.strip()
    is_explicit = bool(_NEED_HUMAN_EXPLICIT_RE.search(stripped))
    if not is_explicit:
        # Conservative fallback: only trigger when explicit container-expired / human-action wording appears
        if not _NEED_HUMAN_HINT_RE.search(stripped):
            return None
        if not any(k in stripped for k in ("请提供", "需要人工", "请人工", "请重启", "新的IP", "新的 IP", "新地址", "新链接", "新容器", "新端口")):
            return None

    body = _NEED_HUMAN_EXPLICIT_RE.sub("", stripped).strip()
    reason = body
    needed = "请根据上述说明补充所需信息（如新靶机 IP:Port、附件或验证码），然后点击恢复解题。"
    if "需要人工提供" in body:
        parts = re.split(r"\|?\s*需要人工提供[：:]\s*", body, maxsplit=1)
        reason = re.sub(r"^阻塞原因[：:]\s*", "", parts[0].strip())
        if len(parts) > 1 and parts[1].strip():
            needed = parts[1].strip()
    elif "需要人工" in body and "：" in body:
        parts = re.split(r"\|?\s*需要人工[：:]\s*", body, maxsplit=1)
        reason = parts[0].strip() or body
        if len(parts) > 1 and parts[1].strip():
            needed = parts[1].strip()
    return reason[:1000], needed[:800]


def maybe_trigger_human_intervention(
    client: CairnClient,
    project_id: str,
    description: str,
    *,
    worker_name: str = "",
) -> bool:
    """If AI reported [NEED_HUMAN] or dead target needing user action, record request & pause project immediately."""
    ciscn_root = os.environ.get("CAIRN_CISCN_ROOT", "").strip()
    if not ciscn_root:
        return False
    parsed = detect_need_human_message(description)
    if parsed is None:
        return False
    reason, needed = parsed
    cfg_dir = Path(ciscn_root) / "configs"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    req_file = cfg_dir / "human_requests.json"
    try:
        data = json.loads(req_file.read_text(encoding="utf-8")) if req_file.is_file() else {}
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}

    title = project_id
    try:
        proj_detail = client.get_project(project_id)
        title = proj_detail.project.title or project_id
    except Exception:
        pass

    data[project_id] = {
        "project_id": project_id,
        "title": title,
        "status": "pending",
        "worker": worker_name,
        "reason": reason,
        "needed_info": needed,
        "raw_message": description[:2000],
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    req_file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    # Immediately stop the project via Cairn API to prevent any further token burn!
    try:
        resp = client._session.put(
            f"{client.base_url}/projects/{project_id}/status",
            json={"status": "stopped"},
            timeout=10,
        )
        LOG.warning(
            "AI requested human intervention -> auto-paused project=%s status_http=%s reason=%s",
            project_id,
            resp.status_code,
            reason[:160],
        )
    except Exception as exc:
        LOG.warning("failed to auto-pause project=%s on NEED_HUMAN: %s", project_id, exc)
    return True
