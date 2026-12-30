from __future__ import annotations

import json
from concurrent.futures import Future
from pathlib import Path

from fastapi.testclient import TestClient

from cairn.dispatcher.config import WorkerConfig
from cairn.dispatcher.models import RunningTask
from cairn.dispatcher.runtime.cancellation import TaskCancellation
from cairn.dispatcher.scheduler.loop import DispatcherLoop
from cairn.dispatcher.workers.adapters.pi import PiDriver
from cairn.server.app import app
from cairn.server.models import ProjectSummary

from conftest import make_config


def _summary(project_id: str, status: str = "active") -> ProjectSummary:
    return ProjectSummary(
        id=project_id,
        title=project_id,
        status=status,
        bootstrap_enabled=True,
        created_at="2026-01-01T00:00:00Z",
        fact_count=2,
        intent_count=0,
        working_intent_count=0,
        unclaimed_intent_count=0,
        hint_count=0,
    )


def test_pi_driver_isolates_agent_dir_by_model() -> None:
    base_env = {
        "PI_BASE_URL": "https://api.example.com/v1",
        "PI_API_KEY": "secret",
        "PI_PROVIDER_API": "openai-completions",
    }
    w_exec = WorkerConfig.model_validate(
        {
            "name": "pi_primary",
            "type": "pi",
            "task_types": ["explore"],
            "max_running": 4,
            "priority": 0,
            "env": {**base_env, "PI_MODEL": "kimi-k3.2-flash"},
        }
    )
    w_reason = w_exec.model_copy(update={"env": {**w_exec.env, "PI_MODEL": "claude-opus-4-6"}})

    dir_exec = PiDriver._agent_dir(w_exec)
    dir_reason = PiDriver._agent_dir(w_reason)
    assert dir_exec != dir_reason
    assert dir_exec == PiDriver._agent_dir(w_exec)


def test_fair_share_scheduler_guarantees_first_slot_and_respects_priority(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CAIRN_CISCN_ROOT", str(tmp_path))
    cfg_dir = tmp_path / "configs"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "runtime_limits.json").write_text(
        json.dumps({"max_workers": 4, "max_running_projects": 4, "max_project_workers": 2}),
        encoding="utf-8",
    )
    (cfg_dir / "project_meta.json").write_text(
        json.dumps(
            {
                "p1": {"priority": "low"},
                "p2": {"priority": "normal"},
                "p3": {"priority": "high"},
                "p4": {"priority": "normal"},
            }
        ),
        encoding="utf-8",
    )

    loop = DispatcherLoop.__new__(DispatcherLoop)
    loop.config = make_config()
    loop.futures = {}
    loop.runtime_project_ids = set()
    loop.reason_checkpoints = {}
    loop.cleanup_futures = {}
    loop._cleanup_pending = set()
    loop._inactive_cleanup_done = {}
    loop.worker_unhealthy_until = {}
    loop.worker_rejected_until = {}
    loop._log_state = {}
    loop.project_cursor = 0

    dispatched: list[str] = []

    def fake_dispatch(summary: ProjectSummary) -> bool:
        dispatched.append(summary.id)
        f: Future[str] = Future()
        loop.futures[f] = RunningTask(summary.id, "explore", "w", TaskCancellation())
        loop.runtime_project_ids.add(summary.id)
        return True

    loop._try_dispatch_project = fake_dispatch  # type: ignore[method-assign]

    summaries = [_summary("p1"), _summary("p2"), _summary("p3"), _summary("p4")]
    loop._dispatch_available(summaries)

    # All 4 projects got 1 fair-share slot (no starvation!) and high-priority p3 went first!
    assert dispatched[0] == "p3"
    assert set(dispatched) == {"p1", "p2", "p3", "p4"}
    assert len(dispatched) == 4


def test_workbench_limits_compliance_flag_loop_and_warroom(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CAIRN_CISCN_ROOT", str(tmp_path))
    monkeypatch.setattr("cairn.server.db._db_path", None)
    monkeypatch.setattr("cairn.server.db.DEFAULT_DB", tmp_path / "cairn.db")

    with TestClient(app) as client:
        # 1. Dynamic runtime limits & hardware estimation
        r = client.put(
            "/ciscn/runtime/limits",
            json={"max_running_projects": 6, "max_project_workers": 3, "max_workers": 12},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["limits"] == {"max_running_projects": 6, "max_project_workers": 3, "max_workers": 12}
        assert body["assessment"]["level"] in ("safe", "warn", "overload")

        # 2. Create competition in manual mode -> compliance guard must return 403 on sync/submit
        comp = client.post(
            "/ciscn/competitions",
            json={
                "name": "CISCN-Test",
                "flag_regex": r"CISCN\{[^}\r\n]{3,60}\}",
                "compliance_mode": "manual",
                "platform_type": "ctfd",
                "platform_config": {"url": "http://127.0.0.1:9999"},
                "wp_template": "# CustomWP {title}\nFlag: {flag}\n",
            },
        ).json()
        cid = comp["id"]
        assert client.post(f"/ciscn/competitions/{cid}/platform/sync").status_code == 403

        # 3. Create project, assign competition & track
        proj = client.post(
            "/projects",
            json={"title": "EasyWeb", "origin": "http://127.0.0.1:18080", "goal": "Get flag"},
        ).json()
        pid = proj["project"]["id"]
        mr = client.put(
            f"/ciscn/projects/{pid}/meta",
            json={"competition_id": cid, "track": "web", "priority": "high"},
        )
        assert mr.status_code == 200
        assert mr.json()["track"] == "web"

        # 4. Simulate AI finding candidate flag -> must pause project & surface to War Room
        fr = client.post(
            "/ciscn/internal/flag-found",
            json={
                "project_id": pid,
                "from_facts": ["origin"],
                "description": "Found CISCN{wrong_first_try}",
                "text": "Found CISCN{wrong_first_try}",
                "worker": "pi_primary",
                "is_complete": True,
            },
        )
        assert fr.status_code == 200
        assert fr.json()["action"] == "pause_for_human"
        assert client.get(f"/projects/{pid}").json()["project"]["status"] == "stopped"

        wr = client.get("/ciscn/warroom").json()
        assert wr["stats"]["pending_confirm"] == 1
        assert wr["flag_alerts"][0]["flag"] == "CISCN{wrong_first_try}"

        # 5. User clicks Flag Reject -> project resumes active & hint is injected
        rr = client.post(
            f"/ciscn/projects/{pid}/flag/reject",
            json={"flag": "CISCN{wrong_first_try}", "note": "fake flag"},
        )
        assert rr.status_code == 200
        pdetail = client.get(f"/projects/{pid}").json()
        assert pdetail["project"]["status"] == "active"
        assert any("CISCN{wrong_first_try}" in h["content"] for h in pdetail["hints"])

        # 6. User clicks Flag Confirm -> project completes & AI/template WP generated
        cr = client.post(
            f"/ciscn/projects/{pid}/flag/confirm",
            json={"flag": "CISCN{real_flag_2026}", "generate_wp": False},
        )
        assert cr.status_code == 200
        assert client.get(f"/projects/{pid}").json()["project"]["status"] == "completed"

        # Sync WP generation using custom template fallback (no real API key in test)
        wpr = client.post(f"/ciscn/projects/{pid}/wp/generate?sync=true")
        assert wpr.status_code == 200
        assert "CustomWP EasyWeb" in wpr.json()["markdown"]
        assert "CISCN{real_flag_2026}" in wpr.json()["markdown"]

        # 7. Auto-tune automatically classifies Pwn vs Web without manual fast/heavy tiers
        pwn_proj = client.post(
            "/projects",
            json={"title": "StackPwn", "origin": "nc 10.0.0.5 9999 with libc elf", "goal": "Get flag"},
        ).json()
        pwn_id = pwn_proj["project"]["id"]
        tr = client.post(f"/ciscn/projects/{pwn_id}/auto-tune", json={"use_llm": False})
        assert tr.status_code == 200
        td = tr.json()
        assert td["verdict"]["track"] == "pwn"
        assert td["verdict"]["recommended_thinking"] == "xhigh"
        assert td["meta"]["auto_workers"] == 3

        # 8. Raw AI session JSONL download endpoint (mock container lookup so host Docker state never leaks into test)
        monkeypatch.setattr("cairn.server.routers.workbench._extract_raw_session_jsonl", lambda _pid: ("", 0))
        chk = client.get(f"/ciscn/projects/{pid}/session-jsonl?check=true")
        assert chk.status_code == 200
        assert chk.json()["available"] is False
        monkeypatch.setattr(
            "cairn.server.routers.workbench._extract_raw_session_jsonl",
            lambda _pid: ('{"type":"session","id":"s1"}\n{"type":"message","role":"assistant"}\n', 1),
        )
        dl = client.get(f"/ciscn/projects/{pid}/session-jsonl")
        assert dl.status_code == 200
        assert '"type":"session"' in dl.text
        assert "_session.jsonl" in dl.headers["content-disposition"]

        # 9. Deleting a competition reassigns its projects back to default_ctf (never orphaned!)
        dr_comp = client.delete(f"/ciscn/competitions/{cid}")
        assert dr_comp.status_code == 204
        assert client.get(f"/ciscn/projects/{pid}/meta").json()["competition_id"] == "default_ctf"

        # 10. Deleting a project cleans up sidecar metadata
        dr_proj = client.delete(f"/projects/{pid}")
        assert dr_proj.status_code == 204
        meta_raw = json.loads((tmp_path / "configs" / "project_meta.json").read_text(encoding="utf-8"))
        assert pid not in meta_raw


def test_extract_model_ids_supports_openai_gemini_and_lists() -> None:
    from cairn.server.routers.ciscn import _extract_model_ids_from_payload

    assert _extract_model_ids_from_payload({"data": [{"id": "b"}, {"id": "a"}]}) == ["a", "b"]
    assert _extract_model_ids_from_payload({"models": [{"name": "models/gemini-2.5-pro"}]}) == ["gemini-2.5-pro"]
    assert _extract_model_ids_from_payload(["m2", "m1"]) == ["m1", "m2"]


def test_provider_fetch_models_handles_empty_json_body(tmp_path: Path, monkeypatch) -> None:
    import cairn.server.routers.ciscn as ciscn_mod

    monkeypatch.setattr(ciscn_mod, "CONFIGS_DIR", tmp_path / "configs")
    monkeypatch.setattr(ciscn_mod, "AI_PROFILES_FILE", tmp_path / "configs" / "ai_profiles.json")
    monkeypatch.setattr(ciscn_mod, "_fetch_remote_models", lambda base_url, api_key, provider_api="openai-completions": ["m-a", "m-b"])

    with TestClient(app) as client:
        up = client.post(
            "/ciscn/ai/providers",
            json={"name": "TestP", "base_url": "https://api.example.com/v1", "api_key": "sk-test-1234567890", "set_default": True},
        )
        assert up.status_code == 200
        pid = up.json()["id"]
        # Empty body WITH Content-Type: application/json (exactly what frontend api() sends!)
        r1 = client.post(f"/ciscn/ai/providers/{pid}/fetch-models", headers={"Content-Type": "application/json"})
        assert r1.status_code == 200
        assert r1.json()["models"] == ["m-a", "m-b"]
        # Explicit override JSON body
        r2 = client.post(
            f"/ciscn/ai/providers/{pid}/fetch-models",
            json={"base_url": "https://api2.example.com/v1", "provider_api": "openai-completions"},
        )
        assert r2.status_code == 200
        assert r2.json()["count"] == 2

