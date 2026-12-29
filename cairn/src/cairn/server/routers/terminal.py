from __future__ import annotations

import asyncio
import json
import os
import re
import signal
import struct
import subprocess
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from cairn.server.routers.ciscn import _container_name, _get_docker_container

try:
    import fcntl
    import pty
    import termios
except ImportError:  # pragma: no cover - Windows dev host
    fcntl = None  # type: ignore[assignment]
    pty = None  # type: ignore[assignment]
    termios = None  # type: ignore[assignment]

router = APIRouter(prefix="/ciscn", tags=["terminal"])

SAFE_TARGET_RE = re.compile(r"^[a-zA-Z0-9._-]{1,80}$")


def _set_winsize(fd: int, rows: int, cols: int) -> None:
    if fcntl is None or termios is None:
        return
    try:
        rows = max(8, min(200, int(rows)))
        cols = max(20, min(400, int(cols)))
        winsize = struct.pack("HHHH", rows, cols, 0, 0)
        fcntl.ioctl(fd, termios.TIOCSWINSZ, winsize)
    except OSError:
        pass


def _resolve_shell_argv(target: str) -> tuple[list[str], str]:
    if target == "host":
        shell = "/bin/bash" if os.path.exists("/bin/bash") else "/bin/sh"
        return [shell, "-l"], "Kali Host Shell"

    cname = _container_name(target)
    client, container = _get_docker_container(target)
    if container is not None:
        try:
            container.reload()
            status = str(container.attrs.get("State", {}).get("Status") or "")
            if status != "running":
                container.start()
            return [
                "docker",
                "exec",
                "-it",
                "-u",
                "kali",
                "-w",
                "/home/kali/workspace",
                "-e",
                "TERM=xterm-256color",
                cname,
                "/bin/bash",
            ], f"Container {cname}"
        except Exception:
            pass
        finally:
            if client is not None:
                client.close()

    # Fallback: host shell at the project's uploads directory if container not created yet
    uploads_dir = os.path.join(os.environ.get("CAIRN_CISCN_ROOT", "/opt/cairn-ciscn"), "uploads", target)
    os.makedirs(uploads_dir, exist_ok=True)
    shell = "/bin/bash" if os.path.exists("/bin/bash") else "/bin/sh"
    return [shell, "-lc", f"cd {uploads_dir!r} && echo '[提示] 容器 {cname} 尚未启动，已临时打开本题宿主机目录，容器启动后可点击重连。' && exec {shell} -l"], f"Host Fallback ({target})"


@router.websocket("/ws/terminal/{target}")
async def ws_terminal(websocket: WebSocket, target: str):
    await websocket.accept()
    if pty is None:
        await websocket.send_text("\r\n[Terminal unavailable on non-POSIX host]\r\n")
        await websocket.close()
        return

    clean_target = (target or "host").strip()
    if not SAFE_TARGET_RE.match(clean_target):
        await websocket.send_text("\r\n[Invalid terminal target]\r\n")
        await websocket.close()
        return

    argv, label = _resolve_shell_argv(clean_target)
    master_fd, slave_fd = pty.openpty()
    _set_winsize(master_fd, 28, 110)

    env = dict(os.environ)
    env.setdefault("TERM", "xterm-256color")
    env.setdefault("LANG", "C.UTF-8")

    proc: subprocess.Popen[bytes] | None = None
    try:
        proc = subprocess.Popen(
            argv,
            stdin=slave_fd,
            stdout=slave_fd,
            stderr=slave_fd,
            env=env,
            preexec_fn=os.setsid,
            close_fds=True,
        )
    except Exception as exc:
        os.close(master_fd)
        os.close(slave_fd)
        await websocket.send_text(f"\r\n[Failed to start terminal ({label}): {exc}]\r\n")
        await websocket.close()
        return
    finally:
        try:
            os.close(slave_fd)
        except OSError:
            pass

    os.set_blocking(master_fd, False)
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[bytes | None] = asyncio.Queue()

    def _on_pty_read() -> None:
        try:
            chunk = os.read(master_fd, 4096)
            if chunk:
                queue.put_nowait(chunk)
            else:
                queue.put_nowait(None)
        except BlockingIOError:
            return
        except OSError:
            queue.put_nowait(None)

    loop.add_reader(master_fd, _on_pty_read)

    async def _pty_to_ws() -> None:
        try:
            while True:
                data = await queue.get()
                if data is None:
                    break
                await websocket.send_text(data.decode("utf-8", errors="replace"))
        except Exception:
            pass

    async def _ws_to_pty() -> None:
        try:
            while True:
                msg: dict[str, Any] = await websocket.receive()
                mtype = msg.get("type")
                if mtype == "websocket.disconnect":
                    break
                raw_text = msg.get("text")
                raw_bytes = msg.get("bytes")
                if raw_text is not None:
                    if raw_text.startswith("{") and '"type"' in raw_text:
                        try:
                            ctrl = json.loads(raw_text)
                            if isinstance(ctrl, dict) and ctrl.get("type") == "resize":
                                _set_winsize(master_fd, int(ctrl.get("rows", 28)), int(ctrl.get("cols", 110)))
                                continue
                        except Exception:
                            pass
                    os.write(master_fd, raw_text.encode("utf-8", errors="ignore"))
                elif raw_bytes is not None:
                    os.write(master_fd, raw_bytes)
        except (WebSocketDisconnect, OSError):
            pass

    reader_task = asyncio.create_task(_pty_to_ws())
    writer_task = asyncio.create_task(_ws_to_pty())
    try:
        done, pending = await asyncio.wait(
            [reader_task, writer_task],
            return_when=asyncio.FIRST_COMPLETED,
        )
        for p in pending:
            p.cancel()
    finally:
        try:
            loop.remove_reader(master_fd)
        except Exception:
            pass
        try:
            os.close(master_fd)
        except OSError:
            pass
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except Exception:
                try:
                    proc.terminate()
                except Exception:
                    pass
            try:
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        try:
            await websocket.close()
        except Exception:
            pass
