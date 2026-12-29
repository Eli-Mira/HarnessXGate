"""Comprehensive unit & stdio protocol tests for harnessxgate.mcp_server."""

from __future__ import annotations

import io
import json
import pathlib
from collections.abc import Iterator
from typing import Any
from unittest import mock

import pytest

from harnessxgate import (
    __version__,
    command_center,
    context_seeder,
    mcp_server,
    router,
    sandbox,
    skills,
    team,
)


@pytest.fixture
def isolated_store(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[pathlib.Path]:
    monkeypatch.setattr(router, "HOME_DIR", tmp_path)
    monkeypatch.setattr(router, "STATE_PATH", tmp_path / "fleet_state.json")
    monkeypatch.setattr(router, "EVENTS_LOG_PATH", tmp_path / "fleet_events.log")
    monkeypatch.setattr(router, "CONFIG_PATH", tmp_path / "config.json")
    yield tmp_path
    db_key = str(tmp_path / "fleet.db")
    with router._STATE_LOCK:
        router._STORES.pop(db_key, None)


def _run_stdio(lines: list[str]) -> list[dict[str, Any]]:
    in_buf = io.StringIO("\n".join(lines) + "\n")
    out_buf = io.StringIO()
    with mock.patch("sys.stdin", in_buf), mock.patch("sys.stdout", out_buf):
        rc = mcp_server.serve_stdio()
    assert rc == 0
    return [json.loads(line) for line in out_buf.getvalue().splitlines() if line.strip()]


# ---------------------------------------------------------------------------
# JSON-RPC lifecycle & error handling via serve_stdio()
# ---------------------------------------------------------------------------


def test_stdio_lifecycle_initialize_ping_list_and_notifications() -> None:
    responses = _run_stdio(
        [
            "",
            "\ufeff" + json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-01-01"}}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": []}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "method": "ping", "params": {}}),  # id is None -> ignored
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "ping", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "id": 4, "method": "tools/list", "params": {}}),
        ]
    )
    assert len(responses) == 4
    assert responses[0]["id"] == 1
    assert responses[0]["result"]["protocolVersion"] == "2025-01-01"
    assert responses[0]["result"]["serverInfo"] == {"name": "harnessxgate", "version": __version__}

    assert responses[1]["id"] == 2
    assert responses[1]["result"]["protocolVersion"] == mcp_server.PROTOCOL_VERSION

    assert responses[2] == {"jsonrpc": "2.0", "id": 3, "result": {}}

    tool_names = [t["name"] for t in responses[3]["result"]["tools"]]
    assert tool_names == [t["name"] for t in mcp_server.TOOLS]
    assert len(tool_names) == 10


def test_stdio_errors_parse_invalid_unknown_method_and_tool_exception() -> None:
    responses = _run_stdio(
        [
            "{not-json",
            json.dumps([1, 2, 3]),
            json.dumps({"jsonrpc": "2.0", "id": 10, "method": "no/such/method", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"name": "does_not_exist", "arguments": {}}}),
        ]
    )
    assert len(responses) == 4
    assert responses[0]["error"]["code"] == -32700
    assert responses[1]["error"]["code"] == -32600
    assert responses[2]["id"] == 10 and responses[2]["error"]["code"] == -32601
    assert responses[3]["id"] == 11 and responses[3]["error"]["code"] == -32000
    assert "Unknown tool" in responses[3]["error"]["message"]


def test_stdio_tool_call_sets_is_error_when_ok_false(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(router, "dispatch_ask", mock.MagicMock(return_value={"ok": False, "error": "all down"}))
    responses = _run_stdio(
        [
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 20,
                    "method": "tools/call",
                    "params": {"name": "fleet_ask", "arguments": {"prompt": "hi"}},
                }
            )
        ]
    )
    assert len(responses) == 1
    result = responses[0]["result"]
    assert result["isError"] is True
    assert json.loads(result["content"][0]["text"]) == {"ok": False, "error": "all down"}


def test_write_utf8_and_cp1252_unicode_encode_error_fallback() -> None:
    class _Cp1252Stream:
        def __init__(self) -> None:
            self.chunks: list[str] = []
            self.flushed = False

        def write(self, text: str) -> int:
            # Simulate a Windows cp1252 console that rejects the Unicode arrow '→'
            text.encode("cp1252")
            self.chunks.append(text)
            return len(text)

        def flush(self) -> None:
            self.flushed = True

    # Normal UTF-8 stream preserves arrow verbatim
    utf8_buf = io.StringIO()
    with mock.patch("sys.stdout", utf8_buf):
        mcp_server._write({"msg": "a → b"})
    assert "a → b" in utf8_buf.getvalue()

    # Simulated cp1252 stream triggers UnicodeEncodeError fallback to ensure_ascii=True
    cp_stream = _Cp1252Stream()
    with mock.patch("sys.stdout", cp_stream):
        mcp_server._write({"msg": "a → b"})
    assert cp_stream.flushed is True
    raw_out = "".join(cp_stream.chunks)
    assert "\\u2192" in raw_out
    assert json.loads(raw_out) == {"msg": "a → b"}


def test_serve_stdio_ignores_stdout_reconfigure_oserror() -> None:
    class _ReconfigStream(io.StringIO):
        def reconfigure(self, **_kwargs: Any) -> None:
            raise OSError("not reconfigurable")

    out_buf = _ReconfigStream()
    in_buf = io.StringIO(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}) + "\n")
    with mock.patch("sys.stdin", in_buf), mock.patch("sys.stdout", out_buf):
        assert mcp_server.serve_stdio() == 0
    assert json.loads(out_buf.getvalue().strip()) == {"jsonrpc": "2.0", "id": 1, "result": {}}


# ---------------------------------------------------------------------------
# Exhaustive tests for all 10 tools in mcp_server.TOOLS
# ---------------------------------------------------------------------------


def test_tool_fleet_health_status_sessions_and_catalog(
    isolated_store: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(router, "check_all_health", mock.MagicMock(return_value={"opencode": {"status": "healthy"}}))
    assert mcp_server.handle_tool_call("fleet_health", {}) == {"opencode": {"status": "healthy"}}

    status_mock = mock.MagicMock(return_value={"ok": True, "active_count": 0})
    monkeypatch.setattr(router, "get_fleet_status", status_mock)
    assert mcp_server.handle_tool_call("fleet_status", {"events_limit": 7})["active_count"] == 0
    status_mock.assert_called_once_with(events_limit=7)

    sess_mock = mock.MagicMock(return_value={"ok": True, "sessions": []})
    monkeypatch.setattr(router, "list_sessions", sess_mock)
    assert mcp_server.handle_tool_call("fleet_sessions", {"engine": "copilot", "limit": 5, "session_id": "s1"})["ok"] is True
    sess_mock.assert_called_once_with(engine="copilot", limit=5, session_id="s1")

    # fleet_catalog: read mode & refresh mode
    cat = mcp_server.handle_tool_call("fleet_catalog", {"engine": "opencode"})
    assert cat["ok"] is True
    assert "brain_profiles" in cat and "task_profiles" in cat

    refresh_mock = mock.MagicMock(return_value={"ok": True, "refreshed": 4})
    monkeypatch.setattr(router, "refresh_model_catalog", refresh_mock)
    assert mcp_server.handle_tool_call("fleet_catalog", {"refresh": True}) == {"ok": True, "refreshed": 4}


def test_tool_fleet_ask_clamps_timeout_and_validates_args(monkeypatch: pytest.MonkeyPatch) -> None:
    ask_mock = mock.MagicMock(return_value={"ok": True, "text": "done"})
    monkeypatch.setattr(router, "dispatch_ask", ask_mock)

    res = mcp_server.handle_tool_call(
        "fleet_ask",
        {"prompt": "hi", "engine": "auto", "timeout": 9999, "task": "quick"},
    )
    assert res == {"ok": True, "text": "done"}
    assert ask_mock.call_args.kwargs["timeout"] == 600.0
    assert ask_mock.call_args.kwargs["allow_cross_engine_failover"] is True

    mcp_server.handle_tool_call(
        "fleet_ask",
        {"prompt": "hi", "engine": "opencode", "timeout": 0.1, "agentic": True, "no_freellmapi": True},
    )
    assert ask_mock.call_args.kwargs["timeout"] == 1.0
    assert ask_mock.call_args.kwargs["allow_cross_engine_failover"] is False
    assert ask_mock.call_args.kwargs["agentic"] is True
    assert ask_mock.call_args.kwargs["no_freellmapi"] is True

    with pytest.raises(ValueError, match="timeout must be a number"):
        mcp_server.handle_tool_call("fleet_ask", {"prompt": "hi", "timeout": "not-a-number"})


def test_tool_fleet_context_seed_and_skills(monkeypatch: pytest.MonkeyPatch) -> None:
    list_mock = mock.MagicMock(return_value={"ok": True, "conversations": []})
    seed_mock = mock.MagicMock(return_value={"ok": True, "brief": "distilled"})
    monkeypatch.setattr(context_seeder, "list_all_conversations", list_mock)
    monkeypatch.setattr(context_seeder, "seed_project_context", seed_mock)

    assert mcp_server.handle_tool_call("fleet_context_seed", {"action": "list", "agent": "copilot", "limit": 5})["ok"] is True
    list_mock.assert_called_once_with(agent="copilot", limit=5)

    assert mcp_server.handle_tool_call(
        "fleet_context_seed",
        {"action": "seed", "sources": ["raw:notes"], "goal": "resume", "project_id": "p1", "use_freellmapi": False},
    )["brief"] == "distilled"
    seed_mock.assert_called_once_with(sources=["raw:notes"], goal="resume", project_id="p1", use_freellmapi=False)

    # fleet_skills: summary, select, sync
    monkeypatch.setattr(skills.SkillPackRegistry, "summary", lambda self: {"ok": True, "skill_count": 3})
    select_mock = mock.MagicMock(return_value={"ok": True, "skills": ["python-testing"]})
    monkeypatch.setattr(skills.SkillPackRegistry, "select_bundle_for_mission", lambda self, **kw: select_mock(**kw))
    sync_mock = mock.MagicMock(return_value={"ok": True, "synced": True})
    monkeypatch.setattr(skills, "sync_ecc_pack", sync_mock)

    assert mcp_server.handle_tool_call("fleet_skills", {"action": "summary"}) == {"ok": True, "skill_count": 3}
    assert mcp_server.handle_tool_call(
        "fleet_skills",
        {"action": "select", "title": "Write tests", "prompt": "Add pytest", "role": "tester", "explicit_skills": ["python-testing"]},
    )["skills"] == ["python-testing"]
    assert mcp_server.handle_tool_call("fleet_skills", {"action": "sync"}) == {"ok": True, "synced": True}


def test_tool_team_project_and_team_mission_and_center_snapshot(
    isolated_store: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = isolated_store / "repo"
    repo.mkdir()

    # team_project: create, list, get (found & missing), plan, run
    created = mcp_server.handle_tool_call(
        "team_project",
        {"action": "create", "name": "OrderSvc", "repo_path": str(repo), "context_brief": "brief"},
    )
    assert created["ok"] is True
    pid = created["project"]["id"]

    listed = mcp_server.handle_tool_call("team_project", {"action": "list"})
    assert any(p["id"] == pid for p in listed["projects"])

    got = mcp_server.handle_tool_call("team_project", {"action": "get", "project_id": pid})
    assert got["ok"] is True and got["project"]["id"] == pid

    missing_proj = mcp_server.handle_tool_call("team_project", {"action": "get", "project_id": "nope"})
    assert missing_proj["ok"] is False

    plan_mock = mock.MagicMock(return_value={"ok": True, "missions": []})
    run_mock = mock.MagicMock(return_value={"ok": True, "completed": 1})
    monkeypatch.setattr(team, "plan_project", plan_mock)
    monkeypatch.setattr(team, "run_project", run_mock)

    assert mcp_server.handle_tool_call("team_project", {"action": "plan", "project_id": pid, "goal": "ship"})["ok"] is True
    assert plan_mock.call_args.kwargs["use_brain"] is True

    assert mcp_server.handle_tool_call(
        "team_project",
        {"action": "run", "project_id": pid, "max_workers": 2, "headless_review": False},
    )["ok"] is True
    run_mock.assert_called_once()

    # team_mission: create, list, get (found & missing), signoff, escalations, resolve_escalation
    monkeypatch.setattr(
        skills.SkillPackRegistry,
        "select_bundle_for_mission",
        lambda self, **_kw: {"skills": [], "agent": "coder", "budget_chars": 0},
    )
    m_res = mcp_server.handle_tool_call(
        "team_mission",
        {"action": "create", "project_id": pid, "title": "Add auth", "prompt": "Implement token guard"},
    )
    assert m_res["ok"] is True
    mid = m_res["mission"]["id"]

    m_list = mcp_server.handle_tool_call("team_mission", {"action": "list", "project_id": pid})
    assert any(m["id"] == mid for m in m_list["missions"])

    m_get = mcp_server.handle_tool_call("team_mission", {"action": "get", "mission_id": mid})
    assert m_get["ok"] is True and m_get["mission"]["id"] == mid

    m_missing = mcp_server.handle_tool_call("team_mission", {"action": "get", "mission_id": "missing-id"})
    assert m_missing == {"ok": False, "error": "mission not found"}

    signoff_mock = mock.MagicMock(return_value={"ok": True, "approved": True})
    monkeypatch.setattr(team, "record_signoff", signoff_mock)
    assert mcp_server.handle_tool_call(
        "team_mission",
        {"action": "signoff", "mission_id": mid, "reviewer": "neon", "family": "gemini", "approved": True, "notes": "clean"},
    )["ok"] is True
    signoff_mock.assert_called_once()

    esc = router.get_store().create_escalation(
        escalation_id="esc-mcp-1",
        project_id=pid,
        mission_id=mid,
        category="brain_deadlock",
        summary="Check",
    )
    escs = mcp_server.handle_tool_call("team_mission", {"action": "escalations"})
    assert any(e["id"] == esc["id"] for e in escs["escalations"])

    resolved = mcp_server.handle_tool_call(
        "team_mission",
        {"action": "resolve_escalation", "escalation_id": esc["id"], "resolution": "done"},
    )
    assert resolved["ok"] is True

    # center_snapshot: normal + qualify_opencode
    snap_mock = mock.MagicMock(return_value={"ok": True, "boards": {"readonly_verified": True}})
    canary_mock = mock.MagicMock(return_value={"ok": True, "qualified": True})
    monkeypatch.setattr(command_center, "get_command_center_snapshot", snap_mock)
    monkeypatch.setattr(sandbox, "run_opencode_canary", canary_mock)

    assert mcp_server.handle_tool_call("center_snapshot", {"include_health": True})["ok"] is True
    snap_mock.assert_called_once_with(registry_path=None, check_readonly=True, include_health=True)
    assert mcp_server.handle_tool_call("center_snapshot", {"qualify_opencode": True}) == {"ok": True, "qualified": True}
    canary_mock.assert_called_once()
