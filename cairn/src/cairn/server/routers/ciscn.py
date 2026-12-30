from __future__ import annotations

import io
import ipaddress
import json
import os
import re
import socket
import subprocess
import tarfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlparse

import docker
import requests
from docker.errors import DockerException, NotFound
from fastapi import APIRouter, Body, HTTPException, Query, Request
from fastapi.responses import FileResponse, PlainTextResponse, Response
from pydantic import BaseModel

from cairn.server.db import get_conn
from cairn.server.routers.export import _export_timeline, _load_project_data, format_export_timestamp
from cairn.server.services import get_project_or_404, next_hint_id, utcnow

router = APIRouter(prefix="/ciscn", tags=["ciscn"])

BASE_DIR = Path(os.environ.get("CAIRN_CISCN_ROOT", "/opt/cairn-ciscn"))
CONFIGS_DIR = BASE_DIR / "configs"
UPLOADS_DIR = BASE_DIR / "uploads"
LOGS_DIR = BASE_DIR / "logs"
SUBMISSIONS_DIR = BASE_DIR / "submissions"
ACTIVE_DISPATCH_LINK = CONFIGS_DIR / "active_dispatch.yaml"
DISPATCHER_SERVICE = "cairn-dispatcher.service"

IGNORED_WORKSPACE_PREFIXES = (
    ".agents",
    ".claude",
    ".git",
    "AGENTS.md",
    "CLAUDE.md",
    "__pycache__",
)

FLAG_REGEX = re.compile(r"(?:CISCN|ciscn|flag|FLAG|ctf|CTF)\{[^}\r\n]{3,160}\}")


class DispatcherControlRequest(BaseModel):
    action: str  # start | stop | restart | switch
    mode: str | None = None  # fast | heavy


def _safe_filename(raw: str) -> str:
    decoded = unquote(raw or "").strip()
    name = Path(decoded).name
    if not name or name in (".", "..") or "/" in name or "\\" in name:
        raise HTTPException(400, "Invalid filename")
    return name


def _attachment_header(filename: str) -> str:
    suffix = Path(filename).suffix
    stem = Path(filename).stem
    ascii_stem = re.sub(r"[^a-zA-Z0-9._-]", "_", stem).strip("_") or "cairn_file"
    ascii_name = f"{ascii_stem}{suffix}"
    encoded = quote(filename, safe="")
    return f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{encoded}'


def _safe_label(text: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._\u4e00-\u9fff-]", "_", text or "project")
    return cleaned[:60] or "project"


def _project_upload_dir(project_id: str) -> Path:
    d = UPLOADS_DIR / project_id.replace("/", "-")
    d.mkdir(parents=True, exist_ok=True)
    try:
        d.chmod(0o777)
    except OSError:
        pass
    return d


def _container_name(project_id: str) -> str:
    return f"cairn-dispatch-{project_id.replace('/', '-')}"


def _get_docker_container(project_id: str):
    try:
        client = docker.from_env()
    except DockerException:
        return None, None
    try:
        return client, client.containers.get(_container_name(project_id))
    except NotFound:
        client.close()
        return None, None
    except DockerException:
        client.close()
        return None, None


def _current_dispatcher_mode() -> str:
    try:
        target = ACTIVE_DISPATCH_LINK.resolve().name
        if "heavy" in target:
            return "heavy"
        if "fast" in target:
            return "fast"
    except OSError:
        pass
    return "fast"


def _get_dispatcher_status() -> dict[str, Any]:
    mode = _current_dispatcher_mode()
    status = "unknown"
    try:
        active_res = subprocess.run(
            ["systemctl", "is-active", DISPATCHER_SERVICE],
            capture_output=True,
            text=True,
            timeout=5,
        )
        status = (active_res.stdout or active_res.stderr or "unknown").strip()
    except (OSError, subprocess.SubprocessError):
        status = "inactive"
    running = status == "active"

    pid = None
    if running:
        try:
            pid_res = subprocess.run(
                ["systemctl", "show", "-p", "MainPID", "--value", DISPATCHER_SERVICE],
                capture_output=True,
                text=True,
                timeout=5,
            )
            raw_pid = pid_res.stdout.strip()
            if raw_pid.isdigit() and int(raw_pid) > 0:
                pid = int(raw_pid)
        except (OSError, subprocess.SubprocessError):
            pass

    health_summary = ""
    log_file = LOGS_DIR / "dispatcher.log"
    if log_file.is_file():
        lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()[-80:]
        for line in reversed(lines):
            if "Summary:" in line or "startup healthchecks failed" in line or "dispatched " in line or "completed " in line:
                health_summary = line.strip()
                break

    return {
        "running": running,
        "status": status,
        "mode": mode,
        "mode_label": "重炮档 (xhigh · 4并发)" if mode == "heavy" else "抢血档 (medium · 2并发)",
        "pid": pid,
        "config_path": str(ACTIVE_DISPATCH_LINK.resolve()) if ACTIVE_DISPATCH_LINK.exists() else "",
        "health_summary": health_summary,
    }


@router.get("/dispatcher")
def get_dispatcher_status():
    return _get_dispatcher_status()


@router.post("/dispatcher/control")
def control_dispatcher(body: DispatcherControlRequest):
    action = body.action.strip().lower()
    if action not in ("start", "stop", "restart", "switch"):
        raise HTTPException(400, "action must be start, stop, restart, or switch")

    if body.mode:
        mode = body.mode.strip().lower()
        if mode not in ("fast", "heavy"):
            raise HTTPException(400, "mode must be fast or heavy")
        target = CONFIGS_DIR / f"dispatch.{mode}.yaml"
        if not target.is_file():
            raise HTTPException(404, f"Config not found: {target}")
        if ACTIVE_DISPATCH_LINK.is_symlink() or ACTIVE_DISPATCH_LINK.exists():
            ACTIVE_DISPATCH_LINK.unlink()
        ACTIVE_DISPATCH_LINK.symlink_to(target)

    sys_cmd = "restart" if action == "switch" else action
    res = subprocess.run(
        ["systemctl", sys_cmd, DISPATCHER_SERVICE],
        capture_output=True,
        text=True,
        timeout=20,
    )
    if res.returncode != 0:
        raise HTTPException(500, f"systemctl {sys_cmd} failed: {(res.stderr or res.stdout).strip()}")

    return _get_dispatcher_status()


@router.get("/projects/{project_id}/attachments")
def list_attachments(project_id: str):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)
    upload_dir = _project_upload_dir(project_id)
    items = []
    for f in sorted(upload_dir.iterdir(), key=lambda p: p.name.lower()):
        if not f.is_file():
            continue
        st = f.stat()
        items.append(
            {
                "name": f.name,
                "size": st.st_size,
                "modified_at": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
                "container_path": f"/home/kali/workspace/attachments/{f.name}",
            }
        )
    return {"attachments": items}


@router.post("/projects/{project_id}/attachments")
async def upload_attachment(
    project_id: str,
    request: Request,
    filename: str = Query(default=""),
    notify: bool = Query(default=True),
    actor: str = Query(default="Human"),
):
    with get_conn() as conn:
        proj = get_project_or_404(conn, project_id)
        proj_status = proj["status"]

    raw_name = filename or request.headers.get("x-filename", "")
    safe_name = _safe_filename(raw_name)
    data = await request.body()
    if len(data) == 0:
        raise HTTPException(400, "Empty file")
    if len(data) > 200 * 1024 * 1024:
        raise HTTPException(413, "File exceeds 200MB limit")

    upload_dir = _project_upload_dir(project_id)
    dest = upload_dir / safe_name
    dest.write_bytes(data)

    # Also copy into an already-created container if it didn't have the bind mount yet
    synced_container = False
    client, container = _get_docker_container(project_id)
    if container is not None:
        try:
            mounts = container.attrs.get("Mounts") or []
            has_bind = any(m.get("Destination") == "/home/kali/workspace/attachments" for m in mounts)
            if not has_bind:
                stream = io.BytesIO()
                with tarfile.open(fileobj=stream, mode="w") as tf:
                    dir_info = tarfile.TarInfo("attachments")
                    dir_info.type = tarfile.DIRTYPE
                    dir_info.mode = 0o755
                    tf.addfile(dir_info)
                    file_info = tarfile.TarInfo(f"attachments/{safe_name}")
                    file_info.size = len(data)
                    file_info.mode = 0o644
                    tf.addfile(file_info, io.BytesIO(data))
                container.put_archive("/home/kali/workspace", stream.getvalue())
            synced_container = True
        except DockerException:
            pass
        finally:
            if client is not None:
                client.close()

    # Automatically add a Hint so the AI Worker immediately knows about the uploaded attachment
    hint_added = False
    if notify and proj_status != "completed":
        size_kb = max(1, round(len(data) / 1024))
        hint_text = (
            f"[附件已就绪] 文件 `{safe_name}` ({size_kb} KB) 已上传至容器路径 "
            f"`/home/kali/workspace/attachments/{safe_name}`，请直接读取分析。"
        )
        with get_conn() as conn:
            hid = next_hint_id(conn, project_id)
            now = utcnow()
            conn.execute(
                "INSERT INTO hints (id, project_id, content, creator, created_at) VALUES (?, ?, ?, ?, ?)",
                (hid, project_id, hint_text, actor or "Human", now),
            )
            hint_added = True

    return {
        "name": safe_name,
        "size": len(data),
        "container_path": f"/home/kali/workspace/attachments/{safe_name}",
        "synced_container": synced_container,
        "hint_added": hint_added,
    }


@router.get("/projects/{project_id}/attachments/{filename}")
def download_attachment(project_id: str, filename: str):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)
    safe_name = _safe_filename(filename)
    target = _project_upload_dir(project_id) / safe_name
    if not target.is_file():
        raise HTTPException(404, "Attachment not found")
    return FileResponse(target, filename=safe_name)


@router.delete("/projects/{project_id}/attachments/{filename}", status_code=204)
def delete_attachment(project_id: str, filename: str):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)
    safe_name = _safe_filename(filename)
    target = _project_upload_dir(project_id) / safe_name
    if not target.is_file():
        raise HTTPException(404, "Attachment not found")
    target.unlink()


def _extract_codex_traces(container) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    try:
        bits, _ = container.get_archive("/home/kali/.codex/sessions")
    except DockerException:
        return events

    buf = io.BytesIO()
    for chunk in bits:
        buf.write(chunk)
    buf.seek(0)

    jsonl_files: list[tuple[str, bytes]] = []
    try:
        with tarfile.open(fileobj=buf, mode="r:*") as tf:
            for member in tf.getmembers():
                if member.isfile() and member.name.endswith(".jsonl"):
                    f = tf.extractfile(member)
                    if f is not None:
                        jsonl_files.append((member.name, f.read()))
    except tarfile.TarError:
        return events

    jsonl_files.sort(key=lambda item: item[0])
    # Keep the latest 6 sessions so response stays fast & crisp
    for fname, raw_bytes in jsonl_files[-6:]:
        session_model = ""
        session_effort = ""
        for line in raw_bytes.decode("utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            ts = obj.get("timestamp") or ""
            typ = obj.get("type")
            payload = obj.get("payload")
            if not isinstance(payload, dict):
                continue

            if typ == "turn_context":
                session_model = payload.get("model") or session_model
                session_effort = payload.get("effort") or session_effort
            elif typ == "event_msg":
                pt = payload.get("type")
                if pt == "agent_reasoning":
                    txt = (payload.get("text") or "").strip()
                    if txt:
                        events.append(
                            {
                                "ts": ts,
                                "kind": "thinking",
                                "title": "AI 思考",
                                "body": txt[:2000],
                                "model": f"{session_model} ({session_effort})" if session_effort else session_model,
                            }
                        )
                elif pt == "agent_message":
                    msg = (payload.get("message") or "").strip()
                    if msg:
                        events.append(
                            {
                                "ts": ts,
                                "kind": "message",
                                "title": "AI 阶段输出",
                                "body": msg[:2500],
                                "model": session_model,
                            }
                        )
            elif typ == "response_item":
                pt = payload.get("type")
                if pt == "function_call":
                    name = payload.get("name") or "tool"
                    args = payload.get("arguments") or ""
                    cmd_display = args
                    try:
                        parsed = json.loads(args) if isinstance(args, str) else args
                        if isinstance(parsed, dict) and "cmd" in parsed:
                            cmd_display = str(parsed["cmd"])
                        elif isinstance(parsed, dict):
                            cmd_display = json.dumps(parsed, ensure_ascii=False, indent=2)
                    except json.JSONDecodeError:
                        pass
                    events.append(
                        {
                            "ts": ts,
                            "kind": "command",
                            "title": f"执行工具：{name}",
                            "body": cmd_display[:2500],
                            "model": session_model,
                        }
                    )
                elif pt == "function_call_output":
                    out = (payload.get("output") or "").strip()
                    if out:
                        events.append(
                            {
                                "ts": ts,
                                "kind": "output",
                                "title": "执行结果",
                                "body": out[:2500],
                                "model": session_model,
                            }
                        )

    return events[-120:]



def _extract_pi_traces(container) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    try:
        bits, _ = container.get_archive("/tmp/cairn-pi")
    except DockerException:
        return events

    buf = io.BytesIO()
    for chunk in bits:
        buf.write(chunk)
    buf.seek(0)

    jsonl_files: list[tuple[str, bytes]] = []
    try:
        with tarfile.open(fileobj=buf, mode="r:*") as tf:
            for member in tf.getmembers():
                if member.isfile() and member.name.endswith(".jsonl") and "/sessions/" in member.name:
                    f = tf.extractfile(member)
                    if f is not None:
                        jsonl_files.append((member.name, f.read()))
    except tarfile.TarError:
        return events

    jsonl_files.sort(key=lambda item: item[0])
    for fname, raw_bytes in jsonl_files[-6:]:
        session_model = ""
        session_effort = ""
        for line in raw_bytes.decode("utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            ts = obj.get("timestamp") or ""
            typ = obj.get("type")
            if typ == "model_change":
                session_model = obj.get("modelId") or session_model
            elif typ == "thinking_level_change":
                session_effort = obj.get("thinkingLevel") or session_effort
            elif typ == "message":
                msg = obj.get("message")
                if not isinstance(msg, dict):
                    continue
                role = msg.get("role")
                model_label = f"{session_model} ({session_effort})" if session_effort else session_model
                content = msg.get("content") or []
                if role == "assistant":
                    if msg.get("errorMessage"):
                        events.append(
                            {
                                "ts": ts,
                                "kind": "message",
                                "title": "Pi 请求异常/重试",
                                "body": str(msg.get("errorMessage"))[:1000],
                                "model": model_label,
                            }
                        )
                    for item in content:
                        if not isinstance(item, dict):
                            continue
                        it = item.get("type")
                        if it == "thinking" and item.get("thinking"):
                            events.append(
                                {
                                    "ts": ts,
                                    "kind": "thinking",
                                    "title": "Pi · AI 思考",
                                    "body": str(item["thinking"])[:2000],
                                    "model": model_label,
                                }
                            )
                        elif it == "toolCall":
                            tname = item.get("name") or "tool"
                            args = item.get("arguments") or {}
                            if isinstance(args, dict) and "command" in args:
                                body = str(args["command"])
                            else:
                                body = json.dumps(args, ensure_ascii=False, indent=2) if isinstance(args, (dict, list)) else str(args)
                            events.append(
                                {
                                    "ts": ts,
                                    "kind": "command",
                                    "title": f"Pi · 执行工具：{tname}",
                                    "body": body[:2500],
                                    "model": model_label,
                                }
                            )
                        elif it == "text" and item.get("text"):
                            events.append(
                                {
                                    "ts": ts,
                                    "kind": "message",
                                    "title": "Pi · 阶段输出",
                                    "body": str(item["text"])[:2500],
                                    "model": model_label,
                                }
                            )
                elif role == "toolResult":
                    tname = msg.get("toolName") or "tool"
                    parts = [str(it.get("text") or "") for it in content if isinstance(it, dict) and it.get("type") == "text"]
                    out = "\n".join(p for p in parts if p).strip()
                    if out:
                        events.append(
                            {
                                "ts": ts,
                                "kind": "output",
                                "title": f"Pi · 执行结果（{tname}）",
                                "body": out[:2500],
                                "model": model_label,
                            }
                        )

    return events[-120:]


@router.get("/projects/{project_id}/live-logs")
def get_live_logs(project_id: str):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)

    dispatcher_lines: list[str] = []
    for name in ("dispatcher.log", "dispatcher_fast.log", "dispatcher_heavy.log"):
        lf = LOGS_DIR / name
        if not lf.is_file():
            continue
        for line in lf.read_text(encoding="utf-8", errors="replace").splitlines()[-500:]:
            if (
                f"project={project_id}" in line
                or "Startup healthcheck" in line
                or "healthy=" in line
                or "worker marked unhealthy" in line
            ):
                dispatcher_lines.append(line)
    dispatcher_lines = dispatcher_lines[-80:]

    container_status = "not_created"
    trace_events: list[dict[str, Any]] = []
    client, container = _get_docker_container(project_id)
    if container is not None:
        try:
            container.reload()
            container_status = str(container.attrs.get("State", {}).get("Status") or "unknown")
            trace_events = sorted(_extract_pi_traces(container) + _extract_codex_traces(container), key=lambda e: e.get('ts') or '')[-120:]
        except DockerException:
            pass
        finally:
            if client is not None:
                client.close()

    return {
        "container_name": _container_name(project_id),
        "container_status": container_status,
        "dispatcher_lines": dispatcher_lines,
        "trace_events": trace_events,
    }


def _list_container_workspace_files(container) -> list[dict[str, Any]]:
    files: list[dict[str, Any]] = []
    try:
        bits, _ = container.get_archive("/home/kali/workspace")
    except DockerException:
        return files

    buf = io.BytesIO()
    for chunk in bits:
        buf.write(chunk)
    buf.seek(0)

    try:
        with tarfile.open(fileobj=buf, mode="r:*") as tf:
            for member in tf.getmembers():
                if not member.isfile():
                    continue
                rel = member.name
                if rel.startswith("workspace/"):
                    rel = rel[len("workspace/"):]
                if not rel:
                    continue
                first_part = rel.split("/", 1)[0]
                if first_part in IGNORED_WORKSPACE_PREFIXES or "/__pycache__/" in rel:
                    continue
                files.append(
                    {
                        "path": rel,
                        "size": member.size,
                        "mtime": datetime.fromtimestamp(member.mtime, tz=timezone.utc).isoformat(),
                    }
                )
    except tarfile.TarError:
        return files

    files.sort(key=lambda x: x["path"].lower())
    return files


def _read_container_workspace_file(container, rel_path: str, max_bytes: int = 2 * 1024 * 1024) -> bytes:
    cleaned = rel_path.lstrip("/")
    if not cleaned or ".." in Path(cleaned).parts:
        raise HTTPException(400, "Invalid path")
    full = f"/home/kali/workspace/{cleaned}"
    try:
        bits, _ = container.get_archive(full)
    except DockerException as exc:
        raise HTTPException(404, f"File not found in workspace: {cleaned}") from exc

    buf = io.BytesIO()
    total = 0
    for chunk in bits:
        total += len(chunk)
        if total > max_bytes + 65536:
            raise HTTPException(413, "File too large to preview")
        buf.write(chunk)
    buf.seek(0)

    with tarfile.open(fileobj=buf, mode="r:*") as tf:
        for member in tf.getmembers():
            if member.isfile():
                f = tf.extractfile(member)
                if f is not None:
                    return f.read(max_bytes)
    raise HTTPException(404, "File not found in archive")


@router.get("/projects/{project_id}/workspace")
def list_workspace(project_id: str):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)

    client, container = _get_docker_container(project_id)
    if container is None:
        return {"container_status": "not_created", "files": []}
    try:
        container.reload()
        status = str(container.attrs.get("State", {}).get("Status") or "unknown")
        files = _list_container_workspace_files(container)
        return {"container_status": status, "files": files}
    finally:
        if client is not None:
            client.close()


@router.get("/projects/{project_id}/workspace/file")
def get_workspace_file(
    project_id: str,
    path: str = Query(..., min_length=1),
    download: bool = Query(default=False),
):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)

    client, container = _get_docker_container(project_id)
    if container is None:
        raise HTTPException(404, "Worker container not found")
    try:
        data = _read_container_workspace_file(container, path)
    finally:
        if client is not None:
            client.close()

    fname = Path(path).name
    if download:
        return Response(
            content=data,
            media_type="application/octet-stream",
            headers={"Content-Disposition": _attachment_header(fname)},
        )
    try:
        text = data.decode("utf-8")
        return PlainTextResponse(text)
    except UnicodeDecodeError:
        return PlainTextResponse(f"[Binary file: {fname}, {len(data)} bytes — click Download to save]")


@router.get("/projects/{project_id}/wp")
def generate_writeup(project_id: str, download: bool = Query(default=False), source: str = Query(default="auto")):
    with get_conn() as conn:
        proj, facts, hints, intents, sources_by_intent = _load_project_data(conn, project_id)
        timeline = _export_timeline(conn, project_id)

    ai_wp_path = Path(os.environ.get("CAIRN_CISCN_ROOT", str(BASE_DIR))) / "writeups" / f"{project_id}_WP.md"
    if source != "rule" and ai_wp_path.is_file():
        md = ai_wp_path.read_text(encoding="utf-8", errors="replace")
        if download:
            fname = f"{_safe_label(proj['title'])}_WP.md"
            return Response(
                content=md.encode("utf-8"),
                media_type="text/markdown; charset=utf-8",
                headers={"Content-Disposition": _attachment_header(fname)},
            )
        return PlainTextResponse(md, media_type="text/markdown; charset=utf-8")

    facts_by_id = {f["id"]: f["description"] for f in facts}
    origin = facts_by_id.get("origin", "")
    goal = facts_by_id.get("goal", "")

    # Scan for flags across facts, intents, timeline
    all_text = "\n".join([f["description"] for f in facts] + [i["description"] for i in intents])
    flags = sorted(set(FLAG_REGEX.findall(all_text)))

    # Collect exploit/solve scripts from container workspace
    scripts: list[tuple[str, str]] = []
    client, container = _get_docker_container(project_id)
    if container is not None:
        try:
            for item in _list_container_workspace_files(container):
                rel = item["path"]
                if rel.startswith("attachments/"):
                    continue
                if item["size"] <= 64 * 1024 and Path(rel).suffix.lower() in (".py", ".sh", ".c", ".cpp", ".js", ".rb", ".go", ".txt", ".md"):
                    try:
                        raw = _read_container_workspace_file(container, rel, max_bytes=64 * 1024)
                        scripts.append((rel, raw.decode("utf-8", errors="replace")))
                    except HTTPException:
                        pass
        finally:
            if client is not None:
                client.close()

    status_map = {"active": "进行中", "stopped": "已停止", "completed": "已完成"}
    lines: list[str] = [
        f"# {proj['title']} — CISCN WriteUp",
        "",
        "## 一、题目信息",
        f"- **项目编号**：`{proj['id']}`",
        f"- **当前状态**：{status_map.get(proj['status'], proj['status'])}",
        f"- **创建时间**：{format_export_timestamp(proj['created_at']) or proj['created_at']}",
        f"- **起点（Origin）**：{origin}",
        f"- **目标（Goal）**：{goal}",
        "",
        "## 二、提取到的 Flag",
    ]
    if flags:
        for fl in flags:
            lines.append(f"- `{fl}`")
    else:
        lines.append("- （暂未在已归结事实中匹配到标准格式 Flag）")

    lines.append("")
    lines.append("## 三、已验证关键事实（Fact Graph）")
    non_meta_facts = [f for f in facts if f["id"] not in ("origin", "goal")]
    if non_meta_facts:
        for f in non_meta_facts:
            lines.append(f"### `{f['id']}`")
            lines.append(f["description"])
            lines.append("")
    else:
        lines.append("（暂无已归结的中间事实）")
        lines.append("")

    if hints:
        lines.append("## 四、人工提示记录（Hints）")
        for h in hints:
            ts = format_export_timestamp(h["created_at"]) or ""
            lines.append(f"- [{ts}] **{h['creator']}**：{h['content']}")
        lines.append("")

    lines.append("## 五、完整解题时间线")
    lines.append("```text")
    lines.append(timeline.strip())
    lines.append("```")
    lines.append("")

    lines.append("## 六、自动化利用脚本（Workspace Exp / Solve）")
    if scripts:
        for rel, content in scripts:
            ext = Path(rel).suffix.lstrip(".") or "text"
            lines.append(f"### `{rel}`")
            lines.append(f"```{ext}")
            lines.append(content.rstrip())
            lines.append("```")
            lines.append("")
    else:
        lines.append("（容器工作区暂无脚本文件）")
        lines.append("")

    md = "\n".join(lines)
    if download:
        fname = f"{_safe_label(proj['title'])}_WP.md"
        return Response(
            content=md.encode("utf-8"),
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": _attachment_header(fname)},
        )
    return PlainTextResponse(md, media_type="text/markdown; charset=utf-8")


@router.get("/projects/{project_id}/export-bundle")
def export_log_bundle(project_id: str):
    with get_conn() as conn:
        proj = get_project_or_404(conn, project_id)

    label = re.sub(r"[^a-zA-Z0-9._-]", "_", proj["title"] or project_id).strip("_") or project_id
    script = BASE_DIR / "export_logs.sh"
    if not script.is_file():
        raise HTTPException(500, "export_logs.sh not found")

    res = subprocess.run(
        [str(script), project_id, label],
        capture_output=True,
        text=True,
        timeout=120,
    )
    if res.returncode != 0:
        raise HTTPException(500, f"export_logs.sh failed: {(res.stderr or res.stdout).strip()}")

    archive = SUBMISSIONS_DIR / f"{label}_logs.tar.gz"
    if not archive.is_file():
        raise HTTPException(500, f"Archive missing after export: {archive}")
    return FileResponse(
        archive,
        media_type="application/gzip",
        filename=archive.name,
    )


# ═══════════ AI PROVIDERS & PER-PROJECT MODEL SELECTION ═══════════

import time as _time
import urllib.error as _urlerr
import urllib.request as _urlreq
import uuid as _uuid

AI_PROFILES_FILE = CONFIGS_DIR / "ai_profiles.json"
PROJECT_MODELS_FILE = CONFIGS_DIR / "project_models.json"


class AIProviderIn(BaseModel):
    id: str | None = None
    name: str
    base_url: str
    api_key: str
    provider_api: str = "openai-completions"
    models: list[str] = []
    set_default: bool = False


class FetchModelsIn(BaseModel):
    base_url: str
    api_key: str
    provider_api: str = "openai-completions"


class ProviderFetchOverrideIn(BaseModel):
    base_url: str | None = None
    provider_api: str | None = None


class ProjectModelSetIn(BaseModel):
    provider_id: str
    model: str
    thinking: str = "auto"  # auto | off | low | medium | high | xhigh
    decision_provider_id: str = ""  # empty = follow global decision layer
    decision_model: str = ""
    decision_thinking: str = "auto"
    restart_if_running: bool = True
    resume_if_stopped: bool = False


def _load_ai_profiles() -> dict[str, Any]:
    if not AI_PROFILES_FILE.is_file():
        return {"default_provider_id": "", "default_model": "", "providers": []}
    try:
        data = json.loads(AI_PROFILES_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("providers", [])
            return data
    except Exception:
        pass
    return {"default_provider_id": "", "default_model": "", "providers": []}


def _save_ai_profiles(data: dict[str, Any]) -> None:
    CONFIGS_DIR.mkdir(parents=True, exist_ok=True)
    AI_PROFILES_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        AI_PROFILES_FILE.chmod(0o600)
    except OSError:
        pass


def _load_project_models() -> dict[str, Any]:
    if not PROJECT_MODELS_FILE.is_file():
        return {}
    try:
        data = json.loads(PROJECT_MODELS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_project_models(data: dict[str, Any]) -> None:
    CONFIGS_DIR.mkdir(parents=True, exist_ok=True)
    PROJECT_MODELS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        PROJECT_MODELS_FILE.chmod(0o600)
    except OSError:
        pass


def _mask_key(key: str) -> str:
    if len(key) <= 10:
        return "***"
    return f"{key[:6]}...{key[-4:]}"


_LOCAL_PROXY_CACHE: tuple[float, str | None] = (0.0, None)


def _is_private_or_local_url(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").strip().lower()
    except Exception:
        return False
    if not host:
        return False
    if host in ("localhost", "localhost.localdomain") or host.endswith((".local", ".lan", ".internal")):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_reserved
    except ValueError:
        return False


def _detect_local_proxy() -> str | None:
    global _LOCAL_PROXY_CACHE
    for env_key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        val = (os.environ.get(env_key) or "").strip()
        if val:
            return val
    now = _time.monotonic()
    if (now - _LOCAL_PROXY_CACHE[0]) < 15.0:
        return _LOCAL_PROXY_CACHE[1]
    found: str | None = None
    for port in (7897, 7890, 10809, 10808, 7891):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.08):
                found = f"http://127.0.0.1:{port}"
                break
        except OSError:
            continue
    _LOCAL_PROXY_CACHE = (now, found)
    return found


def _resilient_ai_http(
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    json_body: dict[str, Any] | None = None,
    timeout: float = 15.0,
    race_routes: bool = False,
) -> requests.Response:
    """Perform an outbound LLM API request with automatic local proxy acceleration
    (for public endpoints when a local proxy such as Clash/Mihomo is active) and clean
    direct fallback, while NEVER proxying localhost/LAN/private target addresses.
    When race_routes=True (for idempotent GET /models), proxy and direct routes race
    concurrently and the first 2xx/401/403 response wins immediately."""
    is_local = _is_private_or_local_url(url)
    proxy_url = None if is_local else _detect_local_proxy()

    def _single(proxies: dict[str, str] | None, req_timeout: float) -> requests.Response:
        sess = requests.Session()
        sess.trust_env = False
        try:
            return sess.request(
                method=method,
                url=url,
                headers=headers,
                json=json_body,
                proxies=proxies,
                timeout=(min(6.0, req_timeout), req_timeout),
            )
        finally:
            sess.close()

    if race_routes and proxy_url and method.upper() == "GET":
        from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

        pool = ThreadPoolExecutor(max_workers=4)
        pending: dict[Any, str] = {}
        proxy_dict = {"http": proxy_url, "https": proxy_url}
        pending[pool.submit(_single, proxy_dict, min(timeout, 9.0))] = "proxy"
        pending[pool.submit(_single, None, min(timeout, 9.0))] = "direct"
        proxy_retries_left = 2
        deadline = _time.monotonic() + max(14.0, timeout + 6.0)
        last_exc_r: Exception | None = None
        last_resp_r: requests.Response | None = None
        try:
            while pending:
                remaining = deadline - _time.monotonic()
                if remaining <= 0:
                    break
                done, _ = wait(list(pending.keys()), timeout=remaining, return_when=FIRST_COMPLETED)
                if not done:
                    break
                for fut in done:
                    kind = pending.pop(fut, "other")
                    try:
                        resp = fut.result()
                        last_resp_r = resp
                        if resp.status_code == 200 or resp.status_code in (401, 403):
                            return resp
                    except requests.RequestException as exc:
                        last_exc_r = exc
                    # Never wait for a slow direct DNS lookup when proxy hit a transient SSL/5xx blip —
                    # immediately fire the next proxy attempt while direct keeps racing in background!
                    if kind == "proxy" and proxy_retries_left > 0:
                        proxy_retries_left -= 1
                        pending[pool.submit(_single, proxy_dict, min(timeout, 9.0))] = "proxy"
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        if last_resp_r is not None:
            return last_resp_r
        if last_exc_r is not None:
            raise last_exc_r
        raise requests.Timeout(f"Request to {url} timed out after racing proxy & direct routes")

    attempts: list[tuple[str, dict[str, str] | None, float]] = []
    if is_local:
        attempts.append(("local_direct", None, timeout))
    elif proxy_url:
        # When a local proxy is active, retry proxy once before falling back to direct
        # (avoids stalling on slow VM NAT DNS when a single proxy connection drops TLS)
        attempts.append((f"proxy1({proxy_url})", {"http": proxy_url, "https": proxy_url}, min(timeout, 22.0)))
        attempts.append((f"proxy2({proxy_url})", {"http": proxy_url, "https": proxy_url}, min(timeout, 22.0)))
        attempts.append(("direct", None, min(timeout, 15.0)))
    else:
        attempts.append(("direct", None, timeout))
        attempts.append(("direct_retry", None, timeout))

    last_exc: Exception | None = None
    last_resp: requests.Response | None = None
    for idx, (_route_name, proxies, req_timeout) in enumerate(attempts):
        try:
            resp = _single(proxies, req_timeout)
            last_resp = resp
            # Retry alternate route on transient upstream gateway errors
            if resp.status_code in (502, 503, 504) and idx + 1 < len(attempts):
                _time.sleep(0.35)
                continue
            return resp
        except requests.RequestException as exc:
            last_exc = exc
            if idx + 1 < len(attempts):
                _time.sleep(0.35)

    if last_resp is not None:
        return last_resp
    assert last_exc is not None
    raise last_exc


def _extract_model_ids_from_payload(payload: Any) -> list[str]:
    ids: list[str] = []
    items: list[Any] = []
    if isinstance(payload, dict):
        if isinstance(payload.get("data"), list):
            items = payload["data"]
        elif isinstance(payload.get("models"), list):
            items = payload["models"]
    elif isinstance(payload, list):
        items = payload

    for item in items:
        if isinstance(item, dict):
            raw = item.get("id") or item.get("name") or item.get("model")
            if raw:
                val = str(raw).strip()
                if val.startswith("models/"):
                    val = val[len("models/"):]
                if val:
                    ids.append(val)
        elif isinstance(item, str) and item.strip():
            ids.append(item.strip())
    return sorted(set(ids))


def _fetch_remote_models(base_url: str, api_key: str, provider_api: str = "openai-completions") -> list[str]:
    clean_base = base_url.strip().rstrip("/")
    if not clean_base:
        raise HTTPException(400, "Base URL 不能为空")
    if not re.match(r"^https?://", clean_base, re.I):
        raise HTTPException(400, "Base URL 必须以 http:// 或 https:// 开头")
    clean_key = api_key.strip()
    if not clean_key:
        raise HTTPException(400, "API Key 不能为空")

    candidates = [f"{clean_base}/models"]
    if not clean_base.endswith(("/v1", "/v1beta")):
        candidates.append(f"{clean_base}/v1/models")

    headers = {
        "Authorization": f"Bearer {clean_key}",
        "Accept": "application/json",
        "User-Agent": "Cairn-CTF/2.0",
    }
    if "anthropic" in (provider_api or "").lower():
        headers["x-api-key"] = clean_key
        headers["anthropic-version"] = "2023-06-01"

    last_err = ""
    for endpoint in candidates:
        try:
            resp = _resilient_ai_http("GET", endpoint, headers=headers, timeout=12.0, race_routes=True)
        except requests.RequestException as exc:
            last_err = f"无法连接 {endpoint}: {exc}"
            continue

        if resp.status_code in (401, 403):
            body_preview = resp.text.strip()[:220]
            raise HTTPException(400, f"API Key 鉴权失败 (HTTP {resp.status_code}): {body_preview}")
        if resp.status_code == 200:
            try:
                payload = resp.json()
            except ValueError:
                last_err = f"{endpoint} 返回非 JSON 内容：{resp.text.strip()[:160]}"
                continue
            ids = _extract_model_ids_from_payload(payload)
            if ids:
                return ids
            last_err = f"{endpoint} 返回的模型列表为空（可尝试手动追加模型 ID）"
            continue
        last_err = f"HTTP {resp.status_code} ({endpoint}): {resp.text.strip()[:200]}"

    raise HTTPException(502, f"获取模型列表失败：{last_err}")


@router.get("/ai/providers")
def list_ai_providers():
    data = _load_ai_profiles()
    out = []
    for p in data.get("providers", []):
        out.append(
            {
                "id": p.get("id", ""),
                "name": p.get("name", ""),
                "base_url": p.get("base_url", ""),
                "api_key_masked": _mask_key(str(p.get("api_key") or "")),
                "provider_api": p.get("provider_api", "openai-completions"),
                "models": p.get("models") or [],
            }
        )
    return {
        "default_provider_id": data.get("default_provider_id", ""),
        "default_model": data.get("default_model", ""),
        "triage_provider_id": data.get("triage_provider_id") or data.get("default_provider_id", ""),
        "triage_model": data.get("triage_model") or data.get("default_model", ""),
        "decision_enabled": bool(data.get("decision_enabled", True)),
        "decision_thinking": str(data.get("decision_thinking") or "high"),
        "providers": out,
    }


@router.post("/ai/providers")
def upsert_ai_provider(body: AIProviderIn):
    data = _load_ai_profiles()
    providers = list(data.get("providers") or [])
    pid = (body.id or "").strip() or f"prov_{_uuid.uuid4().hex[:8]}"
    existing = next((p for p in providers if p.get("id") == pid), None)

    api_key = body.api_key.strip()
    if (not api_key or "..." in api_key) and existing:
        api_key = str(existing.get("api_key") or "")
    if not api_key:
        raise HTTPException(400, "API Key 不能为空")

    entry = {
        "id": pid,
        "name": body.name.strip() or pid,
        "base_url": body.base_url.strip().rstrip("/"),
        "api_key": api_key,
        "provider_api": (body.provider_api or "openai-completions").strip(),
        "models": sorted(set(m.strip() for m in body.models if m and m.strip())),
    }
    if existing:
        providers = [entry if p.get("id") == pid else p for p in providers]
    else:
        providers.append(entry)

    data["providers"] = providers
    if body.set_default or not data.get("default_provider_id"):
        data["default_provider_id"] = pid
        if entry["models"] and (not data.get("default_model") or data.get("default_model") not in entry["models"]):
            data["default_model"] = entry["models"][0]
    _save_ai_profiles(data)
    return {
        "id": entry["id"],
        "name": entry["name"],
        "base_url": entry["base_url"],
        "api_key_masked": _mask_key(entry["api_key"]),
        "provider_api": entry["provider_api"],
        "models": entry["models"],
    }


@router.delete("/ai/providers/{provider_id}", status_code=204)
def delete_ai_provider(provider_id: str):
    data = _load_ai_profiles()
    providers = [p for p in data.get("providers", []) if p.get("id") != provider_id]
    if len(providers) == len(data.get("providers", [])):
        raise HTTPException(404, "Provider not found")
    data["providers"] = providers
    if data.get("default_provider_id") == provider_id:
        data["default_provider_id"] = providers[0]["id"] if providers else ""
        first_models = (providers[0].get("models") or []) if providers else []
        data["default_model"] = first_models[0] if first_models else ""
    if data.get("triage_provider_id") == provider_id:
        data["triage_provider_id"] = data.get("default_provider_id", "")
        data["triage_model"] = data.get("default_model", "")
    _save_ai_profiles(data)


@router.post("/ai/fetch-models")
def fetch_models_adhoc(body: FetchModelsIn):
    models = _fetch_remote_models(body.base_url, body.api_key, body.provider_api)
    return {"models": models, "count": len(models)}


@router.post("/ai/providers/{provider_id}/fetch-models")
def fetch_models_for_provider(
    provider_id: str,
    override: ProviderFetchOverrideIn | None = Body(default=None),
):
    data = _load_ai_profiles()
    providers = list(data.get("providers") or [])
    target = next((p for p in providers if p.get("id") == provider_id), None)
    if not target:
        raise HTTPException(404, "Provider not found")
    base_url = (override.base_url if override and override.base_url else str(target.get("base_url") or "")).strip()
    prov_api = (override.provider_api if override and override.provider_api else str(target.get("provider_api") or "openai-completions")).strip()
    models = _fetch_remote_models(base_url, str(target.get("api_key") or ""), prov_api)
    target["models"] = models
    if not override or not override.base_url:
        _save_ai_profiles(data)
    return {"provider_id": provider_id, "models": models, "count": len(models)}


@router.get("/projects/{project_id}/model")
def get_project_model(project_id: str):
    with get_conn() as conn:
        get_project_or_404(conn, project_id)
    pm = _load_project_models()
    profiles = _load_ai_profiles()
    override = pm.get(project_id) if isinstance(pm.get(project_id), dict) else {}
    global_d_enabled = bool(profiles.get("decision_enabled", True))
    global_d_pid = str(profiles.get("triage_provider_id") or profiles.get("default_provider_id") or "")
    global_d_model = str(profiles.get("triage_model") or profiles.get("default_model") or "")
    global_d_think = str(profiles.get("decision_thinking") or "high")

    exec_pid = str(override.get("provider_id") or profiles.get("default_provider_id") or "")
    exec_model = str(override.get("model") or profiles.get("default_model") or "kimi-k3.2-flash")
    exec_think = str(override.get("thinking") or "auto")
    exec_prov = next((p for p in profiles.get("providers", []) if p.get("id") == exec_pid), None)

    d_pid = str(override.get("decision_provider_id") or "")
    d_model = str(override.get("decision_model") or "")
    d_think = str(override.get("decision_thinking") or "auto")
    eff_d_model = d_model if (d_pid and d_model) else (global_d_model if global_d_enabled else exec_model)

    return {
        "project_id": project_id,
        "is_override": bool(override),
        "provider_id": exec_pid,
        "provider_name": exec_prov.get("name", exec_pid) if exec_prov else "默认配置",
        "model": exec_model,
        "thinking": exec_think,
        "decision_provider_id": d_pid,
        "decision_model": d_model,
        "decision_thinking": d_think,
        "effective_decision_model": eff_d_model,
        "decision_enabled": global_d_enabled,
        "global_decision_model": global_d_model,
        "global_decision_thinking": global_d_think,
    }


@router.put("/projects/{project_id}/model")
def set_project_model(project_id: str, body: ProjectModelSetIn):
    from cairn.server.services import clear_project_reason

    with get_conn() as conn:
        proj = get_project_or_404(conn, project_id)
        current_status = proj["status"]

    profiles = _load_ai_profiles()
    prov = next((p for p in profiles.get("providers", []) if p.get("id") == body.provider_id), None)
    if not prov:
        raise HTTPException(404, f"未找到 AI 配置: {body.provider_id}")
    model = body.model.strip()
    if not model:
        raise HTTPException(400, "模型名称不能为空")
    thinking = (body.thinking or "auto").strip()
    if thinking not in ("auto", "off", "low", "medium", "high", "xhigh"):
        thinking = "auto"

    d_think = (body.decision_thinking or "auto").strip()
    if d_think not in ("auto", "off", "low", "medium", "high", "xhigh"):
        d_think = "auto"

    pm = _load_project_models()
    pm[project_id] = {
        "provider_id": body.provider_id,
        "model": model,
        "thinking": thinking,
        "decision_provider_id": (body.decision_provider_id or "").strip(),
        "decision_model": (body.decision_model or "").strip(),
        "decision_thinking": d_think,
        "updated_at": utcnow(),
    }
    _save_project_models(pm)

    restarted = False
    if current_status == "active" and body.restart_if_running:
        # Cleanly stop current active execution (cancels in-flight worker), then resume with new model!
        with get_conn() as conn:
            conn.execute("UPDATE projects SET status = 'stopped' WHERE id = ?", (project_id,))
            conn.execute("UPDATE intents SET worker = NULL WHERE project_id = ? AND concluded_at IS NULL", (project_id,))
            clear_project_reason(conn, project_id)
        _time.sleep(1.5)
        with get_conn() as conn:
            conn.execute("UPDATE projects SET status = 'active' WHERE id = ?", (project_id,))
        restarted = True
    elif current_status == "stopped" and body.resume_if_stopped:
        with get_conn() as conn:
            conn.execute("UPDATE projects SET status = 'active' WHERE id = ?", (project_id,))
        restarted = True

    return {
        "project_id": project_id,
        "provider_id": body.provider_id,
        "provider_name": prov.get("name", body.provider_id),
        "model": model,
        "thinking": thinking,
        "restarted": restarted,
    }


# ═══════════ AI DIFFICULTY TRIAGE / DECISION ENGINE ═══════════

class TriageConfigIn(BaseModel):
    provider_id: str
    model: str
    decision_enabled: bool = True
    decision_thinking: str = "high"


class TriageRequestIn(BaseModel):
    title: str = ""
    origin: str = ""
    goal: str = ""
    hints: list[str] = []
    attachment_names: list[str] = []
    provider_id: str | None = None
    model: str | None = None


TRIAGE_SYSTEM_PROMPT = """你是资深 CTF 竞赛总指挥与全赛道难度评估专家，支持 Web、Pwn、Crypto、Reverse、Misc、AI 六大赛道（远程容器题与静态附件题均支持）。
请严格只输出一个合法 JSON 对象，不要输出任何额外文字或 Markdown 代码块包裹。JSON 字段必须严格如下：
{
  "track": "web" | "pwn" | "crypto" | "reverse" | "misc" | "ai",
  "difficulty": "easy" | "medium" | "hard" | "hell",
  "difficulty_label": "简单（速通）" | "中等" | "困难（深度攻坚）" | "极难（压轴攻坚）",
  "difficulty_score": 1到10的整数,
  "recommended_thinking": "medium" | "high" | "xhigh",
  "recommended_workers": 1到4的整数,
  "recommended_bootstrap": true 或 false,
  "reason": "1~2句简明技术判断依据（指出题型考点与关键方向）",
  "first_step_hint": "1句给执行层AI的精准首步建议（具体可执行）"
}
自动调参准则：
- easy (1-3分)：常规单步题 -> recommended_thinking="medium", recommended_workers=1, recommended_bootstrap=true。
- medium (4-6分)：需要2~3步组合分析或脚本求解 -> recommended_thinking="high", recommended_workers=2, recommended_bootstrap=true。
- hard (7-8分)：复杂多步链、强保护二进制、复杂逆向/密码/协议 -> recommended_thinking="xhigh", recommended_workers=3, recommended_bootstrap=true。
- hell (9-10分)：压轴复杂综合题 -> recommended_thinking="xhigh", recommended_workers=4, recommended_bootstrap=false。
"""


def _extract_json_obj(raw_text: str) -> dict[str, Any]:
    cleaned = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.S).strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        obj = json.loads(cleaned)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    m = re.search(r"\{.*\}", cleaned, flags=re.S)
    if m:
        obj = json.loads(m.group(0))
        if isinstance(obj, dict):
            return obj
    raise ValueError(f"模型未返回合法 JSON: {cleaned[:200]}")


def _call_triage_llm(provider: dict[str, Any], model: str, user_prompt: str, *, timeout: float = 20.0) -> str:
    base_url = str(provider.get("base_url") or "").strip().rstrip("/")
    api_key = str(provider.get("api_key") or "").strip()
    api_type = str(provider.get("provider_api") or "openai-completions").strip()
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "User-Agent": "Cairn-CISCN-Triage/1.0",
    }

    if "anthropic" in api_type:
        url = f"{base_url}/v1/messages" if not base_url.endswith("/v1") else f"{base_url}/messages"
        headers["anthropic-version"] = "2023-06-01"
        payload = {
            "model": model,
            "max_tokens": 900,
            "system": TRIAGE_SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": user_prompt}],
        }
    elif "responses" in api_type:
        url = f"{base_url}/responses"
        payload = {
            "model": model,
            "stream": False,
            "input": [
                {"role": "system", "content": TRIAGE_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
        }
    else:
        url = f"{base_url}/chat/completions"
        payload = {
            "model": model,
            "temperature": 0.2,
            "max_tokens": 900,
            "messages": [
                {"role": "system", "content": TRIAGE_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
        }

    try:
        resp = _resilient_ai_http("POST", url, headers=headers, json_body=payload, timeout=timeout)
    except Exception as exc:
        raise HTTPException(502, f"决策器模型请求异常: {exc}") from exc
    if not (200 <= resp.status_code < 300):
        raise HTTPException(502, f"决策器模型调用失败 (HTTP {resp.status_code}): {resp.text[:300]}")
    try:
        data = resp.json()
    except ValueError as exc:
        raise HTTPException(502, f"决策器模型返回非 JSON: {resp.text[:200]}") from exc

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
        return str(msg.get("content") or "").strip()
    raise HTTPException(502, "决策器模型返回空响应")


@router.put("/ai/triage-config")
def save_triage_config(body: TriageConfigIn):
    data = _load_ai_profiles()
    prov = next((p for p in data.get("providers", []) if p.get("id") == body.provider_id), None)
    if not prov:
        raise HTTPException(404, f"未找到 AI 配置: {body.provider_id}")
    model = body.model.strip()
    if not model:
        raise HTTPException(400, "决策器模型不能为空")
    d_think = (body.decision_thinking or "high").strip()
    if d_think not in ("auto", "off", "low", "medium", "high", "xhigh"):
        d_think = "high"
    data["triage_provider_id"] = body.provider_id
    data["triage_model"] = model
    data["decision_enabled"] = bool(body.decision_enabled)
    data["decision_thinking"] = d_think
    _save_ai_profiles(data)
    return {
        "triage_provider_id": body.provider_id,
        "triage_provider_name": prov.get("name", body.provider_id),
        "triage_model": model,
        "decision_enabled": bool(body.decision_enabled),
        "decision_thinking": d_think,
    }


@router.post("/ai/triage")
def run_ai_triage(body: TriageRequestIn):
    if not (body.title.strip() or body.origin.strip() or body.goal.strip()):
        raise HTTPException(400, "请先填写题目标题、起点或目标信息后再评估")

    data = _load_ai_profiles()
    providers = data.get("providers") or []
    pid = (body.provider_id or data.get("triage_provider_id") or data.get("default_provider_id") or "").strip()
    prov = next((p for p in providers if p.get("id") == pid), None) or (providers[0] if providers else None)
    if not prov:
        raise HTTPException(400, "请先在「AI 模型配置」中添加至少一个 AI 接口")

    model = (body.model or data.get("triage_model") or data.get("default_model") or "").strip()
    if not model:
        models = prov.get("models") or []
        model = models[0] if models else "kimi-k3.2-flash"

    hints_txt = "\n".join(f"- {h.strip()}" for h in body.hints if h and h.strip()) or "无"
    files_txt = ", ".join(body.attachment_names) if body.attachment_names else "无"
    user_prompt = (
        f"题目名称：{body.title.strip() or '未命名'}\n"
        f"起点（Origin）：{body.origin.strip() or '未提供'}\n"
        f"目标（Goal）：{body.goal.strip() or '获取真实 Flag'}\n"
        f"已有提示（Hints）：\n{hints_txt}\n"
        f"附件列表：{files_txt}\n\n"
        "请判断该题的赛道、难度等级与评分，推荐最合适的档位（fast 抢血档 / heavy 重炮档）与思考深度，并给出一句首步突破建议。"
    )

    raw = _call_triage_llm(prov, model, user_prompt)
    try:
        verdict = _extract_json_obj(raw)
    except Exception as exc:
        raise HTTPException(502, f"决策器解析失败：{exc}") from exc

    diff = str(verdict.get("difficulty") or "medium").lower()
    if diff not in ("easy", "medium", "hard", "hell"):
        diff = "medium"
    diff_labels = {
        "easy": "简单（抢血速通）",
        "medium": "中等",
        "hard": "困难（重炮攻坚）",
        "hell": "极难（压轴/需人工辅助）",
    }
    tier = str(verdict.get("recommended_tier") or ("heavy" if diff in ("hard", "hell") else "fast")).lower()
    if tier not in ("fast", "heavy"):
        tier = "heavy" if diff in ("hard", "hell") else "fast"
    thinking = str(verdict.get("recommended_thinking") or ("xhigh" if tier == "heavy" else "medium")).lower()
    if thinking not in ("off", "low", "medium", "high", "xhigh"):
        thinking = "xhigh" if tier == "heavy" else "medium"
    try:
        score = max(1, min(10, int(verdict.get("difficulty_score", 5))))
    except Exception:
        score = 5

    raw_track = str(verdict.get("track") or "auto").strip().lower()
    if raw_track not in ("web", "pwn", "crypto", "reverse", "misc", "ai"):
        raw_track = "web" if "web" in raw_track else ("pwn" if "pwn" in raw_track else "auto")
    try:
        rec_workers = max(1, min(4, int(verdict.get("recommended_workers", 3 if diff in ("hard", "hell") else 2))))
    except Exception:
        rec_workers = 3 if diff in ("hard", "hell") else 2

    return {
        "triage_model": model,
        "triage_provider_name": prov.get("name", pid),
        "track": raw_track,
        "difficulty": diff,
        "difficulty_label": str(verdict.get("difficulty_label") or diff_labels[diff]),
        "difficulty_score": score,
        "recommended_tier": tier,
        "recommended_tier_label": "深度攻坚" if tier == "heavy" else "标准速通",
        "recommended_thinking": thinking,
        "recommended_workers": rec_workers,
        "recommended_bootstrap": bool(verdict.get("recommended_bootstrap", True)),
        "reason": str(verdict.get("reason") or "").strip(),
        "first_step_hint": str(verdict.get("first_step_hint") or "").strip(),
    }


# ═══════════ HUMAN-IN-THE-LOOP INTERVENTION QUEUE ═══════════

HUMAN_REQUESTS_FILE = CONFIGS_DIR / "human_requests.json"


class HumanReplyIn(BaseModel):
    reply: str = ""
    new_origin: str | None = None
    resume: bool = True
    actor: str = "Human"


def _load_human_requests() -> dict[str, Any]:
    if not HUMAN_REQUESTS_FILE.is_file():
        return {}
    try:
        data = json.loads(HUMAN_REQUESTS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_human_requests(data: dict[str, Any]) -> None:
    CONFIGS_DIR.mkdir(parents=True, exist_ok=True)
    HUMAN_REQUESTS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


@router.get("/human-requests")
def list_human_requests():
    data = _load_human_requests()
    pending: list[dict[str, Any]] = []
    dirty = False
    with get_conn() as conn:
        for pid, item in list(data.items()):
            if not isinstance(item, dict) or item.get("status") != "pending":
                continue
            row = conn.execute("SELECT id, title, status FROM projects WHERE id = ?", (pid,)).fetchone()
            if row is None or row["status"] == "completed":
                data.pop(pid, None)
                dirty = True
                continue
            origin_row = conn.execute(
                "SELECT description FROM facts WHERE project_id = ? AND id = 'origin'",
                (pid,),
            ).fetchone()
            enriched = dict(item)
            enriched["title"] = row["title"]
            enriched["project_status"] = row["status"]
            enriched["current_origin"] = origin_row["description"] if origin_row else ""
            pending.append(enriched)
    if dirty:
        _save_human_requests(data)
    pending.sort(key=lambda x: x.get("created_at") or "", reverse=True)
    return {"pending": pending, "count": len(pending)}


@router.post("/projects/{project_id}/human-reply")
def reply_human_intervention(project_id: str, body: HumanReplyIn):
    with get_conn() as conn:
        proj = get_project_or_404(conn, project_id)
        if proj["status"] == "completed":
            raise HTTPException(409, "该项目已完成")

        reply_text = (body.reply or "").strip()
        new_origin = body.new_origin.strip() if body.new_origin is not None else None
        origin_updated = False

        if new_origin:
            cur = conn.execute(
                "SELECT description FROM facts WHERE project_id = ? AND id = 'origin'",
                (project_id,),
            ).fetchone()
            if cur is None or cur["description"].strip() != new_origin:
                conn.execute(
                    "UPDATE facts SET description = ? WHERE project_id = ? AND id = 'origin'",
                    (new_origin, project_id),
                )
                origin_updated = True

        if not reply_text and not origin_updated:
            raise HTTPException(400, "请填写回复信息或更新起点（新靶机地址）")

        hint_parts = []
        if origin_updated and new_origin:
            hint_parts.append(f"【最新环境/起点已更新】{new_origin}")
        if reply_text:
            hint_parts.append(f"【人工回复】{reply_text}")
        hint_content = "\n".join(hint_parts)

        hid = next_hint_id(conn, project_id)
        now = utcnow()
        conn.execute(
            "INSERT INTO hints (id, project_id, content, creator, created_at) VALUES (?, ?, ?, ?, ?)",
            (hid, project_id, hint_content, body.actor or "Human", now),
        )

        if body.resume and proj["status"] == "stopped":
            conn.execute("UPDATE projects SET status = 'active' WHERE id = ?", (project_id,))

    data = _load_human_requests()
    if project_id in data and isinstance(data[project_id], dict):
        data[project_id]["status"] = "resolved"
        data[project_id]["resolved_at"] = utcnow()
        data[project_id]["human_reply"] = reply_text
        _save_human_requests(data)

    return {
        "project_id": project_id,
        "resolved": True,
        "origin_updated": origin_updated,
        "resumed": bool(body.resume),
    }


@router.post("/projects/{project_id}/human-dismiss")
def dismiss_human_intervention(project_id: str):
    data = _load_human_requests()
    if project_id in data and isinstance(data[project_id], dict):
        data[project_id]["status"] = "dismissed"
        data[project_id]["resolved_at"] = utcnow()
        _save_human_requests(data)
    return {"project_id": project_id, "dismissed": True}
