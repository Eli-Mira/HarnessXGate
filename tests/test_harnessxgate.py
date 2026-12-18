"""Stdlib test suite for HarnessXGate (router failover, MCP JSON-RPC, dashboard HTTP, privacy hygiene)."""

from __future__ import annotations

import io
import json
import pathlib
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

from harnessxgate import dashboard, mcp_server, router

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


class TestHarnessXGate(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        tmp_path = pathlib.Path(self._tmp.name)
        self._orig_home = router.HOME_DIR
        self._orig_state = router.STATE_PATH
        self._orig_events = router.EVENTS_LOG_PATH
        self._orig_config = router.CONFIG_PATH
        router.HOME_DIR = tmp_path
        router.STATE_PATH = tmp_path / "fleet_state.json"
        router.EVENTS_LOG_PATH = tmp_path / "fleet_events.log"
        router.CONFIG_PATH = tmp_path / "config.json"

    def tearDown(self) -> None:
        router.HOME_DIR = self._orig_home
        router.STATE_PATH = self._orig_state
        router.EVENTS_LOG_PATH = self._orig_events
        router.CONFIG_PATH = self._orig_config
        self._tmp.cleanup()

    def test_auto_failover_switches_engines_and_updates_state(self) -> None:
        with (
            mock.patch.object(router, "ask_opencode", side_effect=RuntimeError("opencode CLI not found")),
            mock.patch.object(router, "ask_copilot", side_effect=RuntimeError("copilot CLI not found")),
            mock.patch.object(
                router,
                "ask_freellmapi",
                return_value={"ok": True, "engine": "freellmapi", "model": "auto:smartnfast", "text": "FALLBACK_OK"},
            ),
        ):
            res = router.dispatch_ask(prompt="hello test", engine="auto", task="quick")
            self.assertTrue(res["ok"])
            self.assertEqual(res["engine"], "freellmapi")
            self.assertEqual(res["text"], "FALLBACK_OK")
            self.assertEqual(len(res["failover_from"]), 2)

        st = router.get_fleet_status()
        self.assertEqual(st["active_count"], 0)
        self.assertEqual(len(st["recent_runs"]), 1)
        self.assertTrue(st["recent_runs"][0]["ok"])
        self.assertEqual(st["recent_runs"][0]["failovers"], 2)
        self.assertTrue(any("DONE" in e for e in st["recent_events"]))

    def test_freellmapi_attempt_capped_and_cooldown_on_generic_failure(self) -> None:
        seen = {}

        def fake_ask(prompt, model, timeout=90.0, task="code"):
            seen["timeout"] = timeout
            raise RuntimeError("connection reset")

        with (
            mock.patch.object(router, "ask_freellmapi", side_effect=fake_ask),
            mock.patch.object(router.get_store(), "set_model_cooldown") as cooldown,
        ):
            res = router.dispatch_ask(prompt="hello", engine="freellmapi", task="quick", timeout=120)

        self.assertFalse(res["ok"])
        self.assertAlmostEqual(seen["timeout"], router.FREELLMAPI_ATTEMPT_TIMEOUT_S)
        self.assertTrue(
            any(c[0][2] == router.FREELLMAPI_FAILURE_COOLDOWN_S for c in cooldown.call_args_list),
            "generic failure should set a short cooldown",
        )

    def test_opencode_task_ladders_have_no_fake_freemodel(self) -> None:
        for task, models in router.OPENCODE_TASK_LADDERS.items():
            self.assertTrue(models, f"Empty ladder for {task}")
            for m in models:
                self.assertFalse(m.startswith("freemodel/"), f"Fake provider found: {m}")

    def test_opencode_ladders_include_every_free_model(self) -> None:
        for task, models in router.OPENCODE_TASK_LADDERS.items():
            for m in router.OPENCODE_STRONG_MODELS + router.OPENCODE_FREE_MODELS:
                self.assertIn(m, models, f"{m} missing from {task} ladder")

    def test_opencode_failover_reaches_free_model_missing_from_curated_ladder(self) -> None:
        seen: list[str] = []
        target = "opencode/deepseek-v4.1-flash-free"

        def fake(prompt, model, workdir, timeout=120.0, agentic=False):
            seen.append(model)
            if model != target:
                raise RuntimeError("boom")
            return {"ok": True, "reply": "HXG_OK"}

        with mock.patch.object(router, "ask_opencode", side_effect=fake):
            res = router.dispatch_ask(prompt="hi", engine="opencode", task="quick", failover=True, timeout=30)
        self.assertTrue(res["ok"])
        self.assertIn(target, seen)

    def test_mcp_stdio_initialize_list_and_status(self) -> None:
        in_data = "\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "fleet_status", "arguments": {}}}),
        ]) + "\n"
        out_buf = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(in_data)), mock.patch("sys.stdout", out_buf):
            rc = mcp_server.serve_stdio()
        self.assertEqual(rc, 0)
        lines = [json.loads(line) for line in out_buf.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[0]["result"]["serverInfo"]["name"], "harnessxgate")
        tool_names = [t["name"] for t in lines[1]["result"]["tools"]]
        for core_tool in ("fleet_health", "fleet_status", "fleet_ask", "fleet_sessions", "fleet_catalog", "fleet_context_seed", "fleet_skills", "team_project", "team_mission", "center_snapshot"):
            self.assertIn(core_tool, tool_names)
        self.assertFalse(lines[2]["result"]["isError"])

    def test_dashboard_endpoints_and_validation(self) -> None:
        srv = dashboard.http.server.ThreadingHTTPServer(("127.0.0.1", 0), dashboard.DashboardHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(f"http://127.0.0.1:{port}/", timeout=3) as r:
                self.assertEqual(r.status, 200)
                html = r.read().decode("utf-8")
                self.assertIn("HarnessXGate", html)
                self.assertIn("Quick Ask", html)
            with opener.open(f"http://127.0.0.1:{port}/api/status", timeout=3) as r:
                self.assertEqual(r.status, 200)
                st = json.loads(r.read().decode("utf-8"))
                self.assertTrue(st["ok"])
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/ask",
                    data=b'{"prompt":"   "}',
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                opener.open(req, timeout=3)
            self.assertEqual(ctx.exception.code, 400)
            ctx.exception.close()
        finally:
            srv.shutdown()
            srv.server_close()

    def test_explicit_engine_does_not_cross_failover_by_default(self) -> None:
        with mock.patch.object(router, "ask_opencode", side_effect=RuntimeError("opencode CLI not found")), mock.patch.object(
            router, "ask_freellmapi", return_value={"ok": True, "engine": "freellmapi", "model": "m", "text": "x"}
        ) as fl:
            res = router.dispatch_ask(prompt="hi", engine="opencode", task="quick")
        self.assertFalse(res["ok"])
        fl.assert_not_called()

    def test_stale_run_is_reaped(self) -> None:
        router._update_run_state("deadbeef", {"engine": "opencode", "model": "m", "task": "code", "started_ts": 0, "prompt_preview": "old"})
        router._update_run_state("trigger", {"engine": "opencode", "model": "m", "task": "code", "started_ts": time.time(), "prompt_preview": "new"})
        router._update_run_state(
            "trigger",
            None,
            finish={"ok": True, "text": "done", "engine": "opencode", "model": "m"},
        )
        st = router.get_fleet_status()
        self.assertEqual(st["active_count"], 0)
        self.assertTrue(any("reaped" in str(r.get("reply_preview", "")) for r in st["recent_runs"]))

    def test_prompt_preview_redacted_by_default(self) -> None:
        secretish = "my secret prompt " + "x" * 50
        with mock.patch.object(router, "ask_freellmapi", return_value={"ok": True, "engine": "freellmapi", "model": "m", "text": "private reply"}):
            res = router.dispatch_ask(prompt=secretish, engine="freellmapi", task="quick")
        self.assertTrue(res["ok"])
        st = router.get_fleet_status()
        self.assertNotIn("secret prompt", json.dumps(st))
        self.assertNotIn("private reply", json.dumps(st["recent_runs"]))
        state_text = router.STATE_PATH.read_text(encoding="utf-8")
        self.assertNotIn("secret prompt", state_text)

    def test_win_to_wsl_path_on_posix(self) -> None:
        self.assertEqual(router._win_to_wsl_path("C:/Projects/x"), "/mnt/c/Projects/x")
        self.assertEqual(router._win_to_wsl_path(r"D:\Work\y"), "/mnt/d/Work/y")

    def test_ladders_have_no_cross_engine_rungs(self) -> None:
        for models in router.OPENCODE_TASK_LADDERS.values():
            for m in models:
                self.assertFalse(m.startswith("freellmapi/"), m)

    def test_dashboard_rejects_cross_origin_and_unknown_api(self) -> None:
        srv = dashboard.http.server.ThreadingHTTPServer(("127.0.0.1", 0), dashboard.DashboardHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                opener.open(f"http://127.0.0.1:{port}/api/nope", timeout=3)
            self.assertEqual(ctx.exception.code, 404)
            ctx.exception.close()
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/ask",
                data=b'{"prompt":"hi"}',
                headers={"Content-Type": "application/json", "Origin": "https://evil.example"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx2:
                opener.open(req, timeout=3)
            self.assertEqual(ctx2.exception.code, 403)
            ctx2.exception.close()
        finally:
            srv.shutdown()
            srv.server_close()

    def test_deepai_failure_surfaces_upstream_error(self) -> None:
        with mock.patch.object(router, "ask_deepai_http", return_value={"ok": False, "error": "HTTP 403: Model transport authentication required.", "model": None, "base_url": "http://127.0.0.1:63599"}):
            res = router.dispatch_ask(prompt="hi", engine="deepai", task="quick", timeout=5)
        self.assertFalse(res["ok"])
        self.assertIn("transport authentication", res["error"])

    def test_no_hardcoded_personal_identifiers(self) -> None:
        forbidden = ["emadg", "elilain_secret", "Elsebaey", "medical_dms", "hugesystem"]
        for path in REPO_ROOT.rglob("*"):
            if not path.is_file() or ".git" in path.parts or "__pycache__" in path.parts:
                continue
            if path.name in ("test_harnessxgate.py", "test_fleet_router.py"):
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            for tok in forbidden:
                self.assertNotIn(tok, text, f"Forbidden personal token {tok!r} in {path}")


if __name__ == "__main__":
    unittest.main()
