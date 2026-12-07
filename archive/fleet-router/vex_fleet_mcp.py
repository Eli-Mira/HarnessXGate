#!/usr/bin/env python3
"""Minimal zero-dependency MCP stdio server wrapping vex_fleet_dispatch.py for Vex (agy) and Lain (Hermes)."""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import vex_fleet_dispatch as fleet  # noqa: E402

_DISPATCH_PATH = HERE / "vex_fleet_dispatch.py"
_DISPATCH_MTIME = _DISPATCH_PATH.stat().st_mtime if _DISPATCH_PATH.exists() else 0.0


def _ensure_fresh_fleet() -> None:
    global fleet, _DISPATCH_MTIME
    try:
        mtime = _DISPATCH_PATH.stat().st_mtime
        if mtime != _DISPATCH_MTIME:
            fleet = importlib.reload(fleet)
            _DISPATCH_MTIME = mtime
    except Exception:
        pass

PROTOCOL_VERSION = "2024-11-05"
TOOLS: list[dict[str, Any]] = [
    {
        "name": "fleet_health",
        "description": "Check live health, active endpoints, and model counts across OpenCode, Copilot CLI, FreeLLMAPI (:31415), and DeepAI Code.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "fleet_status",
        "description": "Show live active workers, count per engine, elapsed time, and recent progress events.",
        "inputSchema": {
            "type": "object",
            "properties": {"events_limit": {"type": "integer", "default": 15}},
            "additionalProperties": False,
        },
    },
    {
        "name": "fleet_ask",
        "description": "Run a prompt or agentic coding task through HarnessXGate with automatic task classification, live engine health probing, and multi-model FreeLLMAPI/OpenCode/Copilot failover (auto:vex-turbo, auto:vex-code-elite).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "Task or question text."},
                "engine": {
                    "type": "string",
                    "enum": ["auto", "opencode", "copilot", "freellmapi", "deepai"],
                    "default": "auto",
                },
                "task": {
                    "type": "string",
                    "enum": ["auto", "quick", "code", "deep", "review"],
                    "default": "auto",
                },
                "model": {"type": "string", "description": "Optional explicit model or route ID."},
                "workdir": {"type": "string", "default": "."},
                "agentic": {"type": "boolean", "default": False},
                "timeout": {"type": "number", "default": 90.0},
            },
            "required": ["prompt"],
        },
    },
    {
        "name": "fleet_sessions",
        "description": "List or inspect recent OpenCode, Copilot CLI, and DeepAI Code sessions and reports.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "engine": {"type": "string", "enum": ["all", "opencode", "copilot", "deepai"], "default": "all"},
                "limit": {"type": "integer", "default": 10},
                "session_id": {"type": "string"},
            },
        },
    },
]


def _call_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    _ensure_fresh_fleet()
    if name == "fleet_health":
        return {
            "freellmapi": fleet.check_freellmapi_health(),
            "deepai": fleet.check_deepai_health(),
            "opencode": fleet.check_opencode_health(),
            "copilot": fleet.check_copilot_health(),
        }
    if name == "fleet_status":
        return fleet.get_fleet_status(events_limit=int(args.get("events_limit", 15)))
    if name == "fleet_ask":
        return fleet.dispatch_ask(
            engine=str(args.get("engine", "auto")),
            model=args.get("model"),
            prompt=str(args["prompt"]),
            workdir=str(args.get("workdir", ".")),
            agentic=bool(args.get("agentic", False)),
            failover=True,
            timeout=float(args.get("timeout", 90.0)),
            task=str(args.get("task", "auto")),
        )
    if name == "fleet_sessions":
        eng = str(args.get("engine", "all"))
        limit = int(args.get("limit", 10))
        sid = args.get("session_id")
        if eng == "opencode":
            return fleet.list_opencode_sessions(limit=limit, session_id=sid)
        if eng == "copilot":
            return fleet.list_copilot_sessions(limit=limit, session_id=sid)
        if eng == "deepai":
            return fleet.list_deepai_sessions(limit=limit, session_id=sid)
        return {
            "opencode": fleet.list_opencode_sessions(limit=limit),
            "copilot": fleet.list_copilot_sessions(limit=limit),
            "deepai": fleet.list_deepai_sessions(limit=limit),
        }
    raise ValueError(f"Unknown tool: {name}")


def _reply(msg_id: Any, result: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg_id, "result": result}, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _error(msg_id: Any, code: int, message: str) -> None:
    sys.stdout.write(
        json.dumps({"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}, ensure_ascii=False)
        + "\n"
    )
    sys.stdout.flush()


def main() -> int:
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception as exc:
            _error(None, -32700, f"Parse error: {exc}")
            continue
        if not isinstance(req, dict):
            _error(None, -32600, "Invalid Request: expected object")
            continue
        msg_id = req.get("id")
        method = req.get("method") or ""
        params = req.get("params") or {}
        if not isinstance(params, dict):
            params = {}
        if method == "notifications/initialized" or msg_id is None:
            continue
        try:
            if method == "initialize":
                _reply(
                    msg_id,
                    {
                        "protocolVersion": PROTOCOL_VERSION,
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "fleet-router", "version": "1.0.0"},
                    },
                )
            elif method == "tools/list":
                _reply(msg_id, {"tools": TOOLS})
            elif method == "tools/call":
                data = _call_tool(str(params.get("name", "")), params.get("arguments") or {})
                _reply(
                    msg_id,
                    {
                        "content": [{"type": "text", "text": json.dumps(data, indent=2, ensure_ascii=False)}],
                        "isError": data.get("ok") is False,
                    },
                )
            elif method == "ping":
                _reply(msg_id, {})
            else:
                _error(msg_id, -32601, f"Method not found: {method}")
        except Exception as exc:
            _error(msg_id, -32000, str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
