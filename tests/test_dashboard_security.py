"""Security, validation, and full HTTP route tests for harnessxgate.dashboard."""

from __future__ import annotations

import http.client
import http.server
import json
import pathlib
import socket
import threading
import time
from collections.abc import Iterator
from typing import Any
from unittest import mock

import pytest

from harnessxgate import command_center, context_seeder, dashboard, router, sandbox, skills, team, wsl_bridge

TEST_TOKEN = "test-dash-token-0123456789abcdef"


def _raw_http_request(
    port: int,
    method: str,
    path: str,
    headers: dict[str, str],
    body: bytes = b"",
) -> tuple[int, dict[str, str], bytes]:
    """Send an HTTP/1.1 request over a raw socket so tests can forge Host/Content-Length headers."""
    lines = [f"{method} {path} HTTP/1.1"]
    for key, val in headers.items():
        lines.append(f"{key}: {val}")
    lines.append("Connection: close")
    raw_req = ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + body

    with socket.create_connection(("127.0.0.1", port), timeout=5.0) as sock:
        sock.sendall(raw_req)
        chunks: list[bytes] = []
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)

    raw_resp = b"".join(chunks)
    head, _, payload = raw_resp.partition(b"\r\n\r\n")
    head_lines = head.decode("latin-1").split("\r\n")
    status = int(head_lines[0].split(" ", 2)[1])
    resp_headers: dict[str, str] = {}
    for line in head_lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            resp_headers[k.strip().lower()] = v.strip()
    return status, resp_headers, payload


@pytest.fixture
def dash_env(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """Isolated loopback DashboardHandler server on an ephemeral port with mocked external probes."""
    monkeypatch.setattr(router, "HOME_DIR", tmp_path)
    monkeypatch.setattr(router, "STATE_PATH", tmp_path / "fleet_state.json")
    monkeypatch.setattr(router, "EVENTS_LOG_PATH", tmp_path / "fleet_events.log")
    monkeypatch.setattr(router, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(dashboard, "_RUN_TOKEN", TEST_TOKEN)
    monkeypatch.setattr(dashboard, "_ACTIVE_SERVER", None)
    monkeypatch.delenv("HARNESSXGATE_DASHBOARD_WORKDIR", raising=False)

    # Reset module caches cleanly before each test
    dashboard._health_cache["t"] = 0.0
    dashboard._health_cache["data"] = None
    dashboard._center_cache["t"] = 0.0
    dashboard._center_cache["data"] = None

    health_mock = mock.MagicMock(
        return_value={
            "opencode": {"status": "healthy", "model_count": 4},
            "freellmapi": {"status": "healthy", "model_count": 2},
        }
    )
    center_mock = mock.MagicMock(
        return_value={
            "ok": True,
            "boards": {"readonly_verified": True, "projects": []},
            "team": {"project_count": 0, "mission_count": 0, "open_escalation_count": 0, "projects": [], "escalations": []},
            "skills": {"agent_count": 2, "skill_count": 5, "ecc_mounted": False},
            "catalog": {"total": 0, "live": 0, "on_cooldown": 0},
            "opencode_qualification": {"qualified": False},
            "container_sandbox": {"available": False},
        }
    )
    doctor_mock = mock.MagicMock(return_value={"host_os": "windows", "distro": None, "checks": []})
    skills_summary_mock = mock.MagicMock(return_value={"ok": True, "agent_count": 1, "skill_count": 3, "ecc_mounted": False})
    convos_mock = mock.MagicMock(return_value={"ok": True, "total": 1, "counts": {"copilot": 1}, "conversations": []})

    monkeypatch.setattr(router, "check_all_health", health_mock)
    monkeypatch.setattr(command_center, "get_command_center_snapshot", center_mock)
    monkeypatch.setattr(wsl_bridge, "run_doctor", doctor_mock)
    monkeypatch.setattr(skills.SkillPackRegistry, "summary", lambda self: skills_summary_mock())
    monkeypatch.setattr(context_seeder, "list_all_conversations", convos_mock)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), dashboard.DashboardHandler)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        yield {
            "port": port,
            "tmp_path": tmp_path,
            "server": server,
            "health_mock": health_mock,
            "center_mock": center_mock,
            "doctor_mock": doctor_mock,
            "convos_mock": convos_mock,
        }
    finally:
        server.shutdown()
        thread.join(timeout=3.0)
        server.server_close()
        dashboard._health_cache["t"] = 0.0
        dashboard._health_cache["data"] = None
        dashboard._center_cache["t"] = 0.0
        dashboard._center_cache["data"] = None
        db_key = str(tmp_path / "fleet.db")
        with router._STATE_LOCK:
            router._STORES.pop(db_key, None)


def _http_call(
    port: int,
    method: str,
    path: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp_headers, data
    finally:
        conn.close()


def _auth_headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    h = {
        "Content-Type": "application/json",
        "X-HarnessXGate-Token": TEST_TOKEN,
    }
    if extra:
        h.update(extra)
    return h


# ---------------------------------------------------------------------------
# Security: _post_guard_ok() — 100% direct branch coverage
# ---------------------------------------------------------------------------


def test_post_guard_rejects_non_loopback_host(dash_env: dict[str, Any]) -> None:
    status, _, body = _raw_http_request(
        dash_env["port"],
        "POST",
        "/api/events/clear",
        headers={
            "Host": "evil.com:7878",
            "X-HarnessXGate-Token": TEST_TOKEN,
            "Content-Length": "0",
        },
    )
    assert status == 403
    assert json.loads(body)["error"] == "Forbidden host"


def test_post_guard_rejects_mismatched_origin(dash_env: dict[str, Any]) -> None:
    port = dash_env["port"]
    status, _, body = _http_call(
        port,
        "POST",
        "/api/events/clear",
        headers={
            "Origin": "https://evil.example",
            "X-HarnessXGate-Token": TEST_TOKEN,
        },
    )
    assert status == 403
    assert json.loads(body)["error"] == "Forbidden origin"


def test_post_guard_accepts_valid_loopback_origin(dash_env: dict[str, Any]) -> None:
    port = dash_env["port"]
    status, _, body = _http_call(
        port,
        "POST",
        "/api/events/clear",
        headers={
            "Origin": f"http://127.0.0.1:{port}",
            "X-HarnessXGate-Token": TEST_TOKEN,
        },
    )
    assert status == 200
    assert json.loads(body) == {"ok": True}


def test_post_guard_accepts_localhost_and_ipv6_loopback_hosts(dash_env: dict[str, Any]) -> None:
    port = dash_env["port"]
    for host_hdr in (f"localhost:{port}", f"[::1]:{port}"):
        status, _, body = _raw_http_request(
            port,
            "POST",
            "/api/events/clear",
            headers={
                "Host": host_hdr,
                "Origin": f"http://localhost:{port}",
                "X-HarnessXGate-Token": TEST_TOKEN,
                "Content-Length": "0",
            },
        )
        assert status == 200, host_hdr
        assert json.loads(body) == {"ok": True}


def test_post_guard_rejects_missing_and_wrong_token(dash_env: dict[str, Any]) -> None:
    port = dash_env["port"]
    # Missing token
    status_missing, _, body_missing = _http_call(port, "POST", "/api/events/clear")
    assert status_missing == 403
    assert json.loads(body_missing)["error"] == "Bad or missing dashboard token"

    # Wrong token
    status_wrong, _, body_wrong = _http_call(
        port,
        "POST",
        "/api/events/clear",
        headers={"X-HarnessXGate-Token": "wrong-token"},
    )
    assert status_wrong == 403
    assert json.loads(body_wrong)["error"] == "Bad or missing dashboard token"


# ---------------------------------------------------------------------------
# Security: _read_json_body() validation guards
# ---------------------------------------------------------------------------


def test_read_json_body_rejects_wrong_content_type(dash_env: dict[str, Any]) -> None:
    status, _, body = _http_call(
        dash_env["port"],
        "POST",
        "/api/ask",
        body=b'{"prompt":"hi"}',
        headers={"Content-Type": "text/plain", "X-HarnessXGate-Token": TEST_TOKEN},
    )
    assert status == 415
    assert "application/json" in json.loads(body)["error"]


def test_read_json_body_rejects_invalid_and_extreme_content_lengths(dash_env: dict[str, Any]) -> None:
    port = dash_env["port"]
    # Non-integer Content-Length
    status_nan, _, body_nan = _raw_http_request(
        port,
        "POST",
        "/api/ask",
        headers={
            "Host": f"127.0.0.1:{port}",
            "Content-Type": "application/json",
            "X-HarnessXGate-Token": TEST_TOKEN,
            "Content-Length": "not-a-number",
        },
    )
    assert status_nan == 400
    assert json.loads(body_nan)["error"] == "Invalid Content-Length"

    # Zero Content-Length
    status_zero, _, body_zero = _raw_http_request(
        port,
        "POST",
        "/api/ask",
        headers={
            "Host": f"127.0.0.1:{port}",
            "Content-Type": "application/json",
            "X-HarnessXGate-Token": TEST_TOKEN,
            "Content-Length": "0",
        },
    )
    assert status_zero == 400
    assert json.loads(body_zero)["error"] == "Invalid payload size"

    # Oversized Content-Length (> 262144 bytes)
    status_big, _, body_big = _raw_http_request(
        port,
        "POST",
        "/api/ask",
        headers={
            "Host": f"127.0.0.1:{port}",
            "Content-Type": "application/json",
            "X-HarnessXGate-Token": TEST_TOKEN,
            "Content-Length": str(dashboard.MAX_POST_BYTES + 1),
        },
    )
    assert status_big == 400
    assert json.loads(body_big)["error"] == "Invalid payload size"


def test_read_json_body_rejects_malformed_json_and_non_object(dash_env: dict[str, Any]) -> None:
    port = dash_env["port"]
    status_bad, _, body_bad = _http_call(
        port,
        "POST",
        "/api/ask",
        body=b"{not-valid-json",
        headers=_auth_headers(),
    )
    assert status_bad == 400
    assert json.loads(body_bad)["error"] == "Invalid JSON"

    status_arr, _, body_arr = _http_call(
        port,
        "POST",
        "/api/ask",
        body=b'["not", "an", "object"]',
        headers=_auth_headers(),
    )
    assert status_arr == 400
    assert json.loads(body_arr)["error"] == "Expected JSON object"


# ---------------------------------------------------------------------------
# All GET routes & security headers
# ---------------------------------------------------------------------------


def _assert_security_headers(headers: dict[str, str]) -> None:
    assert headers.get("x-content-type-options") == "nosniff"
    assert headers.get("x-frame-options") == "DENY"
    csp = headers.get("content-security-policy", "")
    assert "default-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert headers.get("cache-control") == "no-store"


def test_get_root_and_manifest_with_security_headers(dash_env: dict[str, Any]) -> None:
    port = dash_env["port"]
    status, headers, body = _http_call(port, "GET", "/")
    assert status == 200
    _assert_security_headers(headers)
    html = body.decode("utf-8")
    assert "HarnessXGate" in html
    assert TEST_TOKEN in html

    status_m, headers_m, body_m = _http_call(port, "GET", "/manifest.json")
    assert status_m == 200
    _assert_security_headers(headers_m)
    assert headers_m["content-type"] == "application/manifest+json"
    assert json.loads(body_m)["short_name"] == "HarnessXGate"


def test_get_all_api_routes_and_404(dash_env: dict[str, Any]) -> None:
    port = dash_env["port"]

    for route in (
        "/api/status",
        "/api/state",
        "/api/events",
        "/api/health",
        "/api/health?force=1",
        "/api/telemetry",
        "/api/bridge/doctor",
        "/api/catalog",
        "/api/skills",
        "/api/center",
        "/api/center?force=1",
        "/api/conversations",
        "/api/conversations?agent=copilot&limit=bad",
        "/api/team/projects",
        "/api/team/missions",
        "/api/team/missions?project_id=p1",
        "/api/team/escalations",
    ):
        status, headers, body = _http_call(port, "GET", route)
        assert status == 200, f"{route} failed with {status}: {body!r}"
        _assert_security_headers(headers)
        json.loads(body)

    # Confirm cache behavior on second non-forced calls
    # First /api/health + /api/health?force=1 = 2 calls; a third non-forced hits cache
    assert dash_env["health_mock"].call_count == 2
    status_cached, _, _ = _http_call(port, "GET", "/api/health")
    assert status_cached == 200
    assert dash_env["health_mock"].call_count == 2

    # Second non-forced /api/center hits cached branch (overlays live SQLite team/catalog)
    before_center = dash_env["center_mock"].call_count
    status_c, _, body_c = _http_call(port, "GET", "/api/center")
    assert status_c == 200
    assert dash_env["center_mock"].call_count == before_center
    assert "brain_profiles" in json.loads(body_c)["catalog"]

    # Nonexistent API route -> 404
    status_404, headers_404, body_404 = _http_call(port, "GET", "/api/nonexistent")
    assert status_404 == 404
    _assert_security_headers(headers_404)
    assert json.loads(body_404)["error"] == "Not found"


def test_get_health_exception_returns_error_payload(dash_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(router, "check_all_health", mock.MagicMock(side_effect=RuntimeError("probe boom")))
    status, _, body = _http_call(dash_env["port"], "GET", "/api/health?force=1")
    assert status == 200
    assert json.loads(body) == {"error": "probe boom"}


# ---------------------------------------------------------------------------
# All POST routes
# ---------------------------------------------------------------------------


def test_post_engine_and_catalog_routes(dash_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    port = dash_env["port"]
    monkeypatch.setattr(router, "refresh_model_catalog", mock.MagicMock(return_value={"ok": True, "models": 7}))
    monkeypatch.setattr(router, "start_opencode_service", mock.MagicMock(return_value={"ok": True, "started": True}))
    monkeypatch.setattr(sandbox, "run_opencode_canary", mock.MagicMock(return_value={"ok": True, "qualified": True}))
    monkeypatch.setattr(router, "start_deepai_server", mock.MagicMock(return_value={"ok": True, "port": 63599}))

    for route, expected_key in (
        ("/api/catalog/refresh", "models"),
        ("/api/engines/opencode/start", "started"),
        ("/api/engines/opencode/qualify", "qualified"),
        ("/api/engines/deepai/start", "port"),
    ):
        status, _, body = _http_call(port, "POST", route, headers={"X-HarnessXGate-Token": TEST_TOKEN})
        assert status == 200, route
        data = json.loads(body)
        assert data["ok"] is True
        assert expected_key in data


def test_post_context_seed_validation_and_success(dash_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    port = dash_env["port"]
    seed_mock = mock.MagicMock(return_value={"ok": True, "brief": "# Distilled", "distiller": "extractive"})
    monkeypatch.setattr(context_seeder, "seed_project_context", seed_mock)

    # Missing sources -> 400
    s_bad, _, b_bad = _http_call(
        port,
        "POST",
        "/api/context/seed",
        body=json.dumps({"goal": "test"}).encode(),
        headers=_auth_headers(),
    )
    assert s_bad == 400
    assert "sources" in json.loads(b_bad)["error"]

    # Valid sources -> 200
    s_ok, _, b_ok = _http_call(
        port,
        "POST",
        "/api/context/seed",
        body=json.dumps({"sources": ["raw:hello"], "goal": "continue", "use_freellmapi": False}).encode(),
        headers=_auth_headers(),
    )
    assert s_ok == 200
    assert json.loads(b_ok)["brief"] == "# Distilled"
    seed_mock.assert_called_once_with(sources=["raw:hello"], goal="continue", project_id=None, use_freellmapi=False)


def test_post_team_project_lifecycle_routes(dash_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    port = dash_env["port"]
    repo_dir = dash_env["tmp_path"] / "repo"
    repo_dir.mkdir()

    # Create: missing name -> 400
    s_bad, _, _ = _http_call(
        port,
        "POST",
        "/api/team/projects/create",
        body=json.dumps({"name": "   "}).encode(),
        headers=_auth_headers(),
    )
    assert s_bad == 400

    # Create: valid -> 200
    s_create, _, b_create = _http_call(
        port,
        "POST",
        "/api/team/projects/create",
        body=json.dumps({"name": "Demo App", "repo_path": str(repo_dir), "context_brief": "brief"}).encode(),
        headers=_auth_headers(),
    )
    assert s_create == 200
    created = json.loads(b_create)
    assert created["ok"] is True
    pid = created["project"]["id"]

    # Plan: missing project_id -> 400
    s_plan_bad, _, _ = _http_call(
        port,
        "POST",
        "/api/team/projects/plan",
        body=json.dumps({"goal": "build"}).encode(),
        headers=_auth_headers(),
    )
    assert s_plan_bad == 400

    # Plan: valid -> 200
    plan_mock = mock.MagicMock(return_value={"ok": True, "project_id": pid, "missions": []})
    monkeypatch.setattr(team, "plan_project", plan_mock)
    s_plan, _, b_plan = _http_call(
        port,
        "POST",
        "/api/team/projects/plan",
        body=json.dumps({"project_id": pid, "goal": "ship it"}).encode(),
        headers=_auth_headers(),
    )
    assert s_plan == 200
    assert json.loads(b_plan)["ok"] is True
    plan_mock.assert_called_once()

    # Run: unknown project_id -> 404
    s_run_404, _, _ = _http_call(
        port,
        "POST",
        "/api/team/projects/run",
        body=json.dumps({"project_id": "nonexistent-id"}).encode(),
        headers=_auth_headers(),
    )
    assert s_run_404 == 404

    # Run: valid -> 200 and background thread calls team.run_project
    ran = threading.Event()

    def _fake_run(**kwargs: Any) -> dict[str, Any]:
        assert kwargs["project_id"] == pid
        assert kwargs["max_workers"] == 2
        ran.set()
        return {"ok": True}

    monkeypatch.setattr(team, "run_project", _fake_run)
    s_run, _, b_run = _http_call(
        port,
        "POST",
        "/api/team/projects/run",
        body=json.dumps({"project_id": pid, "max_workers": 2}).encode(),
        headers=_auth_headers(),
    )
    assert s_run == 200
    assert json.loads(b_run)["status"] == "started"
    assert ran.wait(timeout=3.0)


def test_post_escalations_and_mission_signoff_and_cancel(dash_env: dict[str, Any]) -> None:
    port = dash_env["port"]
    store = router.get_store()

    # Seed project, mission, and escalation in real isolated SQLite store
    proj = store.upsert_project({"id": "proj-1", "name": "P1", "repo_path": str(dash_env["tmp_path"]), "target_branch": "hxg/stage/p1"})
    mission = store.upsert_mission({"id": "m-1", "project_id": proj["id"], "title": "Task 1", "prompt": "Do X", "status": "review"})
    esc = store.create_escalation(
        escalation_id="esc-1",
        project_id=proj["id"],
        mission_id=mission["id"],
        category="brain_deadlock",
        summary="Need decision",
    )

    # Escalation resolve: missing id -> 400
    s_ebad, _, _ = _http_call(
        port,
        "POST",
        "/api/team/escalations/resolve",
        body=json.dumps({}).encode(),
        headers=_auth_headers(),
    )
    assert s_ebad == 400

    # Escalation resolve: valid -> 200
    s_eok, _, b_eok = _http_call(
        port,
        "POST",
        "/api/team/escalations/resolve",
        body=json.dumps({"escalation_id": esc["id"], "resolution": "approved"}).encode(),
        headers=_auth_headers(),
    )
    assert s_eok == 200
    assert json.loads(b_eok)["ok"] is True

    # Mission signoff: missing id -> 400, unknown id -> 404
    s_mbad, _, _ = _http_call(
        port,
        "POST",
        "/api/team/missions/signoff",
        body=json.dumps({"approved": True}).encode(),
        headers=_auth_headers(),
    )
    assert s_mbad == 400

    s_m404, _, _ = _http_call(
        port,
        "POST",
        "/api/team/missions/signoff",
        body=json.dumps({"mission_id": "missing-m", "approved": True}).encode(),
        headers=_auth_headers(),
    )
    assert s_m404 == 404

    # Signoff approve -> completed & persisted in SQLite signoff + result
    s_app, _, b_app = _http_call(
        port,
        "POST",
        "/api/team/missions/signoff",
        body=json.dumps({"mission_id": "m-1", "approved": True, "rationale": "LGTM"}).encode(),
        headers=_auth_headers(),
    )
    assert s_app == 200
    assert json.loads(b_app)["mission"]["status"] == "completed"
    persisted = router.get_store().get_mission("m-1")
    assert persisted is not None
    assert any(a["reviewer"] == "operator" for a in persisted["signoff"]["approvals"])
    assert persisted["result"]["operator_signoff"]["rationale"] == "LGTM"

    # GET rejects non-loopback Host (DNS-rebinding) and accepts portless IPv6 [::1]
    s_evil_get, _, _ = _raw_http_request(port, "GET", "/", {"Host": "evil.com:7878"})
    assert s_evil_get == 403
    s_v6_get, _, _ = _raw_http_request(port, "GET", "/api/status", {"Host": "[::1]"})
    assert s_v6_get == 200

    # Signoff reject -> rejected
    s_rej, _, b_rej = _http_call(
        port,
        "POST",
        "/api/team/missions/signoff",
        body=json.dumps({"mission_id": "m-1", "approved": False, "rationale": "Needs tests"}).encode(),
        headers=_auth_headers(),
    )
    assert s_rej == 200
    assert json.loads(b_rej)["mission"]["status"] == "rejected"

    # Mission cancel: missing id -> 400, unknown id -> 404, valid -> 200
    s_cbad, _, _ = _http_call(
        port,
        "POST",
        "/api/team/missions/cancel",
        body=json.dumps({}).encode(),
        headers=_auth_headers(),
    )
    assert s_cbad == 400

    s_c404, _, _ = _http_call(
        port,
        "POST",
        "/api/team/missions/cancel",
        body=json.dumps({"mission_id": "missing-m"}).encode(),
        headers=_auth_headers(),
    )
    assert s_c404 == 404

    s_cok, _, b_cok = _http_call(
        port,
        "POST",
        "/api/team/missions/cancel",
        body=json.dumps({"mission_id": "m-1", "reason": "operator_stop"}).encode(),
        headers=_auth_headers(),
    )
    assert s_cok == 200
    assert json.loads(b_cok)["ok"] is True


def test_post_ask_and_ask_stream(dash_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    port = dash_env["port"]

    # /api/ask empty prompt -> 400
    s_empty, _, _ = _http_call(
        port,
        "POST",
        "/api/ask",
        body=json.dumps({"prompt": "   "}).encode(),
        headers=_auth_headers(),
    )
    assert s_empty == 400

    # /api/ask valid + context_brief + unknown engine/task coerced to "auto"
    ask_mock = mock.MagicMock(return_value={"ok": True, "engine": "freellmapi", "model": "m1", "text": "answer"})
    monkeypatch.setattr(router, "dispatch_ask", ask_mock)
    s_ok, _, b_ok = _http_call(
        port,
        "POST",
        "/api/ask",
        body=json.dumps(
            {
                "prompt": "Fix bug",
                "context_brief": "Prior context here",
                "engine": "invalid_engine",
                "task": "invalid_task",
            }
        ).encode(),
        headers=_auth_headers(),
    )
    assert s_ok == 200
    assert json.loads(b_ok)["text"] == "answer"
    call_kw = ask_mock.call_args.kwargs
    assert call_kw["engine"] == "auto"
    assert call_kw["task"] == "auto"
    assert "## Seeded Prior Context" in call_kw["prompt"]
    assert "Fix bug" in call_kw["prompt"]

    # /api/ask/stream empty prompt -> 400
    s_se, _, _ = _http_call(
        port,
        "POST",
        "/api/ask/stream",
        body=json.dumps({"prompt": ""}).encode(),
        headers=_auth_headers(),
    )
    assert s_se == 400

    # /api/ask/stream valid SSE delta + done frames
    def _fake_stream(**kwargs: Any) -> Iterator[dict[str, Any]]:
        assert kwargs["engine"] == "auto"
        assert kwargs["task"] == "auto"
        assert "## Seeded Prior Context" in kwargs["prompt"]
        yield {"type": "delta", "delta": "Hello ", "engine": "freellmapi", "model": "m1"}
        yield {"type": "done", "ok": True, "engine": "freellmapi", "model": "m1", "elapsed_s": 0.1}

    monkeypatch.setattr(router, "stream_ask", _fake_stream)
    s_str, h_str, b_str = _http_call(
        port,
        "POST",
        "/api/ask/stream",
        body=json.dumps(
            {"prompt": "Stream it", "context_brief": "Brief", "engine": "nope", "task": "nope"}
        ).encode(),
        headers=_auth_headers(),
    )
    assert s_str == 200
    assert h_str["content-type"] == "text/event-stream; charset=utf-8"
    frames = [json.loads(line[5:].strip()) for line in b_str.decode("utf-8").splitlines() if line.startswith("data:")]
    assert len(frames) == 2
    assert frames[0]["type"] == "delta" and frames[0]["delta"] == "Hello "
    assert frames[1]["type"] == "done" and frames[1]["ok"] is True

    # /api/ask/stream exception -> error done frame
    def _boom_stream(**_kwargs: Any) -> Iterator[dict[str, Any]]:
        raise RuntimeError("stream exploded")
        yield {}  # pragma: no cover

    monkeypatch.setattr(router, "stream_ask", _boom_stream)
    s_err, _, b_err = _http_call(
        port,
        "POST",
        "/api/ask/stream",
        body=json.dumps({"prompt": "Crash stream"}).encode(),
        headers=_auth_headers(),
    )
    assert s_err == 200
    err_frames = [
        json.loads(line[5:].strip()) for line in b_err.decode("utf-8").splitlines() if line.startswith("data:")
    ]
    assert err_frames == [{"type": "done", "ok": False, "error": "stream exploded"}]


def test_post_unknown_and_shutdown_and_workdir_override(
    dash_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    port = dash_env["port"]

    # Unknown POST route -> 404
    s_404, _, b_404 = _http_call(port, "POST", "/api/unknown", headers={"X-HarnessXGate-Token": TEST_TOKEN})
    assert s_404 == 404
    assert json.loads(b_404)["error"] == "Not found"

    # /api/shutdown invokes _ACTIVE_SERVER.shutdown()
    shutdown_called = threading.Event()
    fake_server = mock.MagicMock()
    fake_server.shutdown.side_effect = shutdown_called.set
    monkeypatch.setattr(dashboard, "_ACTIVE_SERVER", fake_server)
    s_sd, _, b_sd = _http_call(port, "POST", "/api/shutdown", headers={"X-HarnessXGate-Token": TEST_TOKEN})
    assert s_sd == 200
    assert json.loads(b_sd)["ok"] is True
    assert shutdown_called.wait(timeout=3.0)

    # _dashboard_workdir override
    monkeypatch.setenv("HARNESSXGATE_DASHBOARD_WORKDIR", str(dash_env["tmp_path"]))
    assert dashboard._dashboard_workdir() == str(dash_env["tmp_path"])


def test_run_server_on_ready_and_clean_shutdown(monkeypatch: pytest.MonkeyPatch) -> None:
    ready_port: list[int] = []

    def _on_ready(port: int) -> None:
        ready_port.append(port)
        # Wait briefly until serve_forever is entered, then request shutdown via HTTP
        time.sleep(0.05)
        token = dashboard._RUN_TOKEN or ""
        _http_call(port, "POST", "/api/shutdown", headers={"X-HarnessXGate-Token": token})

    monkeypatch.setattr(dashboard, "_RUN_TOKEN", None)
    monkeypatch.setenv("HARNESSXGATE_DASHBOARD_TOKEN", "ephemeral-run-token")
    rc = dashboard.run_server(host="127.0.0.1", port=0, on_ready=_on_ready)
    assert rc == 0
    assert len(ready_port) == 1 and ready_port[0] > 0
    assert dashboard._ACTIVE_SERVER is None
