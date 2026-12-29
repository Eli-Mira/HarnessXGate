#!/usr/bin/env python3
"""Zero-dependency Unified MCP stdio server for HarnessXGate v2 (Antigravity, Claude, Cursor, Hermes)."""

from __future__ import annotations

import json
import sys
from typing import Any

from harnessxgate import (
    __version__,
    command_center,
    context_seeder,
    router,
    sandbox,
    skills,
    team,
)

PROTOCOL_VERSION = "2024-11-05"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "fleet_health",
        "description": "Check live health, setup hints, and model counts across OpenCode, Copilot CLI, FreeLLMAPI, DeepAI Code, and Ollama.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "fleet_status",
        "description": "Show live active workers, count per engine, elapsed time, and recent progress events.",
        "inputSchema": {
            "type": "object",
            "properties": {"events_limit": {"type": "integer", "default": 20}},
            "additionalProperties": False,
        },
    },
    {
        "name": "fleet_ask",
        "description": "Run a prompt or coding task through HarnessXGate v2 with automatic task classification, cooldown-aware model failover, and 5-engine support (OpenCode, Copilot, FreeLLMAPI, DeepAI, Ollama).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "Task or question text."},
                "engine": {
                    "type": "string",
                    "enum": ["auto", "opencode", "copilot", "freellmapi", "deepai", "ollama"],
                    "default": "auto",
                },
                "task": {
                    "type": "string",
                    "enum": ["auto", "quick", "code", "deep", "review", "security", "coding", "code-review", "ui-ux", "testing", "refactor", "docs", "research", "uncensored-creative"],
                    "default": "auto",
                },
                "model": {"type": "string", "description": "Optional explicit model or route ID."},
                "workdir": {"type": "string", "default": "."},
                "agentic": {"type": "boolean", "default": False},
                "no_freellmapi": {"type": "boolean", "default": False},
                "timeout": {"type": "number", "default": 120.0},
            },
            "required": ["prompt"],
        },
    },
    {
        "name": "fleet_sessions",
        "description": "List or inspect recent OpenCode, Copilot CLI, and DeepAI Code sessions.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "engine": {"type": "string", "enum": ["all", "opencode", "copilot", "deepai"], "default": "all"},
                "limit": {"type": "integer", "default": 10},
                "session_id": {"type": "string"},
            },
        },
    },
    {
        "name": "fleet_catalog",
        "description": "Inspect or live-refresh auto-discovered models, rate-limit cooldowns, and Tier-1 Brain profiles (Neon, Sonnet Med) across all 5 engines.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "refresh": {"type": "boolean", "default": False},
                "engine": {"type": "string"},
            },
        },
    },
    {
        "name": "fleet_context_seed",
        "description": "List recent conversations across Antigravity, Hermes (Lain), Copilot CLI, DeepAI Code, OpenCode, and Claude Code, OR ingest & distill them into a redacted PROJECT_BRIEF using FreeLLMAPI.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["seed", "list"], "default": "seed"},
                "agent": {"type": "string", "enum": ["all", "antigravity", "hermes", "copilot", "deepai", "opencode", "claude"], "default": "all"},
                "limit": {"type": "integer", "default": 20},
                "sources": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Specs like antigravity:latest, hermes:latest, copilot:latest, deepai:latest, opencode:latest, claude:latest, transcript:<path>, file:<path>, raw:<text>",
                },
                "goal": {"type": "string", "default": ""},
                "project_id": {"type": "string"},
                "use_freellmapi": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "fleet_skills",
        "description": "Discover mounted affaan-m/ecc agents & skills, select a token-budgeted skill bundle for a mission, or sync the ECC pack.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["summary", "select", "sync"], "default": "summary"},
                "title": {"type": "string", "default": ""},
                "prompt": {"type": "string", "default": ""},
                "role": {"type": "string", "default": "coder"},
                "explicit_skills": {"type": "array", "items": {"type": "string"}},
                "use_brain": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "team_project",
        "description": "Create, plan (host-driven or headless Tier-1 Neon DAG), list, or run autonomous multi-worker projects in isolated git worktrees.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["create", "plan", "list", "get", "run"], "default": "list"},
                "project_id": {"type": "string"},
                "name": {"type": "string"},
                "repo_path": {"type": "string"},
                "target_branch": {"type": "string"},
                "automerge_main": {"type": "boolean", "default": False},
                "goal": {"type": "string"},
                "context_brief": {"type": "string", "default": ""},
                "context_sources": {"type": "array", "items": {"type": "string"}},
                "missions": {"type": "array", "items": {"type": "object"}},
                "max_workers": {"type": "integer", "default": 3},
                "test_command": {"type": "array", "items": {"type": "string"}},
                "use_container_sandbox": {"type": "boolean", "default": False},
                "headless_review": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "team_mission",
        "description": "Manage missions, record Tier-1 Brain sign-offs (Neon / Sonnet Med), or inspect/resolve Needs-Eli-ONLY escalations.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["create", "list", "get", "signoff", "escalations", "resolve_escalation"],
                    "default": "list",
                },
                "project_id": {"type": "string"},
                "mission_id": {"type": "string"},
                "title": {"type": "string"},
                "prompt": {"type": "string"},
                "role": {"type": "string", "default": "coder"},
                "depends_on": {"type": "array", "items": {"type": "string"}},
                "scope_paths": {"type": "array", "items": {"type": "string"}},
                "tier": {"type": "integer", "default": 0},
                "reviewer": {"type": "string"},
                "family": {"type": "string"},
                "approved": {"type": "boolean"},
                "notes": {"type": "string", "default": ""},
                "escalation_id": {"type": "string"},
                "resolution": {"type": "string"},
                "status": {"type": "string"},
            },
        },
    },
    {
        "name": "center_snapshot",
        "description": "Get the unified read-only AI Command Center snapshot (SHA-256 verified project boards, autonomous team DAGs, Eli escalations, ECC pack, container sandbox, and OpenCode qualification guard).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "registry_path": {"type": "string"},
                "check_readonly": {"type": "boolean", "default": True},
                "include_health": {"type": "boolean", "default": False},
                "qualify_opencode": {"type": "boolean", "default": False},
            },
        },
    },
]


def _tool_text(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, default=str, separators=(",", ":"))


def handle_tool_call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name == "fleet_health":
        return router.check_all_health()
    if name == "fleet_status":
        return router.get_fleet_status(events_limit=int(args.get("events_limit", 20)))
    if name == "fleet_ask":
        try:
            req_timeout = float(args.get("timeout", 120.0))
        except (TypeError, ValueError) as exc:
            raise ValueError("timeout must be a number") from exc
        eng = str(args.get("engine", "auto"))
        return router.dispatch_ask(
            prompt=str(args["prompt"]),
            engine=eng,
            model=args.get("model"),
            workdir=str(args.get("workdir", ".")),
            agentic=bool(args.get("agentic", False)),
            failover=True,
            allow_cross_engine_failover=(eng == "auto"),
            no_freellmapi=bool(args.get("no_freellmapi", False)),
            timeout=min(max(req_timeout, 1.0), 600.0),
            task=str(args.get("task", "auto")),
        )
    if name == "fleet_sessions":
        return router.list_sessions(
            engine=str(args.get("engine", "all")),
            limit=int(args.get("limit", 10)),
            session_id=args.get("session_id"),
        )
    if name == "fleet_catalog":
        if args.get("refresh"):
            return router.refresh_model_catalog()
        return {
            "ok": True,
            "catalog": router.get_store().list_catalog(engine=args.get("engine")),
            "brain_profiles": router.get_brain_profiles(),
            "task_profiles": router.get_task_routing_profiles(),
        }
    if name == "fleet_context_seed":
        if str(args.get("action", "seed")) == "list":
            return context_seeder.list_all_conversations(
                agent=str(args.get("agent", "all")),
                limit=int(args.get("limit", 20)),
            )
        return context_seeder.seed_project_context(
            sources=[str(s) for s in (args.get("sources") or [])],
            goal=str(args.get("goal", "")),
            project_id=args.get("project_id"),
            use_freellmapi=bool(args.get("use_freellmapi", True)),
        )
    if name == "fleet_skills":
        action = str(args.get("action", "summary"))
        if action == "sync":
            return skills.sync_ecc_pack()
        reg = skills.SkillPackRegistry()
        if action == "select":
            return reg.select_bundle_for_mission(
                title=str(args.get("title", "")),
                prompt=str(args.get("prompt", "")),
                role=str(args.get("role", "coder")),
                explicit_skills=args.get("explicit_skills"),
                use_brain=bool(args.get("use_brain", False)),
            )
        return reg.summary()
    if name == "team_project":
        action = str(args.get("action", "list"))
        store = router.get_store()
        if action == "create":
            return team.create_project(
                name=str(args.get("name") or "Untitled Project"),
                repo_path=str(args.get("repo_path") or "."),
                target_branch=args.get("target_branch"),
                automerge_main=bool(args.get("automerge_main", False)),
                context_brief=str(args.get("context_brief", "")),
                context_sources=args.get("context_sources"),
            )
        if action == "plan":
            return team.plan_project(
                project_id=str(args["project_id"]),
                goal=str(args.get("goal") or ""),
                missions_spec=args.get("missions"),
                use_brain=not bool(args.get("missions")),
            )
        if action == "get":
            pid = str(args["project_id"])
            proj = store.get_project(pid)
            if not proj:
                return {"ok": False, "error": f"Unknown project_id: {pid}"}
            return {"ok": True, "project": proj, "missions": store.list_missions(project_id=pid)}
        if action == "run":
            return team.run_project(
                project_id=str(args["project_id"]),
                max_workers=int(args.get("max_workers", 3)),
                test_command=args.get("test_command"),
                use_container_sandbox=bool(args.get("use_container_sandbox", False)),
                headless_review=bool(args.get("headless_review", True)),
            )
        return {"ok": True, "projects": store.list_projects()}
    if name == "team_mission":
        action = str(args.get("action", "list"))
        store = router.get_store()
        if action == "create":
            return team.create_mission(
                project_id=str(args["project_id"]),
                title=str(args["title"]),
                prompt=str(args["prompt"]),
                role=str(args.get("role", "coder")),
                depends_on=args.get("depends_on"),
                scope_paths=args.get("scope_paths"),
                tier=int(args.get("tier", 0)),
            )
        if action == "get":
            m = store.get_mission(str(args["mission_id"]))
            return {"ok": bool(m), "mission": m} if m else {"ok": False, "error": "mission not found"}
        if action == "signoff":
            return team.record_signoff(
                mission_id=str(args["mission_id"]),
                reviewer=str(args["reviewer"]),
                family=str(args["family"]),
                approved=bool(args["approved"]),
                notes=str(args.get("notes", "")),
            )
        if action == "escalations":
            return {"ok": True, "escalations": store.list_escalations(args.get("status") or "open")}
        if action == "resolve_escalation":
            rec = store.resolve_escalation(str(args["escalation_id"]), str(args.get("resolution", "resolved")))
            return {"ok": bool(rec), "escalation": rec}
        return {"ok": True, "missions": store.list_missions(project_id=args.get("project_id"), status=args.get("status"))}
    if name == "center_snapshot":
        if args.get("qualify_opencode"):
            return sandbox.run_opencode_canary()
        return command_center.get_command_center_snapshot(
            registry_path=args.get("registry_path"),
            check_readonly=bool(args.get("check_readonly", True)),
            include_health=bool(args.get("include_health", False)),
        )
    raise ValueError(f"Unknown tool: {name}")


def _write(obj: dict[str, Any]) -> None:
    payload = json.dumps(obj, ensure_ascii=False) + "\n"
    try:
        sys.stdout.write(payload)
    except UnicodeEncodeError:
        sys.stdout.write(json.dumps(obj, ensure_ascii=True) + "\n")
    sys.stdout.flush()


def serve_stdio() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass
    for raw in sys.stdin:
        line = raw.lstrip("\ufeff").strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception as exc:
            _write({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}})
            continue
        if not isinstance(req, dict):
            _write({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request: expected object"}})
            continue
        msg_id = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}
        if not isinstance(params, dict):
            params = {}
        if method == "notifications/initialized" or msg_id is None:
            continue
        try:
            if method == "initialize":
                client_ver = params.get("protocolVersion") if isinstance(params, dict) else None
                _write({
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "protocolVersion": client_ver if isinstance(client_ver, str) and client_ver else PROTOCOL_VERSION,
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "harnessxgate", "version": __version__},
                    },
                })
            elif method == "tools/list":
                _write({"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}})
            elif method == "tools/call":
                data = handle_tool_call(str(params.get("name", "")), params.get("arguments") or {})
                _write({
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": _tool_text(data)}],
                        "isError": data.get("ok") is False,
                    },
                })
            elif method == "ping":
                _write({"jsonrpc": "2.0", "id": msg_id, "result": {}})
            else:
                _write({"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"Method not found: {method}"}})
        except Exception as exc:
            _write({"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32000, "message": str(exc)}})
    return 0


if __name__ == "__main__":
    raise SystemExit(serve_stdio())
