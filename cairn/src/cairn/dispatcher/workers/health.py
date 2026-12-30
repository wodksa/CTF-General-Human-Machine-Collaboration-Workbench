from __future__ import annotations

import ipaddress
import os
import socket
from dataclasses import dataclass
from urllib.parse import urlparse

import requests

DETAIL_LIMIT = 200


@dataclass(slots=True)
class HealthResult:
    ok: bool
    status: int | None
    detail: str


def _auto_fallback_proxies(url: str) -> dict[str, str] | None:
    if not os.environ.get("CAIRN_CISCN_ROOT"):
        return None
    try:
        host = (urlparse(url).hostname or "").strip().lower()
    except Exception:
        return None
    if not host or host in ("localhost", "api") or host.endswith((".local", ".lan")):
        return None
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_loopback or ip.is_private or ip.is_link_local:
            return None
    except ValueError:
        pass
    for port in (7897, 7890, 10809, 10808):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.06):
                p = f"http://127.0.0.1:{port}"
                return {"http": p, "https": p}
        except OSError:
            continue
    return None


def http_ping(
    url: str,
    *,
    headers: dict[str, str],
    json_body: dict,
    timeout: float,
    proxies: dict[str, str] | None = None,
) -> HealthResult:
    """POST a tiny request to an LLM endpoint and judge health by the HTTP status.

    Healthy = a 2xx response (endpoint reachable, key accepted, model callable). Any other
    status, or a connection/timeout error, is unhealthy. The dispatcher runs this in-process
    instead of shelling a curl into a container.
    """
    eff_proxies = proxies if proxies is not None else _auto_fallback_proxies(url)
    try:
        response = requests.post(url, headers=headers, json=json_body, timeout=timeout, proxies=eff_proxies)
    except requests.RequestException as exc:
        if eff_proxies is not None and proxies is None:
            try:
                response = requests.post(url, headers=headers, json=json_body, timeout=timeout, proxies=None)
            except requests.RequestException as exc2:
                return HealthResult(ok=False, status=None, detail=_clip(str(exc2)))
        else:
            return HealthResult(ok=False, status=None, detail=_clip(str(exc)))
    ok = 200 <= response.status_code < 300
    return HealthResult(ok=ok, status=response.status_code, detail="" if ok else _clip(response.text))


def proxies_from_env(env: dict[str, str]) -> dict[str, str] | None:
    """Build a requests proxies dict from the worker's env so the health check follows the
    same outbound proxy the worker would use (e.g. a common_env http(s)_proxy)."""
    all_proxy = env.get("all_proxy") or env.get("ALL_PROXY")
    http = env.get("http_proxy") or env.get("HTTP_PROXY") or all_proxy
    https = env.get("https_proxy") or env.get("HTTPS_PROXY") or all_proxy
    proxies: dict[str, str] = {}
    if http:
        proxies["http"] = http
    if https:
        proxies["https"] = https
    return proxies or None


def _clip(text: str) -> str:
    compact = " ".join(text.split())
    return compact if len(compact) <= DETAIL_LIMIT else compact[:DETAIL_LIMIT] + "..."
