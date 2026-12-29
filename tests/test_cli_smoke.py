"""In-process CLI smoke & branch coverage tests for harnessxgate.cli."""

from __future__ import annotations

import builtins
import getpass
import json
import pathlib
import shutil
import subprocess
import threading
import webbrowser
from collections.abc import Iterator
from unittest import mock

import pytest

from harnessxgate import (
    cli,
    command_center,
    context_seeder,
    dashboard,
    mcp_server,
    router,
    sandbox,
    skills,
    team,
    watch,
    wsl_bridge,
)


@pytest.fixture(autouse=True)
def isolated_cli_env(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[pathlib.Path]:
    monkeypatch.setattr(router, "HOME_DIR", tmp_path)
    monkeypatch.setattr(router, "STATE_PATH", tmp_path / "fleet_state.json")
    monkeypatch.setattr(router, "EVENTS_LOG_PATH", tmp_path / "fleet_events.log")
    monkeypatch.setattr(router, "CONFIG_PATH", tmp_path / "config.json")
    yield tmp_path
    db_key = str(tmp_path / "fleet.db")
    with router._STATE_LOCK:
        router._STORES.pop(db_key, None)


# ---------------------------------------------------------------------------
# Helpers: _positive_float, _open_standalone_app_window, _router_binary_pick, _bridge_ports
# ---------------------------------------------------------------------------


def test_positive_float_and_standalone_app_window_fallback(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert cli._positive_float("2.5") == 2.5
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["watch", "--once", "--interval", "0"])
    assert exc_info.value.code == 2

    # When a browser binary exists, Popen is used
    fake_exe = tmp_path / "msedge.exe"
    fake_exe.write_text("", encoding="utf-8")
    monkeypatch.setattr(shutil, "which", lambda name: str(fake_exe) if name == "msedge" else None)
    popen_mock = mock.MagicMock()
    monkeypatch.setattr(subprocess, "Popen", popen_mock)
    cli._open_standalone_app_window("http://127.0.0.1:7878")
    popen_mock.assert_called_once()

    # When Popen fails and no browser is found, fallback to webbrowser.open
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    monkeypatch.setattr(pathlib.Path, "exists", lambda _self: False)
    wb_mock = mock.MagicMock()
    monkeypatch.setattr(webbrowser, "open", wb_mock)
    cli._open_standalone_app_window("http://127.0.0.1:7878")
    wb_mock.assert_called_once_with("http://127.0.0.1:7878")


def test_router_binary_pick_and_bridge_ports(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(router, "_resolve_opencode_runtime", lambda: {"mode": "native", "bin": "/usr/bin/opencode"})
    assert cli._router_binary_pick("opencode") == "native: /usr/bin/opencode"

    monkeypatch.setattr(shutil, "which", lambda n: "/usr/bin/python" if n == "python" else None)
    assert cli._router_binary_pick("python") == "native: /usr/bin/python"
    assert cli._router_binary_pick("missing_bin") == "native: not found"

    monkeypatch.setattr(router, "_resolve_opencode_runtime", mock.MagicMock(side_effect=RuntimeError("boom")))
    assert cli._router_binary_pick("opencode") == "error: boom"

    ports = cli._bridge_ports()
    labels = [label for label, _, _ in ports]
    assert "dashboard" in labels and "freellmapi" in labels

    parsed = cli._parse_ports(["svc=127.0.0.1:9000", "127.0.0.1:8000"])
    assert parsed == [("svc", "127.0.0.1", 9000), ("127.0.0.1", "127.0.0.1", 8000)]
    with pytest.raises(wsl_bridge.BridgeError):
        cli._parse_ports(["invalid-port-spec"])


# ---------------------------------------------------------------------------
# Core subcommands: ui, app, health, status, catalog, ask, watch, sessions
# ---------------------------------------------------------------------------


def test_cli_ui_app_and_mcp(monkeypatch: pytest.MonkeyPatch) -> None:
    run_srv = mock.MagicMock(return_value=0)
    timer_cls = mock.MagicMock()
    monkeypatch.setattr(dashboard, "run_server", run_srv)
    monkeypatch.setattr(threading, "Timer", timer_cls)

    assert cli.main(["ui", "--port", "7890", "--no-browser"]) == 0
    run_srv.assert_called_with(port=7890)
    timer_cls.assert_not_called()

    assert cli.main([]) == 0
    assert timer_cls.call_count == 1
    timer_cls.return_value.start.assert_called_once()

    assert cli.main(["app", "--port", "7891"]) == 0
    run_srv.assert_called_with(port=7891)
    assert timer_cls.call_count == 2

    serve_mock = mock.MagicMock(return_value=0)
    monkeypatch.setattr(mcp_server, "serve_stdio", serve_mock)
    assert cli.main(["mcp"]) == 0
    serve_mock.assert_called_once()


def test_cli_health_status_catalog_and_sessions(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(router, "check_all_health", lambda: {"opencode": {"status": "healthy"}})
    assert cli.main(["health"]) == 0
    assert json.loads(capsys.readouterr().out)["opencode"]["status"] == "healthy"

    monkeypatch.setattr(router, "check_all_health", lambda: {"opencode": {"status": "offline"}})
    assert cli.main(["health"]) == 1
    capsys.readouterr()

    monkeypatch.setattr(router, "get_fleet_status", lambda events_limit=20: {"ok": True, "active_count": 0, "limit": events_limit})
    assert cli.main(["status", "--limit", "5"]) == 0
    assert json.loads(capsys.readouterr().out)["limit"] == 5

    assert cli.main(["catalog"]) == 0
    cat = json.loads(capsys.readouterr().out)
    assert cat["ok"] is True and "brain_profiles" in cat

    monkeypatch.setattr(router, "refresh_model_catalog", lambda: {"ok": True, "refreshed": True})
    assert cli.main(["catalog", "--refresh"]) == 0
    assert json.loads(capsys.readouterr().out)["refreshed"] is True

    monkeypatch.setattr(router, "list_sessions", lambda **_kw: {"ok": True, "sessions": []})
    assert cli.main(["sessions", "--engine", "copilot", "--limit", "3"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_cli_ask_text_json_and_error(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        router,
        "dispatch_ask",
        lambda **_kw: {"ok": True, "engine": "freellmapi", "model": "m1", "elapsed_s": 0.2, "text": "hello back"},
    )
    assert cli.main(["ask", "say", "hi"]) == 0
    captured = capsys.readouterr()
    assert "hello back" in captured.out
    assert "freellmapi" in captured.err

    assert cli.main(["ask", "say", "hi", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["text"] == "hello back"

    monkeypatch.setattr(router, "dispatch_ask", lambda **_kw: {"ok": False, "error": "failed"})
    assert cli.main(["ask", "say", "hi"]) == 1
    assert json.loads(capsys.readouterr().err)["ok"] is False


def test_cli_watch_context_skills_team_center_qualify(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # watch --once & KeyboardInterrupt
    monkeypatch.setattr(watch, "render_watch", mock.MagicMock(return_value=0))
    assert cli.main(["watch", "--once"]) == 0
    monkeypatch.setattr(watch, "render_watch", mock.MagicMock(side_effect=KeyboardInterrupt))
    assert cli.main(["watch", "--once"]) == 0

    # context
    monkeypatch.setattr(context_seeder, "seed_project_context", lambda **_kw: {"ok": True, "brief": "ok"})
    assert cli.main(["context", "--from", "raw:hello", "--offline"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    monkeypatch.setattr(context_seeder, "seed_project_context", lambda **_kw: {"ok": False})
    assert cli.main(["context", "--from", "raw:hello"]) == 1
    capsys.readouterr()

    # skills: summary, select, sync
    monkeypatch.setattr(skills.SkillPackRegistry, "summary", lambda self: {"ok": True, "skill_count": 2})
    monkeypatch.setattr(skills.SkillPackRegistry, "select_bundle_for_mission", lambda self, **_kw: {"ok": True, "skills": ["a"]})
    monkeypatch.setattr(skills, "sync_ecc_pack", lambda: {"ok": True})
    assert cli.main(["skills"]) == 0
    assert json.loads(capsys.readouterr().out)["skill_count"] == 2
    assert cli.main(["skills", "--select", "write tests"]) == 0
    assert json.loads(capsys.readouterr().out)["skills"] == ["a"]
    assert cli.main(["skills", "--sync"]) == 0
    capsys.readouterr()

    # team: create, list, escalations, run (missing id & valid)
    repo = tmp_path / "repo"
    repo.mkdir()
    assert cli.main(["team", "create", "--name", "ProjA", "--repo", str(repo)]) == 0
    pid = json.loads(capsys.readouterr().out)["project"]["id"]
    assert cli.main(["team", "list"]) == 0
    assert any(p["id"] == pid for p in json.loads(capsys.readouterr().out)["projects"])
    assert cli.main(["team", "escalations"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert cli.main(["team", "run"]) == 2
    capsys.readouterr()
    monkeypatch.setattr(team, "run_project", lambda _pid, max_workers=3: {"ok": True, "workers": max_workers})
    assert cli.main(["team", "run", "--project-id", pid, "--workers", "2"]) == 0
    assert json.loads(capsys.readouterr().out)["workers"] == 2

    # center: JSON & markdown
    monkeypatch.setattr(command_center, "get_command_center_snapshot", lambda **_kw: {"ok": True, "boards": {}})
    monkeypatch.setattr(command_center, "render_markdown_snapshot", lambda _snap: "# Command Center")
    assert cli.main(["center"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert cli.main(["center", "--markdown"]) == 0
    assert "# Command Center" in capsys.readouterr().out

    # qualify: check & --run
    monkeypatch.setattr(sandbox, "check_opencode_qualification", lambda: {"qualified": False})
    assert cli.main(["qualify"]) == 1
    capsys.readouterr()
    monkeypatch.setattr(sandbox, "run_opencode_canary", lambda: {"qualified": True})
    assert cli.main(["qualify", "--run"]) == 0
    assert json.loads(capsys.readouterr().out)["qualified"] is True


# ---------------------------------------------------------------------------
# Subcommands: setup & bridge (path, exec, doctor)
# ---------------------------------------------------------------------------


def test_cli_setup_success_and_eof(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    answers = iter(["http://127.0.0.1:31415", "http://127.0.0.1:11434", "", ""])
    monkeypatch.setattr(builtins, "input", lambda _prompt="": next(answers))
    monkeypatch.setattr(getpass, "getpass", lambda _prompt="": "sk-test-token")
    monkeypatch.setattr(skills, "resolve_ecc_dir", lambda: None)
    monkeypatch.setattr(router, "check_all_health", lambda: {"freellmapi": {"status": "healthy", "model_count": 3}})

    assert cli.main(["setup"]) == 0
    out = capsys.readouterr().out
    assert "Saved config to" in out
    cfg = router.load_user_config()
    assert cfg["freellmapi_api_key"] == "sk-test-token"

    # EOFError returns 130
    monkeypatch.setattr(builtins, "input", mock.MagicMock(side_effect=EOFError))
    assert cli.main(["setup"]) == 130
    assert "Setup cancelled" in capsys.readouterr().err


def test_cli_bridge_path_exec_and_doctor(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Missing bridge sub-action -> 2
    assert cli.main(["bridge"]) == 2
    capsys.readouterr()

    # bridge path
    assert cli.main(["bridge", "path", r"C:\Projects\App", "--to", "linux"]) == 0
    assert capsys.readouterr().out.strip() == "/mnt/c/Projects/App"

    # bridge path error -> 2
    assert cli.main(["bridge", "path", ""]) == 2
    capsys.readouterr()

    # bridge exec missing command -> 2
    assert cli.main(["bridge", "exec", "--side", "linux"]) == 2
    capsys.readouterr()

    # bridge exec success, timeout (124), and OSError (127)
    fake_env = wsl_bridge.BridgeEnv(is_windows=True, in_wsl=False, distro="Ubuntu", system="Windows")
    monkeypatch.setattr(wsl_bridge, "detect_env", lambda: fake_env)
    monkeypatch.setattr(
        wsl_bridge,
        "run_exec_plan",
        lambda _plan, timeout=None: subprocess.CompletedProcess(["echo"], 0),
    )
    assert cli.main(["bridge", "exec", "--side", "linux", "--", "echo", "hello"]) == 0
    capsys.readouterr()

    monkeypatch.setattr(
        wsl_bridge,
        "run_exec_plan",
        mock.MagicMock(side_effect=subprocess.TimeoutExpired(["echo"], 1.0)),
    )
    assert cli.main(["bridge", "exec", "--side", "linux", "--timeout", "1", "--", "echo", "hi"]) == 124
    capsys.readouterr()

    monkeypatch.setattr(wsl_bridge, "run_exec_plan", mock.MagicMock(side_effect=OSError("missing bin")))
    assert cli.main(["bridge", "exec", "--side", "linux", "--", "echo", "hi"]) == 127
    capsys.readouterr()

    # bridge doctor: json, table, and invalid --cmd shlex
    sample_row = wsl_bridge.DoctorRow("interop", wsl_bridge.PASS, "ready")
    monkeypatch.setattr(wsl_bridge, "probe_homes", lambda _env, distro=None: ("/home/dev", r"C:\Users\dev"))
    monkeypatch.setattr(wsl_bridge, "live_probes", lambda _env, distro=None, router_pick=None: object())
    monkeypatch.setattr(wsl_bridge, "run_doctor", lambda *_a, **_kw: [sample_row])
    monkeypatch.setattr(wsl_bridge, "render_doctor_table", lambda _rows: "interop | ok | ready")
    monkeypatch.setattr(wsl_bridge, "doctor_exit_code", lambda _rows: 0)

    assert cli.main(["bridge", "doctor", "--json", "--port", "app=127.0.0.1:7878", "--cmd", "echo ok"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 1 and rows[0]["detail"] == "ready"

    assert cli.main(["bridge", "doctor"]) == 0
    assert "interop | ok | ready" in capsys.readouterr().out

    assert cli.main(["bridge", "doctor", "--cmd", "'unclosed"]) == 2
    capsys.readouterr()
