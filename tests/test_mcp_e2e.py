"""End-to-end stdio test: spawn the real MCP server and speak JSON-RPC over its pipes."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent

EXPECTED_TOOLS = [
    "fleet_health",
    "fleet_status",
    "fleet_ask",
    "fleet_sessions",
    "fleet_catalog",
    "fleet_context_seed",
    "fleet_skills",
    "team_project",
    "team_mission",
    "center_snapshot",
]

PROTOCOL_VERSION = "2024-11-05"


class TestMcpServerStdioE2E(unittest.TestCase):
    def test_initialize_and_tools_list_over_stdio(self) -> None:
        requests = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "hxg-e2e", "version": "0"},
                },
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        ]
        payload = "".join(json.dumps(req) + "\n" for req in requests)

        with tempfile.TemporaryDirectory() as tmp:
            env = dict(
                os.environ,
                HARNESSXGATE_HOME=tmp,
                PYTHONPATH=str(REPO_ROOT),
                PYTHONIOENCODING="utf-8",
            )
            proc = subprocess.Popen(
                [sys.executable, "-m", "harnessxgate", "mcp"],
                cwd=str(REPO_ROOT),
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
            )
            try:
                stdout, stderr = proc.communicate(payload, timeout=120)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
                self.fail("MCP server did not exit after stdin was closed")

        self.assertEqual(proc.returncode, 0, stderr)

        responses = [json.loads(line) for line in stdout.splitlines() if line.strip()]
        self.assertEqual(len(responses), 2, stdout)
        init, listing = responses

        self.assertEqual(init["id"], 1)
        self.assertEqual(init["result"]["serverInfo"]["name"], "harnessxgate")
        self.assertEqual(init["result"]["protocolVersion"], PROTOCOL_VERSION)
        self.assertIn("tools", init["result"]["capabilities"])

        self.assertEqual(listing["id"], 2)
        tool_names = [tool["name"] for tool in listing["result"]["tools"]]
        self.assertEqual(tool_names, EXPECTED_TOOLS)


if __name__ == "__main__":
    unittest.main()
