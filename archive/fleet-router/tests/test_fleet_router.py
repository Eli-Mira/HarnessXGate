"""Stdlib tests for fleet-router dispatch (no engine/network calls)."""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import vex_fleet_dispatch as fleet  # noqa: E402


class TestFleetRouter(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        tmp = pathlib.Path(self._tmp.name)
        self._orig_state = fleet.STATE_PATH
        self._orig_events = fleet.EVENTS_LOG_PATH
        fleet.STATE_PATH = tmp / "fleet_state.json"
        fleet.EVENTS_LOG_PATH = tmp / "fleet_events.log"

    def tearDown(self) -> None:
        fleet.STATE_PATH = self._orig_state
        fleet.EVENTS_LOG_PATH = self._orig_events
        self._tmp.cleanup()

    def test_win_to_wsl_path_posix(self) -> None:
        self.assertEqual(fleet._win_to_wsl_path("C:/Projects/x"), "/mnt/c/Projects/x")
        self.assertEqual(fleet._win_to_wsl_path(r"D:\Work\y"), "/mnt/d/Work/y")

    def test_stale_run_reaped_on_transition_not_on_read(self) -> None:
        fleet._update_run_state("ghost123", {"engine": "freellmapi", "model": "m", "started_ts": 0, "prompt_preview": "old"})
        before = fleet.STATE_PATH.read_bytes()
        st = fleet.get_fleet_status()
        self.assertEqual(st["active_count"], 0)
        self.assertEqual(st["stale_count"], 1)
        self.assertEqual(fleet.STATE_PATH.read_bytes(), before, "status read must not rewrite state")
        fleet._update_run_state("live123", {"engine": "opencode", "model": "m", "started_ts": time.time()})
        after = json.loads(fleet.STATE_PATH.read_text(encoding="utf-8"))
        self.assertNotIn("ghost123", after["active"])
        self.assertTrue(any(r["run_id"] == "ghost123" and "reaped" in str(r.get("reply_preview", "")) for r in after["recent"]))
        st2 = fleet.get_fleet_status()
        self.assertEqual(st2["active_count"], 1)
        self.assertEqual(st2["stale_count"], 0)

    def test_corrupt_started_ts_does_not_crash(self) -> None:
        fleet._update_run_state("badts001", {"engine": "opencode", "model": "m", "started_ts": "not-a-number"})
        st = fleet.get_fleet_status()
        self.assertEqual(st["ok"], True)

    def test_preview_redacted_by_default(self) -> None:
        self.assertNotIn("secret", fleet._preview("my secret prompt"))
        self.assertTrue(fleet._preview("hello").startswith("[redacted:"))

    def test_no_personal_literals_in_code(self) -> None:
        for name in ("vex_fleet_dispatch.py", "fleet_dashboard.py", "vex_fleet_mcp.py", "fleet_watch.py"):
            text = (ROOT / name).read_text(encoding="utf-8")
            for tok in ("Mira-Lyra", "emadg"):
                self.assertNotIn(tok, text, f"{tok} in {name}")

    def test_dashboard_help_exits_zero(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(ROOT / "fleet_dashboard.py"), "--help"],
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("--port", proc.stdout)

    def test_dispatch_deadline_bounds_ladder(self) -> None:
        calls = {"n": 0}

        def _slow(*a: object, **k: object) -> dict[str, object]:
            calls["n"] += 1
            raise RuntimeError("timed out")

        with mock.patch.object(fleet, "_tcp_alive", return_value=False), mock.patch.object(
            fleet, "ask_opencode", side_effect=_slow
        ), mock.patch.object(fleet, "ask_copilot", side_effect=_slow), mock.patch.object(
            fleet, "ask_freellmapi", side_effect=_slow
        ):
            res = fleet.dispatch_ask(
                engine="auto", model=None, prompt="hi", workdir=".", agentic=False,
                failover=True, timeout=0.01, task="quick",
            )
        self.assertFalse(res["ok"])
        self.assertGreaterEqual(calls["n"], 1)
        # deadline must actually stop the walk (no unbounded ladder burn)
        self.assertLess(calls["n"], 20)


if __name__ == "__main__":
    unittest.main()
