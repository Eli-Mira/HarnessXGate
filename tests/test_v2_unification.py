"""Comprehensive stdlib E2E & unit test suite for HarnessXGate v2 Unification."""

from __future__ import annotations

import json
import pathlib
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.request
from unittest import mock

from harnessxgate import (
    command_center,
    context_seeder,
    dashboard,
    mcp_server,
    router,
    sandbox,
    skills,
    team,
)


class TestHarnessXGateV2(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self._orig_home = router.HOME_DIR
        self._orig_state = router.STATE_PATH
        self._orig_events = router.EVENTS_LOG_PATH
        self._orig_config = router.CONFIG_PATH
        router.HOME_DIR = self.tmp / "hxg_home"
        router.STATE_PATH = router.HOME_DIR / "fleet_state.json"
        router.EVENTS_LOG_PATH = router.HOME_DIR / "fleet_events.log"
        router.CONFIG_PATH = router.HOME_DIR / "config.json"

    def tearDown(self) -> None:
        router.HOME_DIR = self._orig_home
        router.STATE_PATH = self._orig_state
        router.EVENTS_LOG_PATH = self._orig_events
        router.CONFIG_PATH = self._orig_config
        self._tmp.cleanup()

    # ------------------------------------------------------------------
    # 1. Unified Router: Classifier, Cooldowns, no_freellmapi, Catalog
    # ------------------------------------------------------------------

    def test_task_classifier_and_no_freellmapi_block(self) -> None:
        self.assertEqual(router.classify_task("Please do a security audit and code review"), "review")
        self.assertEqual(router.classify_task("Design the system architecture and trade-offs"), "deep")
        self.assertEqual(router.classify_task("Fix this Python function bug in api.py"), "code")
        self.assertEqual(router.classify_task("Reply with only OK"), "quick")

        with (
            mock.patch.object(router, "ask_opencode", side_effect=RuntimeError("opencode CLI not found")),
            mock.patch.object(router, "ask_copilot", side_effect=RuntimeError("copilot CLI not found")),
            mock.patch.object(router, "ask_deepai_http", side_effect=RuntimeError("deepai unreachable")),
            mock.patch.object(router, "ask_ollama", side_effect=RuntimeError("ollama unreachable")),
            mock.patch.object(router, "ask_freellmapi", return_value={"ok": True, "engine": "freellmapi", "model": "m", "text": "x"}) as fl,
        ):
            res = router.dispatch_ask(prompt="ping", engine="auto", no_freellmapi=True)
        self.assertFalse(res["ok"])
        fl.assert_not_called()

    def test_rate_limit_cooldown_skips_throttled_model(self) -> None:
        store = router.get_store()
        store.set_model_cooldown("freellmapi", "auto:vex-turbo", 60.0, "HTTP 429 rate limit")
        self.assertTrue(store.is_model_on_cooldown("freellmapi", "auto:vex-turbo"))
        models = router._models_for_engine("freellmapi", None, failover=True, task="quick")
        self.assertNotIn("auto:vex-turbo", models)
        self.assertIn("auto:smartnfast", models)

    def test_status_read_does_not_write_legacy_state(self) -> None:
        calls = []
        with mock.patch.object(router, "_mirror_state_json", side_effect=lambda: calls.append(1)):
            router.get_fleet_status(events_limit=5)
        self.assertEqual(calls, [], "status reads must not write the legacy mirror")

    def test_run_transition_mirrors_legacy_state(self) -> None:
        router._update_run_state(
            "mirror-check",
            {"engine": "opencode", "model": "m", "task": "code", "started_ts": time.time(), "prompt_preview": "p"},
        )
        payload = json.loads(router.STATE_PATH.read_text(encoding="utf-8"))
        self.assertIn("mirror-check", json.dumps(payload))

    def test_status_read_does_not_reap_stale_runs(self) -> None:
        store = router.get_store()
        store.upsert_active_run(
            "stale-read",
            {
                "engine": "opencode",
                "model": "m",
                "task": "code",
                "started_ts": time.time() - 10000,
                "prompt_preview": "p",
            },
        )
        st = router.get_fleet_status(events_limit=5)
        self.assertEqual(st["stale_count"], 1)
        self.assertNotIn("stale-read", [r["run_id"] for r in st["active_runs"]])
        con = sqlite3.connect(store.db_path)
        try:
            status = con.execute("SELECT status FROM runs WHERE run_id = 'stale-read'").fetchone()[0]
        finally:
            con.close()
        self.assertEqual(status, "running")

    def test_mcp_fleet_status_read_is_pure(self) -> None:
        calls = []
        with mock.patch.object(router, "_mirror_state_json", side_effect=lambda: calls.append(1)):
            data = mcp_server.handle_tool_call("fleet_status", {"events_limit": 5})
        self.assertEqual(calls, [], "MCP fleet_status must not write the legacy mirror")
        self.assertTrue(data["ok"])

    def test_mcp_tool_text_is_compact(self) -> None:
        text = mcp_server._tool_text({"ok": True, "active_runs": [1]})
        self.assertEqual(text, '{"ok":true,"active_runs":[1]}')

    def test_update_run_state_reaps_stale_runs(self) -> None:
        store = router.get_store()
        store.upsert_active_run(
            "stale-transition",
            {
                "engine": "opencode",
                "model": "m",
                "task": "code",
                "started_ts": time.time() - 10000,
                "prompt_preview": "p",
            },
        )
        router._update_run_state(
            "fresh-run",
            {"engine": "opencode", "model": "m", "task": "code", "started_ts": time.time(), "prompt_preview": "p"},
        )
        con = sqlite3.connect(store.db_path)
        try:
            status = con.execute("SELECT status FROM runs WHERE run_id = 'stale-transition'").fetchone()[0]
        finally:
            con.close()
        self.assertEqual(status, "done")

    # ------------------------------------------------------------------
    # 2. Pluggable ECC Pack & Dynamic Skill Router
    # ------------------------------------------------------------------

    def test_ecc_pack_discovery_pinning_and_bundle(self) -> None:
        ecc = self.tmp / "mock_ecc"
        (ecc / "agents").mkdir(parents=True)
        (ecc / "skills" / "security-scan").mkdir(parents=True)
        (ecc / "skills" / "tdd-workflow").mkdir(parents=True)

        (ecc / "agents" / "security-reviewer.md").write_text(
            "---\nname: security-reviewer\ndescription: Audits auth and secrets\n---\nAlways check auth boundaries.",
            encoding="utf-8",
        )
        sk_sec = ecc / "skills" / "security-scan" / "SKILL.md"
        sk_sec.write_text(
            "---\nname: security-scan\ndescription: Security audit and secret vulnerability scan\n---\nScan all diffs.",
            encoding="utf-8",
        )
        (ecc / "skills" / "tdd-workflow" / "SKILL.md").write_text(
            "---\nname: tdd-workflow\ndescription: Unit testing and pytest verification\n---\nWrite failing tests first.",
            encoding="utf-8",
        )

        reg = skills.SkillPackRegistry(ecc_dir=ecc, skill_roots=[("ecc", ecc / "skills")])
        self.assertIn("security-reviewer", reg.agents)
        self.assertIn("security-scan", reg.skills)

        bundle = reg.select_bundle_for_mission(
            title="Audit auth token security",
            prompt="Check auth permissions and vulnerability handling",
            role="security",
            max_skills=2,
        )
        self.assertTrue(bundle["ok"])
        self.assertEqual(bundle["agent"]["name"], "security-reviewer")
        self.assertEqual(bundle["skills"][0]["name"], "security-scan")
        self.assertIn("Always check auth boundaries", bundle["prompt_header"])

        # Pinning detects file tamper
        self.assertTrue(reg.verify_pinned("security-scan"))
        sk_sec.write_text("---\nname: security-scan\n---\nTAMPERED", encoding="utf-8")
        self.assertFalse(reg.verify_pinned("security-scan"))
        self.assertIn("STALE: security-scan", reg.detect_conflicts(["security-scan"]))

    # ------------------------------------------------------------------
    # 3. Context Seeder: Redaction + FreeLLMAPI Distillation + Fallback
    # ------------------------------------------------------------------

    def test_context_seeder_redacts_secrets_and_uses_freellmapi(self) -> None:
        chat_log = self.tmp / "old_session.jsonl"
        chat_log.write_text(
            json.dumps({"role": "user", "content": "[DECISION] Use SQLite WAL. Key is sk-proj-1234567890abcdef1234567890"}) + "\n"
            + json.dumps({"role": "assistant", "content": "Authorization: Bearer supersecret_token_99999 agreed."}) + "\n",
            encoding="utf-8",
        )

        with mock.patch.object(
            router,
            "dispatch_ask",
            return_value={"ok": True, "engine": "freellmapi", "model": "auto:vex-turbo", "text": "## Goal\nBuild v2 cleanly"},
        ) as mocked_ask:
            res = context_seeder.seed_project_context([f"transcript:{chat_log}"], goal="Unify v2", use_freellmapi=True)

        self.assertTrue(res["ok"])
        self.assertGreaterEqual(res["redactions_applied"], 2)
        self.assertTrue(res["distiller"].startswith("freellmapi:"))
        sent_prompt = mocked_ask.call_args.kwargs["prompt"]
        self.assertNotIn("sk-proj-1234567890abcdef1234567890", sent_prompt)
        self.assertNotIn("supersecret_token_99999", sent_prompt)
        self.assertIn("[REDACTED_API_KEY]", sent_prompt)

    # ------------------------------------------------------------------
    # 4. Security Gates (Tier 0 & Tier 1 Elevation)
    # ------------------------------------------------------------------

    def test_tier0_gate_blocks_secrets_scope_and_elevates_tier1(self) -> None:
        # Clean Tier-0 diff
        clean = sandbox.run_tier0_gate(
            changed_files=["src/math_utils.py"],
            diff_text="+++ b/src/math_utils.py\n+def add(a, b):\n+    return a + b\n",
            scope_paths=["src/"],
        )
        self.assertTrue(clean["ok"])
        self.assertEqual(clean["required_tier"], 0)

        # Secret leak + out of scope + protected path + Tier-1 auth path
        bad = sandbox.run_tier0_gate(
            changed_files=["auth/login.py", ".git/hooks/pre-commit", "other/file.py"],
            diff_text="+++ b/auth/login.py\n+TOKEN = 'ghp_123456789012345678901234567890'\n+rm -rf /\n",
            scope_paths=["auth/"],
        )
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["required_tier"], 1)
        codes = {v["code"] for v in bad["violations"]}
        self.assertIn("PROTECTED_PATH", codes)
        self.assertIn("OUT_OF_SCOPE", codes)
        self.assertIn("SECRET_LEAK", codes)
        self.assertIn("DANGEROUS_DESTRUCTIVE_RM_ROOT", codes)

    # ------------------------------------------------------------------
    # 5. Autonomous Team DAG + Real Git Worktrees + Tier-1 Consensus
    # ------------------------------------------------------------------

    def _init_git_repo(self) -> pathlib.Path:
        repo = self.tmp / "demo_repo"
        repo.mkdir()
        subprocess.run(["git", "-C", str(repo), "init", "-b", "main"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test Bot"], check=True, capture_output=True)
        (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)
        return repo

    def test_autonomous_team_worktree_dag_self_repair_and_tier1_consensus(self) -> None:
        repo = self._init_git_repo()
        created = team.create_project(name="Demo Autonomous", repo_path=str(repo))
        pid = created["project"]["id"]
        target_branch = created["project"]["target_branch"]
        self.assertTrue(target_branch.startswith("hxg/stage/"))

        planned = team.plan_project(
            project_id=pid,
            goal="Build module and auth guard",
            missions_spec=[
                {"id": "m1", "title": "Add calculator", "prompt": "Create calc.py", "scope_paths": ["calc.py"], "tier": 0},
                {"id": "m2", "title": "Add auth policy", "prompt": "Create auth_guard.py", "depends_on": ["m1"], "scope_paths": ["auth_guard.py"], "tier": 1},
            ],
            use_brain=False,
        )
        self.assertTrue(planned["ok"])
        m1_id, _m2_id = planned["missions"][0]["id"], planned["missions"][1]["id"]

        # Simulate worker: m1 fails once then self-repairs on attempt 2; m2 writes auth_guard.py
        def fake_worker(mission: dict, workdir: str, prompt: str, attempt: int) -> dict:
            wd = pathlib.Path(workdir)
            if mission["id"] == m1_id:
                if attempt == 1:
                    (wd / "calc.py").write_text("raise RuntimeError('broken')\n", encoding="utf-8")
                else:
                    (wd / "calc.py").write_text("VALUE = 42\n", encoding="utf-8")
            else:
                (wd / "auth_guard.py").write_text("def allow(role: str) -> bool:\n    return role == 'admin'\n", encoding="utf-8")
            return {"ok": True, "engine": "mock", "model": "mock-coder", "text": "done"}

        # Pre-seed Tier-1 cross-family approvals via mock headless review (Neon/gemini + Sonnet Med/claude)
        import sys  # noqa: F401  (portable interpreter path below)
        with mock.patch.object(
            router,
            "dispatch_brain",
            return_value={"ok": True, "engine": "mock", "model": "brain", "text": '{"approved": true, "notes": "looks solid"}'},
        ):
            run_res = team.run_project(
                pid,
                max_workers=2,
                test_command=[sys.executable, "-c", "import pathlib; exec(pathlib.Path('calc.py').read_text()) if pathlib.Path('calc.py').exists() else None"],
                headless_review=True,
                worker_fn=fake_worker,
            )

        self.assertTrue(run_res["ok"], run_res)
        self.assertEqual(run_res["counts"].get("completed"), 2)
        self.assertEqual(run_res["escalations"], [])

        # Verify staging branch has BOTH files merged while `main` remained untouched!
        files_on_stage = subprocess.run(
            ["git", "-C", str(repo), "ls-tree", "-r", "--name-only", target_branch],
            capture_output=True, text=True, check=True,
        ).stdout.splitlines()
        files_on_main = subprocess.run(
            ["git", "-C", str(repo), "ls-tree", "-r", "--name-only", "main"],
            capture_output=True, text=True, check=True,
        ).stdout.splitlines()
        self.assertIn("calc.py", files_on_stage)
        self.assertIn("auth_guard.py", files_on_stage)
        self.assertNotIn("calc.py", files_on_main)

    def test_brain_deadlock_escalates_to_eli_only_inbox(self) -> None:
        repo = self._init_git_repo()
        pid = team.create_project(name="Deadlock Demo", repo_path=str(repo))["project"]["id"]
        mid = team.create_mission(project_id=pid, title="Touch auth", prompt="Update auth.py", scope_paths=["auth.py"], tier=1)["mission"]["id"]

        team.record_signoff(mission_id=mid, reviewer="neon", family="gemini", approved=True, notes="LGTM")
        res = team.record_signoff(mission_id=mid, reviewer="sonnet_med", family="claude", approved=False, notes="Missing check")
        self.assertEqual(res["verdict"]["status"], "brain_deadlock")

    # ------------------------------------------------------------------
    # 6. Unified Read-Only AI Command Center & Dashboard App Mode
    # ------------------------------------------------------------------

    def test_command_center_readonly_board_verification_and_dashboard_routes(self) -> None:
        board_dir = self.tmp / "boards"
        board_dir.mkdir()
        board_file = board_dir / "BOARD_STATUS.md"
        board_file.write_text("# Board\nProgress: 12/20 done\n", encoding="utf-8")

        reg_file = self.tmp / "projects.toml"
        reg_file.write_text(
            f'[[projects]]\nname = "SampleBoard"\npriority = 1\nboard_dir = "{board_dir.as_posix()}"\nboard_files = ["BOARD_STATUS.md"]\n',
            encoding="utf-8",
        )

        snap = command_center.get_command_center_snapshot(registry_path=reg_file, check_readonly=True)
        self.assertTrue(snap["ok"])
        self.assertTrue(snap["boards"]["readonly_verified"])
        self.assertEqual(snap["boards"]["board_files_checked"], 1)
        bf = snap["boards"]["projects"][0]["board_files"][0]
        self.assertEqual(bf["heuristic_first_fraction"], {"done": 12, "total": 20})

        # Verify new dashboard routes & PWA manifest without blocking on external WSL/network probes
        fake_center = {
            "ok": True,
            "team": {"project_count": 0, "mission_count": 0, "open_escalation_count": 0},
            "opencode_qualification": {"qualified": False, "reason": "test_stub"},
            "boards": {"readonly_verified": True, "board_files_checked": 1, "projects": []},
        }
        srv = dashboard.http.server.ThreadingHTTPServer(("127.0.0.1", 0), dashboard.DashboardHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with mock.patch.object(dashboard, "get_center", return_value=fake_center):
                with opener.open(f"http://127.0.0.1:{port}/manifest.json", timeout=3) as r:
                    self.assertEqual(r.status, 200)
                    mf = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(mf["display"], "standalone")
                with opener.open(f"http://127.0.0.1:{port}/api/center", timeout=3) as r:
                    self.assertEqual(r.status, 200)
                    c = json.loads(r.read().decode("utf-8"))
                    self.assertIn("team", c)
                    self.assertIn("opencode_qualification", c)
                with opener.open(f"http://127.0.0.1:{port}/api/catalog", timeout=3) as r:
                    self.assertEqual(r.status, 200)
                    self.assertEqual(r.headers.get("X-Frame-Options"), "DENY")
                    self.assertIn("frame-ancestors 'none'", r.headers.get("Content-Security-Policy", ""))
                    cat = json.loads(r.read().decode("utf-8"))
                    self.assertIn("neon", cat["brain_profiles"])
                    self.assertIn("sonnet_med", cat["brain_profiles"])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_security_audit_hardenings(self) -> None:
        # 1. Context seeder refuses sensitive secret files
        env_file = self.tmp / ".env"
        env_file.write_text("SECRET=12345\n", encoding="utf-8")
        res_env = context_seeder.load_source(f"file:{env_file}")
        self.assertEqual(res_env.get("blocked"), "sensitive_file")
        self.assertEqual(res_env["text"], "")

        # 2. Team sanitizes traversal mission_id and flag-like target_branch
        repo = self._init_git_repo()
        proj = team.create_project(name="SafeProj", repo_path=str(repo), target_branch="--upload-pack=evil")["project"]
        self.assertTrue(proj["target_branch"].startswith("hxg/stage/"))
        m = team.create_mission(project_id=proj["id"], title="Check", prompt="Do work", mission_id="../../escape")["mission"]
        self.assertNotIn("..", m["id"])
        self.assertNotIn("/", m["id"])

    def test_desktop_app_single_instance_and_shutdown(self) -> None:
        from harnessxgate import desktop_app

        srv = dashboard.http.server.ThreadingHTTPServer(("127.0.0.1", 0), dashboard.DashboardHandler)
        dashboard._ACTIVE_SERVER = srv
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            chosen_port, already = desktop_app._choose_port(port)
            self.assertEqual(chosen_port, port)
            self.assertTrue(already)

            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/shutdown",
                data=b"{}",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with opener.open(req, timeout=3) as r:
                self.assertEqual(r.status, 200)
                data = json.loads(r.read().decode("utf-8"))
                self.assertTrue(data["ok"])
            t.join(timeout=3)
            self.assertFalse(t.is_alive())
        finally:
            dashboard._ACTIVE_SERVER = None
            srv.server_close()

    def test_antigravity_hermes_and_deepai_clean_dialogue_extraction(self) -> None:
        import os
        import sqlite3

        # 1. Antigravity transcript: USER_INPUT + PLANNER_RESPONSE kept, GENERIC tool noise dropped
        agy_brain = self.tmp / "agy_brain"
        log_fp = agy_brain / "conv-abc123" / ".system_generated" / "logs" / "transcript.jsonl"
        log_fp.parent.mkdir(parents=True)
        log_fp.write_text(
            json.dumps({"type": "USER_INPUT", "content": "<USER_REQUEST>\nBuild auth middleware\n</USER_REQUEST>"}) + "\n"
            + json.dumps({"type": "GENERIC", "content": "NOISY_TOOL_STDOUT_DUMP_12345"}) + "\n"
            + json.dumps({"type": "PLANNER_RESPONSE", "content": "We decided to use JWT rotation."}) + "\n",
            encoding="utf-8",
        )

        # 2. Hermes SQLite read-only sessions + messages
        hdb = self.tmp / "hermes_state.db"
        con = sqlite3.connect(str(hdb))
        con.execute("CREATE TABLE sessions (id TEXT, title TEXT, display_name TEXT, cwd TEXT, model TEXT, message_count INT, started_at REAL, last_activity_at REAL)")
        con.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, content TEXT, timestamp REAL)")
        con.execute("INSERT INTO sessions VALUES ('hs-1', 'ERP Migration Plan', NULL, 'C:/Projects', 'sonnet', 2, 1700000000, 1700000100)")
        con.execute("INSERT INTO messages (session_id, role, content, timestamp) VALUES ('hs-1', 'user', 'Check migration scripts', 1700000010)")
        con.execute("INSERT INTO messages (session_id, role, content, timestamp) VALUES ('hs-1', 'assistant', 'Found 3 SQL migrations ready.', 1700000020)")
        con.commit()
        con.close()

        # 3. DeepAI nested message JSONL (skips thinking/session metadata)
        da_fp = self.tmp / "deepai_sess.jsonl"
        da_fp.write_text(
            json.dumps({"type": "session", "id": "da-1"}) + "\n"
            + json.dumps({"type": "message", "message": {"role": "user", "content": [{"type": "text", "text": "Fix checkout bug"}]}}) + "\n"
            + json.dumps({"type": "message", "message": {"role": "assistant", "content": [{"type": "thinking", "text": "secret thoughts"}, {"type": "text", "text": "Patched cart total."}]}}) + "\n",
            encoding="utf-8",
        )

        with mock.patch.dict(os.environ, {"HARNESSXGATE_ANTIGRAVITY_DIR": str(agy_brain), "HARNESSXGATE_HERMES_DB": str(hdb)}):
            agy_src = context_seeder.load_source("antigravity:latest")
            self.assertIn("Build auth middleware", agy_src["text"])
            self.assertIn("JWT rotation", agy_src["text"])
            self.assertNotIn("NOISY_TOOL_STDOUT_DUMP_12345", agy_src["text"])

            hm_src = context_seeder.load_source("hermes:latest")
            self.assertIn("ERP Migration Plan", hm_src["text"])
            self.assertIn("Found 3 SQL migrations ready", hm_src["text"])

            convs = context_seeder.list_all_conversations(agent="antigravity", limit=5)
            self.assertEqual(convs["total"], 1)
            self.assertEqual(convs["conversations"][0]["source_spec"], "antigravity:conv-abc123")

        da_src = context_seeder.load_source(f"transcript:{da_fp}")
        self.assertIn("Fix checkout bug", da_src["text"])
        self.assertIn("Patched cart total", da_src["text"])
        self.assertNotIn("secret thoughts", da_src["text"])


if __name__ == "__main__":
    unittest.main()
