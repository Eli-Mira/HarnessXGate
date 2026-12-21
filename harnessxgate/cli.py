#!/usr/bin/env python3
"""Unified CLI for HarnessXGate v2 (`hxg`)."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import pathlib
import shlex
import shutil
import subprocess
import sys
import threading
import webbrowser
from dataclasses import asdict, replace

from harnessxgate import (
    __version__,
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


def _open_standalone_app_window(url: str) -> None:
    """Launch Chrome/Edge in lightweight frameless `--app=` desktop window mode, falling back to browser."""
    candidates = [
        shutil.which("msedge"),
        shutil.which("chrome"),
        shutil.which("google-chrome"),
        shutil.which("chromium"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    ]
    for cand in candidates:
        if cand and pathlib.Path(cand).exists():
            try:
                subprocess.Popen(
                    [cand, f"--app={url}", "--window-size=1280,860"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return
            except OSError:
                continue
    webbrowser.open(url)


def _run_setup() -> int:
    print("HarnessXGate v2 Quick Setup (press Enter to skip any step)\n")
    cfg = router.load_user_config()
    cur_url = cfg.get("freellmapi_url", "http://127.0.0.1:31415")
    try:
        url = input(f"OpenAI-compatible / FreeLLMAPI URL [{cur_url}]: ").strip() or cur_url
        key = getpass.getpass("API key (blank to keep existing/free engines only, input hidden): ").strip()
        ollama_cur = cfg.get("ollama_url", "http://127.0.0.1:11434")
        ollama_url = input(f"Ollama local URL [{ollama_cur}]: ").strip() or ollama_cur
        ecc_cur = cfg.get("ecc_dir") or str(skills.resolve_ecc_dir() or "")
        ecc_dir = input(f"affaan-m/ecc local pack dir [{ecc_cur}]: ").strip() or ecc_cur
        reg_cur = cfg.get("projects_registry") or ""
        reg_path = input(f"Read-only project boards TOML registry [{reg_cur}]: ").strip() or reg_cur
    except EOFError:
        print("\nSetup cancelled (stdin closed).", file=sys.stderr)
        return 130
    cfg["freellmapi_url"] = url
    cfg["ollama_url"] = ollama_url
    if key:
        cfg["freellmapi_api_key"] = key
    if ecc_dir:
        cfg["ecc_dir"] = ecc_dir
    if reg_path:
        cfg["projects_registry"] = reg_path
    path = router.save_user_config(cfg)
    print(f"\nSaved config to: {path}")
    print("Checking engines...")
    h = router.check_all_health()
    for name, info in h.items():
        print(f"  - {name:10s}: {info.get('status')} ({info.get('model_count', 0)} models)")
    print("\nNext: run `hxg app` for standalone desktop app mode, or `hxg` for browser UI!")
    return 0


def _positive_float(value: str) -> float:
    out = float(value)
    if out <= 0:
        raise argparse.ArgumentTypeError("must be > 0")
    return out


def _router_binary_pick(name: str) -> str | None:
    """What the router would use for a binary on this host (bridge doctor only)."""
    try:
        if name == "opencode":
            rt = router._resolve_opencode_runtime()
            return f"{rt.get('mode')}: {rt.get('bin') or 'none'}"
        found = shutil.which(name)
        return f"native: {found}" if found else "native: not found"
    except (OSError, RuntimeError, ValueError) as exc:
        return f"error: {exc}"


def _bridge_ports() -> list[tuple[str, str, int]]:
    """Configured service ports the bridge doctor probes."""
    cfg = router.load_user_config()
    entries = [
        ("dashboard", "http://127.0.0.1:7878"),
        ("opencode", os.environ.get("OPENCODE_URL") or cfg.get("opencode_url") or "http://127.0.0.1:49374"),
        ("freellmapi", os.environ.get("FREELLMAPI_URL") or cfg.get("freellmapi_url") or "http://127.0.0.1:31415"),
        ("ollama", os.environ.get("OLLAMA_HOST") or cfg.get("ollama_url") or "http://127.0.0.1:11434"),
    ]
    ports: list[tuple[str, str, int]] = []
    for label, value in entries:
        parsed = wsl_bridge.parse_host_port(value)
        if parsed:
            ports.append((label, parsed[0], parsed[1]))
    return ports


def _parse_ports(values: list[str]) -> list[tuple[str, str, int]]:
    ports: list[tuple[str, str, int]] = []
    for value in values:
        label, _, spec = value.rpartition("=")
        parsed = wsl_bridge.parse_host_port(spec)
        if not parsed:
            raise wsl_bridge.BridgeError(f"invalid --port {value!r} (expected host:port or label=host:port)")
        ports.append((label or parsed[0], parsed[0], parsed[1]))
    return ports


def _run_bridge(args: argparse.Namespace) -> int:
    action = getattr(args, "bridge_action", None)
    if not action:
        print("usage: hxg bridge {doctor|path|exec} ...", file=sys.stderr)
        return 2
    env = wsl_bridge.detect_env()
    try:
        if action == "path":
            print(wsl_bridge.convert_path(args.path, to=args.to, distro=args.distro or env.distro))
            return 0

        if action == "exec":
            cmd = list(args.cmd)
            if cmd and cmd[0] == "--":
                cmd = cmd[1:]
            if not cmd:
                print("hxg bridge exec: missing command (hxg bridge exec --side linux -- cmd ...)", file=sys.stderr)
                return 2
            plan = wsl_bridge.build_exec_plan(
                cmd, side=args.side, env=env, cwd=args.cwd, distro=args.distro or env.distro
            )
            hazard_side = wsl_bridge.WINDOWS if args.side == wsl_bridge.WINDOWS else wsl_bridge.LINUX
            for hazard in wsl_bridge.detect_quoting_hazards(cmd, side=hazard_side):
                print(f"[bridge] {hazard.level}: {hazard.message}", file=sys.stderr)
            for note in plan.notes:
                print(f"[bridge] {note}", file=sys.stderr)
            try:
                proc = wsl_bridge.run_exec_plan(plan, timeout=args.timeout)
            except subprocess.TimeoutExpired:
                print(f"hxg bridge exec: timed out after {args.timeout}s", file=sys.stderr)
                return 124
            except OSError as exc:
                print(f"hxg bridge exec: {exc}", file=sys.stderr)
                return 127
            return wsl_bridge.exit_code(proc)

        # action == "doctor"
        distro = args.distro or env.distro
        probed_linux, probed_windows = wsl_bridge.probe_homes(env, distro=distro)
        env = replace(
            env,
            linux_home=env.linux_home or probed_linux,
            windows_home=env.windows_home or probed_windows,
        )
        probes = wsl_bridge.live_probes(env, distro=distro, router_pick=_router_binary_pick)
        ports = _parse_ports(args.port) if args.port else _bridge_ports()
        binaries = tuple(args.binary) if args.binary else wsl_bridge.DEFAULT_BINARIES
        samples: list[tuple[str, list[str]]] = []
        for raw in args.cmd or []:
            try:
                samples.append((raw, shlex.split(raw)))
            except ValueError as exc:
                print(f"hxg bridge doctor: cannot split --cmd {raw!r}: {exc}", file=sys.stderr)
                return 2
        rows = wsl_bridge.run_doctor(
            env,
            probes,
            binaries=binaries,
            ports=tuple(ports),
            command_samples=tuple(samples),
        )
        if args.as_json:
            print(json.dumps([asdict(row) for row in rows], indent=2, ensure_ascii=False))
        else:
            print(wsl_bridge.render_doctor_table(rows))
        return wsl_bridge.doctor_exit_code(rows)
    except wsl_bridge.BridgeError as exc:
        print(f"hxg bridge {action}: {exc}", file=sys.stderr)
        return 2


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="hxg",
        description="HarnessXGate v2 — Unified Autonomous Project Maker, Multi-Engine Fleet Router & AI Command Center.",
    )
    p.add_argument("-v", "--version", action="version", version=f"HarnessXGate {__version__}")
    sub = p.add_subparsers(dest="command")

    ui_p = sub.add_parser("ui", help="Start the live Command Center dashboard (default)")
    ui_p.add_argument("--port", type=int, default=7878)
    ui_p.add_argument("--no-browser", action="store_true", help="Do not auto-open browser")

    app_p = sub.add_parser("app", help="Launch HarnessXGate in lightweight standalone desktop app window mode")
    app_p.add_argument("--port", type=int, default=7878)

    sub.add_parser("health", help="Check live status across OpenCode, Copilot, FreeLLMAPI, DeepAI, and Ollama")

    stat_p = sub.add_parser("status", help="Show active running workers and recent events")
    stat_p.add_argument("--limit", type=int, default=20)

    cat_p = sub.add_parser("catalog", help="Show or refresh live auto-discovered model catalog & Brain profiles")
    cat_p.add_argument("--refresh", action="store_true")
    cat_p.add_argument("--engine", default=None)

    ask_p = sub.add_parser("ask", help="Send a prompt with automatic task classification & failover")
    ask_p.add_argument("prompt", nargs="+", help="Your question or task")
    ask_p.add_argument("--engine", choices=["auto", "opencode", "copilot", "freellmapi", "deepai", "ollama"], default="auto")
    ask_p.add_argument("--task", choices=["auto", "quick", "code", "deep", "review", "security", "coding", "code-review", "ui-ux", "testing", "refactor", "docs", "research", "uncensored-creative"], default="auto")
    ask_p.add_argument("--model", default=None)
    ask_p.add_argument("--workdir", default=".")
    ask_p.add_argument("--agentic", action="store_true")
    ask_p.add_argument("--no-failover", action="store_true")
    ask_p.add_argument("--no-freellmapi", action="store_true")
    ask_p.add_argument("--timeout", type=_positive_float, default=120.0)
    ask_p.add_argument("--json", action="store_true", dest="as_json", help="Print full JSON telemetry")

    watch_p = sub.add_parser("watch", help="Live terminal worker monitor")
    watch_p.add_argument("--once", action="store_true")
    watch_p.add_argument("--interval", type=_positive_float, default=1.0)

    sess_p = sub.add_parser("sessions", help="List or inspect recent OpenCode, Copilot, and DeepAI sessions")
    sess_p.add_argument("--engine", choices=["all", "opencode", "copilot", "deepai"], default="all")
    sess_p.add_argument("--limit", type=int, default=10)
    sess_p.add_argument("--session-id", default=None)

    ctx_p = sub.add_parser("context", help="Seed & distill project context from old sessions/chatboxes")
    ctx_p.add_argument("--from", dest="sources", action="append", required=True, help="Source spec (opencode:latest, copilot:latest, file:..., transcript:...)")
    ctx_p.add_argument("--goal", default="")
    ctx_p.add_argument("--project-id", default=None)
    ctx_p.add_argument("--offline", action="store_true", help="Skip FreeLLMAPI distillation (extractive only)")

    sk_p = sub.add_parser("skills", help="Inspect ECC pack & select skills for a mission")
    sk_p.add_argument("--select", default=None, help="Select skills for this task description")
    sk_p.add_argument("--role", default="coder")
    sk_p.add_argument("--sync", action="store_true", help="Fast-forward pull mounted ECC git pack")

    team_p = sub.add_parser("team", help="Autonomous team project & mission commands")
    team_p.add_argument("action", choices=["list", "create", "run", "escalations"])
    team_p.add_argument("--name", default="Autonomous Project")
    team_p.add_argument("--repo", default=".")
    team_p.add_argument("--project-id", default=None)
    team_p.add_argument("--workers", type=int, default=3)

    ctr_p = sub.add_parser("center", help="Read-only unified AI Command Center snapshot")
    ctr_p.add_argument("--registry", default=None)
    ctr_p.add_argument("--markdown", action="store_true")
    ctr_p.add_argument("--check-readonly", action="store_true", default=True)

    qual_p = sub.add_parser("qualify", help="Check or run honest OpenCode qualification canary")
    qual_p.add_argument("tool", choices=["opencode"], default="opencode", nargs="?")
    qual_p.add_argument("--run", action="store_true", help="Execute live deny-by-default canary")

    sub.add_parser("mcp", help="Run stdio MCP server (for Antigravity, Claude, Cursor, Hermes)")
    sub.add_parser("setup", help="Interactive 30-second setup wizard")

    bridge_p = sub.add_parser("bridge", help="WSL <-> Windows bridge: diagnose, translate paths, run one command per side")
    bridge_sub = bridge_p.add_subparsers(dest="bridge_action")

    doc_p = bridge_sub.add_parser("doctor", help="Diagnose interop, path translation, binaries, ports and quoting hazards")
    doc_p.add_argument("--json", action="store_true", dest="as_json", help="Print rows as JSON")
    doc_p.add_argument("--distro", default=None, help="WSL distro name (default: detected or configured)")
    doc_p.add_argument("--binary", action="append", default=None, help="Binary to check (repeatable; default: opencode, python, node, adb)")
    doc_p.add_argument("--port", action="append", default=None, help="host:port or label=host:port to probe (repeatable)")
    doc_p.add_argument("--cmd", action="append", default=None, help="Command line to check for quoting/line-ending hazards (repeatable)")

    path_p = bridge_sub.add_parser("path", help="Convert a path between Windows and Linux forms")
    path_p.add_argument("path")
    path_p.add_argument("--to", choices=["windows", "linux"], default=None, help="Target form (default: auto-detect)")
    path_p.add_argument("--distro", default=None, help="WSL distro name for UNC paths")

    exec_p = bridge_sub.add_parser("exec", help="Run one command on the Windows or Linux side")
    exec_p.add_argument("--side", choices=["windows", "linux"], required=True)
    exec_p.add_argument("--cwd", default=None, help="Working directory (translated for the chosen side)")
    exec_p.add_argument("--distro", default=None, help="WSL distro name when crossing from Windows")
    exec_p.add_argument("--timeout", type=_positive_float, default=None)
    exec_p.add_argument("cmd", nargs=argparse.REMAINDER, help="Command and arguments (use -- before it)")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cmd = args.command or "ui"

    if cmd == "ui":
        port = getattr(args, "port", 7878)
        open_browser = not getattr(args, "no_browser", False)
        if open_browser:
            threading.Timer(0.8, webbrowser.open, args=(f"http://127.0.0.1:{port}",)).start()
        return dashboard.run_server(port=port)

    if cmd == "app":
        port = getattr(args, "port", 7878)
        threading.Timer(0.8, _open_standalone_app_window, args=(f"http://127.0.0.1:{port}",)).start()
        return dashboard.run_server(port=port)

    if cmd == "health":
        rep = router.check_all_health()
        print(json.dumps(rep, indent=2, ensure_ascii=False))
        return 0 if any(v.get("status") == "healthy" for v in rep.values()) else 1

    if cmd == "status":
        print(json.dumps(router.get_fleet_status(events_limit=args.limit), indent=2, ensure_ascii=False))
        return 0

    if cmd == "catalog":
        res = router.refresh_model_catalog() if args.refresh else {
            "ok": True,
            "catalog": router.get_store().list_catalog(engine=args.engine),
            "brain_profiles": router.get_brain_profiles(),
            "task_profiles": router.get_task_routing_profiles(),
        }
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if cmd == "ask":
        prompt_text = " ".join(args.prompt)
        res = router.dispatch_ask(
            prompt=prompt_text,
            engine=args.engine,
            model=args.model,
            workdir=args.workdir,
            agentic=args.agentic,
            failover=not args.no_failover,
            allow_cross_engine_failover=(args.engine == "auto"),
            no_freellmapi=args.no_freellmapi,
            timeout=args.timeout,
            task=args.task,
        )
        if args.as_json:
            print(json.dumps(res, indent=2, ensure_ascii=False))
        elif res.get("ok"):
            print(res.get("text", ""))
            print(f"\n[{res.get('engine')} / {res.get('model')} · {res.get('elapsed_s')}s]", file=sys.stderr)
        else:
            print(json.dumps(res, indent=2, ensure_ascii=False), file=sys.stderr)
        return 0 if res.get("ok") else 1

    if cmd == "watch":
        try:
            return watch.render_watch(once=args.once, interval=args.interval)
        except KeyboardInterrupt:
            return 0

    if cmd == "sessions":
        print(json.dumps(router.list_sessions(engine=args.engine, limit=args.limit, session_id=args.session_id), indent=2, ensure_ascii=False))
        return 0

    if cmd == "context":
        res = context_seeder.seed_project_context(
            sources=args.sources,
            goal=args.goal,
            project_id=args.project_id,
            use_freellmapi=not args.offline,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res.get("ok") else 1

    if cmd == "skills":
        if args.sync:
            res = skills.sync_ecc_pack()
            print(json.dumps(res, indent=2, ensure_ascii=False))
            return 0 if res.get("ok") else 1
        reg = skills.SkillPackRegistry()
        out = reg.select_bundle_for_mission(title=args.select, prompt=args.select, role=args.role) if args.select else reg.summary()
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    if cmd == "team":
        if args.action == "create":
            res = team.create_project(name=args.name, repo_path=args.repo)
        elif args.action == "run":
            if not args.project_id:
                print("Missing --project-id", file=sys.stderr)
                return 2
            res = team.run_project(args.project_id, max_workers=args.workers)
        elif args.action == "escalations":
            res = {"ok": True, "escalations": router.get_store().list_escalations("open")}
        else:
            res = {"ok": True, "projects": router.get_store().list_projects()}
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res.get("ok", True) else 1

    if cmd == "center":
        snap = command_center.get_command_center_snapshot(registry_path=args.registry, check_readonly=args.check_readonly)
        if args.markdown:
            print(command_center.render_markdown_snapshot(snap))
        else:
            print(json.dumps(snap, indent=2, ensure_ascii=False))
        return 0 if snap.get("ok") else 1

    if cmd == "qualify":
        res = sandbox.run_opencode_canary() if args.run else sandbox.check_opencode_qualification()
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res.get("qualified") else 1

    if cmd == "mcp":
        return mcp_server.serve_stdio()

    if cmd == "bridge":
        return _run_bridge(args)

    if cmd == "setup":
        return _run_setup()

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
