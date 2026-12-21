#!/usr/bin/env python3
"""HarnessXGate v2 Unified Core Router — zero-dependency multi-engine AI dispatcher.

Engines unified behind one engine (zero hardcoded personal paths):
  1. OpenCode CLI (native on PATH or WSL daemon) — free `opencode/*` models rated by task
  2. GitHub Copilot CLI (`copilot`, with Windows `npm-loader.js` bypass) — auto-model + agentic
  3. FreeLLMAPI / OpenAI-compatible router (`FREELLMAPI_URL`, default http://127.0.0.1:31415)
  4. DeepAI Code (dynamic port / `T3CODE_PORT` HTTP-SSE + `pi` CLI agentic)
  5. Ollama local models (`OLLAMA_HOST`, default http://127.0.0.1:11434) — 100% offline & free

Capabilities:
  - SQLite WAL runtime store (`fleet.db`) + legacy JSON state & event-log mirror
  - Live dynamic model catalog discovery + per-(engine, model) rate-limit cooldowns
  - Task auto-classification (`quick`, `code`, `deep`, `review`) & per-engine task ladders
  - Dual-Brain Tier-1 profile routing (`neon`, `sonnet_med`) for host-driven or headless flows
  - Detailed session/turn inspection across OpenCode, Copilot CLI, and DeepAI Code

SECURITY:
  - Reads API keys and local service passwords strictly in memory from env vars or `0600` config.
  - Never logs, prints, or serializes raw API keys, Bearer tokens, or Basic passwords.
  - Explicit `--engine` never silently falls over to an unrequested cloud engine.
  - `--no-freellmapi` hard-blocks FreeLLMAPI and `freellmapi/*` routes.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import pathlib
import platform
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any

from harnessxgate import wsl_bridge
from harnessxgate.routing_profiles import describe_profiles, routes_for_engine
from harnessxgate.store import FleetStore

# ---------------------------------------------------------------------------
# Portable Paths & Runtime Store
# ---------------------------------------------------------------------------

HOME_DIR = pathlib.Path(os.environ.get("HARNESSXGATE_HOME") or (pathlib.Path.home() / ".harnessxgate"))
STATE_PATH = HOME_DIR / "fleet_state.json"
EVENTS_LOG_PATH = HOME_DIR / "fleet_events.log"
CONFIG_PATH = HOME_DIR / "config.json"
EVENTS_MAX_BYTES = 2_000_000
_STATE_LOCK = threading.RLock()
_LOCK_LOCAL = threading.local()
_STORES: dict[str, FleetStore] = {}


def get_store() -> FleetStore:
    """Return the SQLite WAL FleetStore bound to the active HOME_DIR."""
    db_path = HOME_DIR / "fleet.db"
    key = str(db_path)
    with _STATE_LOCK:
        st = _STORES.get(key)
        if st is None:
            st = FleetStore(db_path)
            _STORES[key] = st
        return st


def _env_path(name: str) -> pathlib.Path | None:
    v = os.environ.get(name, "").strip()
    return pathlib.Path(v) if v else None


def _wsl_distro() -> str:
    cfg = load_user_config()
    return (
        os.environ.get("HARNESSXGATE_WSL_DISTRO", "").strip()
        or os.environ.get("FLEET_WSL_DISTRO", "").strip()
        or str(cfg.get("wsl_distro") or "").strip()
        or "Debian"
    )


def _wsl_home() -> str:
    cfg = load_user_config()
    v = (
        os.environ.get("HARNESSXGATE_WSL_HOME", "").strip()
        or os.environ.get("FLEET_WSL_HOME", "").strip()
        or str(cfg.get("wsl_home") or "").strip()
    )
    if v:
        return v
    return str(pathlib.Path.home()) if os.name == "posix" else "/home/user"


def _wsl_unc(rel: str) -> pathlib.Path:
    """Windows UNC path for a file inside the WSL home (\\\\wsl.localhost\\<distro>\\...)."""
    distro = _wsl_distro()
    home = wsl_bridge.windows_to_linux(_wsl_home(), distro=distro)
    linux_path = home.rstrip("/") + "/" + rel.replace("\\", "/").lstrip("/")
    return pathlib.Path(wsl_bridge.linux_to_windows(linux_path, distro=distro))


@contextlib.contextmanager
def _state_file_lock():
    """Cross-process lock (flock/msvcrt) + thread RLock. Nested calls in one thread are depth-counted."""
    depth = getattr(_LOCK_LOCAL, "depth", 0)
    if depth > 0:
        _LOCK_LOCAL.depth = depth + 1
        try:
            yield
        finally:
            _LOCK_LOCAL.depth = depth
        return
    ensure_home()
    lock_path = STATE_PATH.with_suffix(".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    _LOCK_LOCAL.depth = 1
    try:
        if os.name == "nt":  # pragma: no cover
            import msvcrt

            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
        with _STATE_LOCK:
            yield
    finally:
        _LOCK_LOCAL.depth = 0
        try:
            if os.name == "nt":  # pragma: no cover
                import msvcrt

                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_UN)
        except Exception:
            pass
        os.close(fd)


def _unique_tmp(path: pathlib.Path) -> pathlib.Path:
    return path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")


def _preview(text: str, limit: int = 100) -> str:
    """Persisted preview: hashed by default; plain excerpt only with HARNESSXGATE_PERSIST_PREVIEW=1."""
    norm = " ".join(str(text).strip().split())
    if os.environ.get("HARNESSXGATE_PERSIST_PREVIEW") == "1" or os.environ.get("FLEET_PERSIST_PREVIEW") == "1":
        return norm[:limit]
    digest = hashlib.sha256(norm.encode("utf-8", errors="replace")).hexdigest()[:12]
    return f"[redacted:{digest} {len(norm)} chars]"


# ---------------------------------------------------------------------------
# Task Ladders, Classifier & Dual-Brain Profiles
# ---------------------------------------------------------------------------

OPENCODE_STRONG_MODELS: list[str] = [
    "opencode/big-pickle",
    "opencode/deepseek-v4.1-flash-free",
    "opencode/nemotron-3.5-super-vl-free",
]
OPENCODE_FREE_MODELS: list[str] = [
    "opencode/deepseek-v4.1-flash-free",
    "opencode/flint-v1.1-free",
    "opencode/hy4-flash-free",
    "opencode/iceman-free",
    "opencode/mimo-v2.6-flash-free",
    "opencode/muse-ember-1.1-free",
    "opencode/nemotron-3.5-lightning-free",
    "opencode/nemotron-3.5-super-vl-free",
    "opencode/subq-savant-1.4-free",
    "opencode/tidepool-alpha-free",
]

OPENCODE_TASK_CURATED_LADDERS: dict[str, list[str]] = {
    "quick": [
        "opencode/hy4-flash-free",
        "opencode/nemotron-3.5-lightning-free",
        "opencode/mimo-v2.6-flash-free",
        "opencode/flint-v1.1-free",
        "opencode/tidepool-alpha-free",
    ],
    "code": [
        "opencode/big-pickle",
        "opencode/deepseek-v4.1-flash-free",
        "opencode/hy4-flash-free",
        "opencode/iceman-free",
        "opencode/mimo-v2.6-flash-free",
        "opencode/nemotron-3.5-super-vl-free",
        "opencode/muse-ember-1.1-free",
    ],
    "deep": [
        "opencode/deepseek-v4.1-flash-free",
        "opencode/nemotron-3.5-super-vl-free",
        "opencode/big-pickle",
        "opencode/subq-savant-1.4-free",
        "opencode/seaglass-alpha-free",
        "opencode/iceman-free",
    ],
    "review": [
        "opencode/deepseek-v4.1-flash-free",
        "opencode/big-pickle",
        "opencode/nemotron-3.5-super-vl-free",
        "opencode/subq-savant-1.4-free",
        "opencode/flint-v1.1-free",
    ],
}


def _opencode_ladder(task: str) -> list[str]:
    """Curated order first, then strong models, then every free model — no free model is ever dropped."""
    ladder = list(OPENCODE_TASK_CURATED_LADDERS.get(task, OPENCODE_TASK_CURATED_LADDERS["code"]))
    seen = set(ladder)
    for m in OPENCODE_STRONG_MODELS + OPENCODE_FREE_MODELS:
        if m not in seen:
            ladder.append(m)
            seen.add(m)
    return ladder


OPENCODE_TASK_LADDERS = {task: _opencode_ladder(task) for task in OPENCODE_TASK_CURATED_LADDERS}

COPILOT_MODEL_FALLBACKS: list[str | None] = [None, "mai-code-2-flash", "gpt-6-luna"]

DEEPAI_TASK_LADDERS: dict[str, list[str]] = {
    "quick": ["glm-5.3-flash", "deepseek-v4.1-flash", "mimo-2.6-flash", "qwen-3.8-flash", "minimax-m3.1-flash", "muse-ember"],
    "code": ["glm-5.3-flash", "deepseek-v4.1-flash", "qwen-3.8-flash", "mimo-2.6-pro", "minimax-m3.1-flash", "gpt-6-luna"],
    "deep": ["deepseek-v4.1-flash", "glm-5.3-flash", "claude-haiku-5-5", "mimo-2.6-pro", "inkling-2-mini", "glyph-cluster"],
    "review": ["deepseek-v4.1-flash", "claude-haiku-5-5", "gpt-6-luna", "mimo-2.6-pro", "glm-5.3-flash"],
}

FREELLMAPI_ATTEMPT_TIMEOUT_S = 45.0
FREELLMAPI_FAILURE_COOLDOWN_S = 60.0
FREELLMAPI_RATE_LIMIT_COOLDOWN_S = 120.0

# Fast automatic fallback: after the first attempt, each failover candidate gets a
# short per-attempt timeout (a dead or throttled model must not stall the cascade)
# and the whole dispatch can be bounded by an attempt cap. Both are env-configurable.
# The cap defaults to 0 (disabled) so the full existing ladder stays reachable;
# set HARNESSXGATE_FAST_MAX_ATTEMPTS=12 to bound a dispatch.
def _env_number(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


FAST_FALLBACK_ATTEMPT_TIMEOUT_S = _env_number("HARNESSXGATE_FAST_ATTEMPT_TIMEOUT_S", 45.0)
FAST_FALLBACK_MAX_ATTEMPTS = int(_env_number("HARNESSXGATE_FAST_MAX_ATTEMPTS", 0))

FREELLMAPI_TASK_LADDERS: dict[str, list[str]] = {
    "quick": [
        "auto:vex-turbo",
        "auto:smartnfast",
        "mistral-code",
        "laguna-xs-2.1",
        "agnes-3.0-flash",
        "auto:best-free-pool",
        "auto",
    ],
    "code": [
        "auto:vex-code-elite",
        "auto:best-free-pool",
        "qwen3.8-flash-next",
        "deepseek-v4-flash",
        "mistral-code",
        "laguna-xs-2.1",
    ],
    "deep": [
        "auto:vex-code-elite",
        "nemotron-3-ultra-550b",
        "qwen3.5-397b",
        "deepseek-v4-flash",
        "nemotron-3.5-super-vl",
        "auto:best-free-pool",
    ],
    "review": [
        "auto:vex-code-elite",
        "nemotron-3-ultra-550b",
        "qwen3.8-flash-next",
        "qwen3.5-397b",
        "deepseek-v4-flash",
        "auto:best-free-pool",
    ],
}

FREELLMAPI_TASK_MODELS: dict[str, str] = {
    "quick": "auto:smartnfast",
    "code": "auto:vex-code-elite",
    "deep": "auto:vex-code-elite",
    "review": "auto:vex-code-elite",
}

DEFAULT_BRAIN_PROFILES: dict[str, dict[str, Any]] = {
    "neon": {
        "family": "gemini",
        "role": "planner_architect",
        "engine": "auto",
        "model": None,
        "task": "deep",
        "description": "Primary Planner / Architect (host Gemini 4 Neon or headless deep ladder)",
    },
    "sonnet_med": {
        "family": "claude",
        "role": "advisor_reviewer",
        "engine": "copilot",
        "model": "claude-sonnet-4.5",
        "task": "review",
        "description": "Cross-family Advisor / Tier-1 Reviewer (Claude Sonnet Medium via host or Copilot/API)",
    },
}

_REVIEW_RE = re.compile(
    r"\b(code review|pr review|review this|review the|audit|security audit|find bugs|vulnerabilit|regression|rls check|critique|diff review)\b",
    re.IGNORECASE,
)
_DEEP_RE = re.compile(
    r"\b(architect|architecture|system design|trade-?off|root cause|rfc|migration plan|refactor plan|deep dive|benchmark analysis|postmortem|invariants|multi-step plan|prove)\b",
    re.IGNORECASE,
)
_CODE_RE = re.compile(
    r"(```|\.(ts|tsx|js|jsx|py|sql|css|html|json|yaml|yml|rs|go|cs|java|cpp|sh|ps1)\b|"
    r"\b(function|class|component|typescript|javascript|python|react|supabase|sql|vitest|pytest|regex|endpoint|handler|hook|refactor|implement|fix|debug|bug|error|exception|traceback|stack trace|unit test|type guard|interface|schema|query|script)\b)",
    re.IGNORECASE,
)
_QUICK_HINT_RE = re.compile(
    r"\b(reply with only|tldr|tl;dr|one line|one-liner|in one sentence|briefly|quick question|what is|define|ping|pong|translate)\b",
    re.IGNORECASE,
)


def classify_task(prompt: str, *, agentic: bool = False) -> str:
    """Automatically choose quick / code / deep / review from prompt complexity & intent."""
    text = prompt.strip()
    if _REVIEW_RE.search(text):
        return "review"
    if _DEEP_RE.search(text) or len(text) >= 1400:
        return "deep"
    if agentic or _CODE_RE.search(text):
        return "code"
    if len(text) <= 280 or _QUICK_HINT_RE.search(text):
        return "quick"
    return "code"


def get_brain_profiles() -> dict[str, dict[str, Any]]:
    """Return configured Tier-1 Brain profiles (defaults merged with user config & env)."""
    profiles = {k: dict(v) for k, v in DEFAULT_BRAIN_PROFILES.items()}
    cfg = load_user_config()
    custom = cfg.get("brain_profiles")
    if isinstance(custom, dict):
        for name, spec in custom.items():
            if isinstance(spec, dict):
                base = dict(profiles.get(name, {}))
                base.update(spec)
                profiles[name] = base
    for key, env_var in (("neon", "HARNESSXGATE_BRAIN_PRIMARY"), ("sonnet_med", "HARNESSXGATE_BRAIN_ADVISOR")):
        raw = os.environ.get(env_var, "").strip()
        if raw:
            if ":" in raw:
                eng, mod = raw.split(":", 1)
                profiles[key]["engine"] = eng.strip()
                profiles[key]["model"] = mod.strip() or None
            else:
                profiles[key]["model"] = raw
    return profiles


def get_task_routing_profiles() -> dict[str, Any]:
    """Return the data-driven, free-only task routing profiles (preferred + built-in free tail)."""
    return describe_profiles()


# ---------------------------------------------------------------------------
# Config, Env & HTTP Helpers
# ---------------------------------------------------------------------------

def ensure_home() -> pathlib.Path:
    HOME_DIR.mkdir(parents=True, exist_ok=True)
    return HOME_DIR


def load_user_config() -> dict[str, Any]:
    if not CONFIG_PATH.exists():
        return {}
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8", errors="replace"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_user_config(cfg: dict[str, Any]) -> pathlib.Path:
    ensure_home()
    tmp = _unique_tmp(CONFIG_PATH)
    tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    tmp.replace(CONFIG_PATH)
    try:
        os.chmod(CONFIG_PATH, 0o600)
    except OSError:
        pass
    return CONFIG_PATH


def _http_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _tcp_alive(host: str, port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _http_json(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    payload: dict[str, Any] | None = None,
    timeout: float = 10.0,
) -> tuple[int, Any]:
    opener = _http_opener()
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    resp = opener.open(req, timeout=timeout)
    raw = resp.read(5_242_881).decode("utf-8", errors="replace")
    return resp.status, json.loads(raw) if raw.strip() else {}


def _read_env_files() -> dict[str, str]:
    """Read optional key=value env files without ever exposing values to logs."""
    hermes_env = _env_path("FLEET_HERMES_ENV") or (pathlib.Path.home() / "AppData" / "Local" / "hermes" / ".env")
    candidates = [
        HOME_DIR / ".env",
        hermes_env,
        pathlib.Path.home() / ".config" / "harnessxgate" / ".env",
    ]
    allowed = {"FREELLMAPI_API_KEY", "HERMES_CUSTOM_1_API_KEY", "HARNESSXGATE_API_KEY", "DEEPAI_BEARER_TOKEN"}
    found: dict[str, str] = {}
    for p in candidates:
        if not p.exists() or not p.is_file():
            continue
        try:
            for raw_line in p.read_text(encoding="utf-8", errors="replace").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k in allowed and v and k not in found:
                    found[k] = v
        except Exception:
            continue
    return found


def _get_freellmapi_url() -> str:
    cfg = load_user_config()
    return str(
        os.environ.get("FREELLMAPI_URL")
        or cfg.get("freellmapi_url")
        or "http://127.0.0.1:31415"
    ).rstrip("/")


def _get_freellmapi_key() -> str | None:
    cfg = load_user_config()
    if cfg.get("freellmapi_api_key"):
        return str(cfg["freellmapi_api_key"]).strip() or None
    keys = _read_env_files()
    for env_name in ("FREELLMAPI_API_KEY", "HARNESSXGATE_API_KEY", "HERMES_CUSTOM_1_API_KEY"):
        if keys.get(env_name):
            return keys[env_name]
    for env_name in ("FREELLMAPI_API_KEY", "HARNESSXGATE_API_KEY", "HERMES_CUSTOM_1_API_KEY"):
        val = os.environ.get(env_name, "").strip()
        if val:
            return val
    # Deliberately NO OPENAI_API_KEY fallback.
    return None


def _get_ollama_url() -> str:
    cfg = load_user_config()
    return str(
        os.environ.get("OLLAMA_HOST")
        or cfg.get("ollama_url")
        or "http://127.0.0.1:11434"
    ).rstrip("/")


def _win_to_wsl_path(path_str: str) -> str:
    """Translate a Windows path (drive or WSL UNC) to its Linux/WSL form."""
    return wsl_bridge.windows_to_linux(path_str)


def _resolve_copilot_bin() -> str | None:
    found = shutil.which("copilot")
    if found:
        return found
    home = pathlib.Path.home()
    candidates = [
        home / "AppData" / "Local" / "Programs" / "Microsoft VS Code" / "bin" / "copilot-shim" / "copilot.exe",
        home / "AppData" / "Roaming" / "npm" / "copilot.cmd",
        home / ".local" / "bin" / "copilot",
    ]
    for p in candidates:
        if p.exists():
            return str(p)
    return None


def _resolve_copilot_cmd() -> list[str] | None:
    """Resolve Copilot CLI command, bypassing Windows .cmd wrappers via node npm-loader.js when present."""
    npm_loader = pathlib.Path.home() / "AppData" / "Roaming" / "npm" / "node_modules" / "@github" / "copilot" / "npm-loader.js"
    node_bin = shutil.which("node")
    if node_bin and npm_loader.exists():
        return [node_bin, str(npm_loader)]
    bin_path = _resolve_copilot_bin()
    return [bin_path] if bin_path else None


def _detect_wsl_opencode() -> tuple[str | None, str | None, str | None]:
    if platform.system() != "Windows" or not shutil.which("wsl"):
        return None, None, None
    cfg = load_user_config()
    distro = str(os.environ.get("HARNESSXGATE_WSL_DISTRO") or os.environ.get("FLEET_WSL_DISTRO") or cfg.get("wsl_distro") or "").strip()
    distros = [distro] if distro else ["Debian", "Ubuntu"]
    # Prefer native Linux `$HOME/.opencode/bin/opencode` over Windows `/mnt/c/...` npm shims exposed via WSL PATH interop.
    probe_sh = 'if [ -x "$HOME/.opencode/bin/opencode" ]; then echo "$HOME/.opencode/bin/opencode"; else command -v opencode | grep -v "^/mnt/"; fi'
    for d in distros:
        try:
            proc = subprocess.run(
                ["wsl", "-d", d, "--", "sh", "-lc", probe_sh],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=5.0,
            )
            bin_path = (proc.stdout or "").strip().splitlines()
            if proc.returncode == 0 and bin_path and bin_path[0].startswith("/"):
                oc_bin = bin_path[0].strip()
                svc = subprocess.run(
                    ["wsl", "-d", d, "--", oc_bin, "service", "status"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=5.0,
                )
                url = (svc.stdout or "").strip().splitlines()
                svc_url = url[0].strip() if svc.returncode == 0 and url and url[0].startswith("http") else None
                return d, oc_bin, svc_url
        except Exception:
            continue
    return None, None, None


def _resolve_opencode_runtime() -> dict[str, Any]:
    cfg = load_user_config()
    url_override = str(os.environ.get("OPENCODE_URL") or cfg.get("opencode_url") or "").strip()
    native = os.environ.get("OPENCODE_BIN", "").strip() or shutil.which("opencode")
    if not native:
        local_bin = pathlib.Path.home() / ".opencode" / "bin" / ("opencode.exe" if platform.system() == "Windows" else "opencode")
        if local_bin.exists():
            native = str(local_bin)

    if platform.system() == "Windows":
        distro, wsl_bin, wsl_url = _detect_wsl_opencode()
        # Prefer WSL native Linux binary (v2.x+) whenever installed, even if daemon needs starting.
        if distro and wsl_bin:
            return {"mode": "wsl", "distro": distro, "bin": wsl_bin, "url": url_override or wsl_url or "http://127.0.0.1:49374"}
        if native:
            return {"mode": "native", "bin": native, "url": url_override or "http://127.0.0.1:49374"}
        return {"mode": "none", "bin": None, "url": None}

    if native:
        return {"mode": "native", "bin": native, "url": url_override or "http://127.0.0.1:49374"}
    return {"mode": "none", "bin": None, "url": None}


def start_opencode_service() -> dict[str, Any]:
    """Start the local OpenCode background service (WSL or native)."""
    rt = _resolve_opencode_runtime()
    if rt["mode"] == "none" or not rt["bin"]:
        return {"ok": False, "error": "OpenCode CLI not installed"}
    cmd = (
        ["wsl", "-d", rt["distro"], "--", rt["bin"], "service", "start"]
        if rt["mode"] == "wsl"
        else [rt["bin"], "service", "start"]
    )
    try:
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15.0)
        out = (proc.stdout or proc.stderr or "").strip()
        return {"ok": proc.returncode == 0, "mode": rt["mode"], "output": out[:300], "health": check_opencode_health()}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _resolve_deepai_cli() -> str | None:
    home = pathlib.Path.home()
    for cand in (
        home / ".deepai-code" / "bin" / ("deepai.cmd" if platform.system() == "Windows" else "deepai"),
        shutil.which("deepai"),
    ):
        if cand and pathlib.Path(str(cand)).exists():
            return str(cand)
    return None


def start_deepai_server(port: int | None = None) -> dict[str, Any]:
    """Launch the headless DeepAI Code server if installed and not already reachable."""
    cli = _resolve_deepai_cli()
    if not cli:
        return {"ok": False, "error": "DeepAI Code CLI (`~/.deepai-code/bin/deepai.cmd`) not found"}
    if port is None:
        try:
            port = int(_probe_deepai_configs()[0]["base_url"].rsplit(":", 1)[-1])
        except Exception:
            port = 6299
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        subprocess.Popen(
            [cli, "start", "--port", str(port), "--no-browser", "--mode", "desktop"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )
        time.sleep(3.5)
        return {"ok": True, "cli": cli, "health": check_deepai_health()}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _get_opencode_service_auth(rt: dict[str, Any]) -> str | None:
    candidates: list[pathlib.Path] = [
        p
        for p in [
            _env_path("OPENCODE_SERVICE_JSON"),
            pathlib.Path.home() / ".config" / "opencode" / "service.json",
            pathlib.Path(_wsl_home()) / ".config/opencode/service.json",
            _wsl_unc(".config\\opencode\\service.json") if platform.system() == "Windows" else None,
        ]
        if p is not None
    ]
    if rt.get("mode") == "wsl" and rt.get("distro"):
        try:
            proc = subprocess.run(
                ["wsl", "-d", rt["distro"], "--", "sh", "-lc", 'cat "$HOME/.config/opencode/service.json" 2>/dev/null'],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=3.0,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                pwd = str(json.loads(proc.stdout).get("password", "")).strip()
                if pwd:
                    return "Basic " + base64.b64encode(f"opencode:{pwd}".encode("utf-8")).decode("ascii")
        except Exception:
            pass
    for p in candidates:
        if not p.exists():
            continue
        try:
            pwd = str(json.loads(p.read_text(encoding="utf-8", errors="replace")).get("password", "")).strip()
            if pwd:
                return "Basic " + base64.b64encode(f"opencode:{pwd}".encode("utf-8")).decode("ascii")
        except Exception:
            continue
    return None


# ---------------------------------------------------------------------------
# DeepAI Discovery & Transport Probing (ported from fleet-router)
# ---------------------------------------------------------------------------

def _deepai_models_candidates() -> list[pathlib.Path]:
    home = pathlib.Path.home()
    wsl_h = _wsl_home()
    cands = [
        _env_path("DEEPAI_MODELS_JSON"),
        home / ".deepai-code" / "userdata" / "deepai" / "pi" / "deepai" / "models.json",
        pathlib.Path(wsl_h) / ".deepai-code/userdata/deepai/pi/deepai/models.json",
        pathlib.Path(wsl_h) / ".config/deepai-pi/models.json",
    ]
    if platform.system() == "Windows":
        cands.append(_wsl_unc(".config\\deepai-pi\\models.json"))
    return [p for p in cands if p is not None]


def _probe_deepai_transport(opener: urllib.request.OpenerDirector, base_url: str, api_key: str) -> tuple[bool, bool, str]:
    try:
        req = urllib.request.Request(f"{base_url}/", method="GET")
        resp = opener.open(req, timeout=1.5)
        return True, True, f"HTTP {resp.status}"
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        reachable = "deepai_connection_error" in body or exc.code in {400, 401, 403, 404}
        if not reachable:
            return False, False, f"HTTP {exc.code}"
    except Exception as exc:
        return False, False, str(exc)

    try:
        sid = str(uuid.uuid4())
        req = urllib.request.Request(
            f"{base_url}/chat/completions",
            data=json.dumps({"model": "glm-5.3-flash", "stream": False, "messages": []}).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "session_id": sid,
                "x-client-request-id": sid,
                "x-session-affinity": sid,
            },
            method="POST",
        )
        resp = opener.open(req, timeout=2.0)
        return True, True, f"POST HTTP {resp.status}"
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        if exc.code in {401, 403} or "transport authentication" in body.lower():
            return True, False, f"POST HTTP {exc.code} (transport auth required)"
        return True, True, f"POST HTTP {exc.code}"
    except Exception as exc:
        return True, False, f"POST error: {exc}"


def _probe_deepai_configs() -> list[dict[str, Any]]:
    configs: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    env_keys = _read_env_files()
    for path in _deepai_models_candidates():
        key = str(path)
        if key in seen_paths or not path.exists():
            continue
        seen_paths.add(key)
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except Exception as exc:
            configs.append({"path": key, "error": type(exc).__name__})
            continue
        if not isinstance(data, dict):
            configs.append({"path": key, "error": "MalformedModelsJson"})
            continue
        prov_raw = data.get("providers", {})
        prov = prov_raw.get("deepai", {}) if isinstance(prov_raw, dict) else {}
        if not isinstance(prov, dict):
            prov = {}
        base_url = str(prov.get("baseUrl", "")).rstrip("/")
        api_key = env_keys.get("DEEPAI_BEARER_TOKEN") or os.environ.get("DEEPAI_BEARER_TOKEN", "").strip() or str(prov.get("apiKey", ""))
        raw_models = [m for m in prov.get("models", []) if isinstance(m, dict) and m.get("id")]
        models = [m["id"] for m in raw_models]

        def _safe_int(v: object) -> int:
            try:
                return int(float(str(v).strip() or "0"))
            except (TypeError, ValueError):
                return 0

        theos_map = {m["id"]: _safe_int(m.get("theosPerRequest", "0")) for m in raw_models}
        configs.append({
            "path": key,
            "base_url": base_url,
            "has_key": bool(api_key),
            "models": models,
            "theos": theos_map,
            "_api_key": api_key,
        })
    t3_port = os.environ.get("T3CODE_PORT", "").strip()
    if configs and t3_port:
        pinned = dict(configs[0])
        pinned["path"] = f"T3CODE_PORT:{t3_port}"
        pinned["base_url"] = f"http://127.0.0.1:{t3_port}"
        if pinned["base_url"] not in {c.get("base_url") for c in configs}:
            configs.insert(0, pinned)
    return configs


def _select_live_deepai() -> dict[str, Any] | None:
    opener = _http_opener()
    configs = _probe_deepai_configs()
    fallback_reachable: dict[str, Any] | None = None
    for cfg in configs:
        base_url = cfg.get("base_url")
        api_key = cfg.get("_api_key")
        if not base_url or not api_key:
            continue
        reachable, authed, detail = _probe_deepai_transport(opener, base_url, api_key)
        cfg["reachable"] = reachable
        cfg["transport_authed"] = authed
        cfg["probe_status"] = detail
        if reachable and authed:
            return cfg
        if reachable and fallback_reachable is None:
            fallback_reachable = cfg
    return fallback_reachable or (configs[0] if configs else None)


# ---------------------------------------------------------------------------
# Live State Registry (SQLite WAL + JSON/Log Compatibility Mirror)
# ---------------------------------------------------------------------------

def _emit_event(msg: str) -> None:
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    try:
        get_store().append_event(line)
    except Exception:
        pass
    try:
        with _state_file_lock():
            try:
                if EVENTS_LOG_PATH.exists() and EVENTS_LOG_PATH.stat().st_size > EVENTS_MAX_BYTES:
                    EVENTS_LOG_PATH.replace(EVENTS_LOG_PATH.with_suffix(".log.1"))
            except OSError:
                pass
            EVENTS_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            with EVENTS_LOG_PATH.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
    except Exception:
        pass
    try:
        sys.stderr.write(line + "\n")
        sys.stderr.flush()
    except Exception:
        pass


def _mirror_state_json() -> None:
    """Keep legacy fleet_state.json in sync with SQLite WAL store for backward compatibility."""
    try:
        st = get_store().get_status(events_limit=0, recent_limit=30, ttl_s=_stale_ttl_s())
        active_map = {str(r["run_id"]): r for r in st.get("active_runs", [])}
        payload = {
            "active_count": st["active_count"],
            "by_engine": st["by_engine"],
            "active": active_map,
            "recent": st["recent_runs"],
        }
        with _state_file_lock():
            STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = _unique_tmp(STATE_PATH)
            tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(STATE_PATH)
    except Exception:
        pass


def _safe_ts(value: Any, fallback: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return fallback


def _stale_ttl_s() -> float:
    raw = os.environ.get("HARNESSXGATE_STALE_TTL_S") or os.environ.get("FLEET_STALE_TTL_S") or "900"
    try:
        return max(60.0, float(raw))
    except ValueError:
        return 900.0


def _update_run_state(run_id: str, entry: dict[str, Any] | None, *, finish: dict[str, Any] | None = None) -> None:
    store = get_store()
    store.reap_stale_runs(_stale_ttl_s())
    if entry is not None:
        store.upsert_active_run(run_id, entry)
    if finish is not None:
        store.finish_run(run_id, finish)
    _mirror_state_json()


def get_fleet_status(events_limit: int = 30) -> dict[str, Any]:
    """Return live status as a pure read.

    The legacy fleet_state.json mirror is a transition snapshot written by
    _update_run_state, not a read cache: polling it (the dashboard does every
    few seconds) must not mutate run state or take a write lock.
    """
    st = get_store().get_status(events_limit=events_limit, recent_limit=20, ttl_s=_stale_ttl_s())
    if not st["recent_events"] and EVENTS_LOG_PATH.exists():
        try:
            st["recent_events"] = EVENTS_LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()[-events_limit:]
        except OSError:
            pass
    return st


def clear_events() -> None:
    get_store().clear_events()
    with _state_file_lock():
        EVENTS_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        EVENTS_LOG_PATH.write_text("", encoding="utf-8")


# ---------------------------------------------------------------------------
# Engine Health Checks & Live Dynamic Model Catalog
# ---------------------------------------------------------------------------

def check_opencode_health() -> dict[str, Any]:
    rt = _resolve_opencode_runtime()
    result: dict[str, Any] = {
        "engine": "opencode",
        "status": "not_installed",
        "mode": rt["mode"],
        "base_url": rt["url"],
        "version": None,
        "model_count": 0,
        "setup_hint": "Install free OpenCode CLI: curl -fsSL https://opencode.ai/install | bash",
    }
    if rt["mode"] == "none" or not rt["bin"]:
        return result

    try:
        cmd = (
            ["wsl", "-d", rt["distro"], "--", rt["bin"], "--version"]
            if rt["mode"] == "wsl"
            else [rt["bin"], "--version"]
        )
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=6.0)
        ver = (proc.stdout or proc.stderr or "").strip().splitlines()
        result["version"] = ver[0].strip() if ver else None
        result["status"] = "healthy" if proc.returncode == 0 else "down"
        result["configured_ladder_count"] = sum(len(v) for v in OPENCODE_TASK_LADDERS.values())
        if proc.returncode == 0:
            try:
                mcmd = (
                    ["wsl", "-d", rt["distro"], "--", rt["bin"], "models"]
                    if rt["mode"] == "wsl"
                    else [rt["bin"], "models"]
                )
                mproc = subprocess.run(mcmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=6.0)
                if mproc.returncode == 0:
                    live_m = [ln.strip().split()[0] for ln in mproc.stdout.splitlines() if ln.strip().startswith("opencode/")]
                    result["models"] = live_m
                    result["model_count"] = len(live_m)
            except Exception:
                pass
    except Exception as exc:
        result["status"] = "down"
        result["error"] = str(exc)
        return result

    auth_hdr = _get_opencode_service_auth(rt)
    if auth_hdr and rt.get("url"):
        try:
            st, data = _http_json(
                f"{rt['url']}/api/provider",
                headers={"Authorization": auth_hdr, "Accept": "application/json"},
                timeout=3.0,
            )
            if st == 200 and isinstance(data, dict):
                provs = data.get("data", data)
                if isinstance(provs, list):
                    result["providers"] = [p.get("id") for p in provs if isinstance(p, dict) and p.get("id")]
        except Exception:
            pass
    return result


def check_copilot_health() -> dict[str, Any]:
    bin_path = _resolve_copilot_bin()
    cfg_path = pathlib.Path.home() / ".copilot" / "config.json"
    db_path = pathlib.Path.home() / ".copilot" / "session-store.db"
    result: dict[str, Any] = {
        "engine": "copilot",
        "status": "not_installed",
        "binary": bin_path,
        "version": None,
        "auth_configured": False,
        "model_count": 0,
        "setup_hint": "Install GitHub Copilot CLI & run: copilot login",
    }
    if not bin_path:
        return result
    if cfg_path.exists():
        try:
            raw = cfg_path.read_text(encoding="utf-8", errors="replace")
            lines = [ln for ln in raw.splitlines() if not ln.lstrip().startswith("//")]
            parsed = json.loads("\n".join(lines))
            users: Any = None
            if isinstance(parsed, dict):
                users = parsed.get("loggedInUsers") or parsed.get("logged_in_users") or parsed.get("users")
                if parsed.get("lastLoggedInUser") and not users:
                    users = [parsed.get("lastLoggedInUser")]
            result["auth_configured"] = bool(users) if users is not None else ("loggedInUsers" in raw and "login" in raw)
        except Exception:
            pass
    try:
        proc = subprocess.run([bin_path, "--version"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=6.0)
        ver = (proc.stdout or proc.stderr or "").strip().splitlines()
        result["version"] = ver[0].strip() if ver else None
        if proc.returncode == 0:
            result["status"] = "healthy" if result["auth_configured"] else "auth_required"
            if not result["auth_configured"]:
                result["error"] = "Run `copilot login` to authenticate"
        else:
            result["status"] = "down"
    except Exception as exc:
        result["status"] = "down"
        result["error"] = str(exc)

    if db_path.exists():
        try:
            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            try:
                seen_models = [
                    r[0]
                    for r in con.execute(
                        "SELECT DISTINCT model FROM assistant_usage_events WHERE model IS NOT NULL"
                    ).fetchall()
                ]
            finally:
                con.close()
            result["observed_models"] = seen_models
            result["model_count"] = len(seen_models)
        except Exception:
            pass
    return result


def check_freellmapi_health() -> dict[str, Any]:
    base_url = _get_freellmapi_url()
    key = _get_freellmapi_key()
    result: dict[str, Any] = {
        "engine": "freellmapi",
        "base_url": base_url,
        "status": "down",
        "key_configured": bool(key),
        "model_count": 0,
        "models": [],
        "setup_hint": "Set FREELLMAPI_URL + FREELLMAPI_API_KEY via `hxg setup` (works with FreeLLMAPI, OpenRouter, Groq, etc.)",
    }
    try:
        st, livez = _http_json(f"{base_url}/livez", timeout=2.5)
        if st == 200:
            result["livez"] = livez
            result["status"] = "healthy"
    except Exception:
        pass
    if key:
        try:
            st, models = _http_json(
                f"{base_url}/v1/models",
                headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
                timeout=4.0,
            )
            if st == 200 and isinstance(models, dict):
                rows = [m.get("id") for m in models.get("data", []) if isinstance(m, dict) and m.get("id")]
                result["models"] = rows
                result["model_count"] = len(rows)
                result["status"] = "healthy"
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                result["status"] = "auth_required"
                result["error"] = f"API key rejected (HTTP {exc.code}) — update via `hxg setup`"
            elif result["status"] != "healthy":
                result["error"] = str(exc)
        except Exception as exc:
            if result["status"] != "healthy":
                result["error"] = str(exc)
    elif result["status"] == "healthy":
        result["status"] = "auth_required"
        result["error"] = "Missing FREELLMAPI_API_KEY (run `hxg setup`)"
    return result


def check_deepai_health() -> dict[str, Any]:
    configs = _probe_deepai_configs()
    opener = _http_opener()
    endpoints: list[dict[str, Any]] = []
    active: dict[str, Any] | None = None
    auth_blocked: dict[str, Any] | None = None
    for cfg in configs:
        base_url = cfg.get("base_url", "")
        reachable = False
        transport_authed = False
        probe_detail = ""
        if base_url and cfg.get("_api_key"):
            reachable, transport_authed, probe_detail = _probe_deepai_transport(opener, base_url, cfg["_api_key"])
        entry = {
            "config_path": cfg.get("path"),
            "base_url": base_url,
            "reachable": reachable,
            "transport_authed": transport_authed,
            "probe": probe_detail,
            "key_configured": cfg.get("has_key", False),
            "model_count": len(cfg.get("models", [])),
        }
        endpoints.append(entry)
        if reachable and cfg.get("has_key"):
            if transport_authed and active is None:
                active = {"entry": entry, "models": cfg.get("models", []), "theos": cfg.get("theos", {})}
            elif not transport_authed and auth_blocked is None:
                auth_blocked = {"entry": entry, "models": cfg.get("models", []), "theos": cfg.get("theos", {})}
    chosen = active or auth_blocked
    theos_map = chosen["theos"] if chosen else {}
    status = "healthy" if active else ("auth_required" if auth_blocked else "not_installed" if not configs else "down")
    cli_bin = _resolve_deepai_cli()
    cli_ver: str | None = None
    if cli_bin:
        try:
            vp = subprocess.run([cli_bin, "--version"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5.0)
            lines = (vp.stdout or vp.stderr or "").strip().splitlines()
            if vp.returncode == 0 and lines:
                cli_ver = lines[0].strip()
        except Exception:
            pass
    return {
        "engine": "deepai",
        "status": status,
        "version": cli_ver,
        "cli": cli_bin,
        "base_url": chosen["entry"]["base_url"] if chosen else None,
        "model_count": chosen["entry"]["model_count"] if chosen else (len(configs[0].get("models", [])) if configs else 0),
        "zero_theos_models": [m for m, cost in theos_map.items() if cost == 0],
        "paid_theos_models": {m: cost for m, cost in theos_map.items() if cost > 0},
        "models": chosen["models"] if chosen else (configs[0].get("models", []) if configs else []),
        "discovered_configs": endpoints,
        "setup_hint": (
            "DeepAI proxy reachable but needs account login in DeepAI Code Desktop."
            if status == "auth_required"
            else "Start DeepAI Code Desktop (or click Start DeepAI Server in HarnessXGate)."
        ),
    }


def check_ollama_health() -> dict[str, Any]:
    base_url = _get_ollama_url()
    result: dict[str, Any] = {
        "engine": "ollama",
        "base_url": base_url,
        "status": "down",
        "model_count": 0,
        "models": [],
        "setup_hint": "Optional 100% offline AI: install Ollama (https://ollama.com) & run `ollama pull qwen2.5-coder`",
    }
    try:
        st, data = _http_json(f"{base_url}/api/tags", timeout=2.0)
        if st == 200 and isinstance(data, dict):
            models = [m.get("name") for m in data.get("models", []) if isinstance(m, dict) and m.get("name")]
            result["models"] = models
            result["model_count"] = len(models)
            result["status"] = "healthy" if models else "down"
            if not models:
                result["error"] = "Ollama running, no models pulled yet (run `ollama pull qwen2.5-coder`)"
    except Exception:
        pass
    return result


def check_all_health() -> dict[str, Any]:
    return {
        "opencode": check_opencode_health(),
        "copilot": check_copilot_health(),
        "freellmapi": check_freellmapi_health(),
        "deepai": check_deepai_health(),
        "ollama": check_ollama_health(),
    }


def refresh_model_catalog(health: dict[str, Any] | None = None) -> dict[str, Any]:
    """Dynamically discover live models across all 5 engines and persist to SQLite WAL."""
    h = health or check_all_health()
    store = get_store()
    summary: dict[str, int] = {}

    # FreeLLMAPI
    fl_models = h.get("freellmapi", {}).get("models") or []
    if fl_models:
        store.upsert_catalog_models("freellmapi", [{"model_id": m, "live": True} for m in fl_models])
        summary["freellmapi"] = len(fl_models)

    # Ollama
    ol_models = h.get("ollama", {}).get("models") or []
    if ol_models:
        store.upsert_catalog_models("ollama", [{"model_id": m, "live": True} for m in ol_models])
        summary["ollama"] = len(ol_models)

    # DeepAI
    da_info = h.get("deepai", {})
    da_models = da_info.get("models") or []
    if da_models:
        paid = da_info.get("paid_theos_models") or {}
        store.upsert_catalog_models(
            "deepai",
            [{"model_id": m, "live": da_info.get("status") == "healthy", "meta": {"theos": paid.get(m, 0)}} for m in da_models],
        )
        summary["deepai"] = len(da_models)

    # Copilot
    cp_models = h.get("copilot", {}).get("observed_models") or []
    if cp_models:
        store.upsert_catalog_models("copilot", [{"model_id": m, "live": True} for m in cp_models])
        summary["copilot"] = len(cp_models)

    # OpenCode live probe via `opencode models` when healthy
    oc_info = h.get("opencode", {})
    if oc_info.get("status") == "healthy":
        rt = _resolve_opencode_runtime()
        discovered_oc: list[str] = []
        try:
            cmd = (
                ["wsl", "-d", rt["distro"], "--", rt["bin"], "models"]
                if rt["mode"] == "wsl"
                else [rt["bin"], "models"]
            )
            proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=6.0)
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    tok = line.strip().split()[0] if line.strip() else ""
                    if tok.startswith("opencode/"):
                        discovered_oc.append(tok)
        except Exception:
            pass
        if discovered_oc:
            store.upsert_catalog_models("opencode", [{"model_id": m, "live": True} for m in discovered_oc])
            summary["opencode"] = len(discovered_oc)

    return {
        "ok": True,
        "discovered_counts": summary,
        "catalog": store.list_catalog(),
        "brain_profiles": get_brain_profiles(),
        "task_profiles": get_task_routing_profiles(),
    }


def get_live_models(engine: str | None = None) -> list[dict[str, Any]]:
    return get_store().list_catalog(engine=engine, live_only=True)


# ---------------------------------------------------------------------------
# Engine Execution (`ask`)
# ---------------------------------------------------------------------------

def ask_opencode(
    prompt: str, model: str | None, workdir: str, timeout: float = 120.0, *, agentic: bool = False
) -> dict[str, Any]:
    rt = _resolve_opencode_runtime()
    if rt["mode"] == "none" or not rt["bin"]:
        raise RuntimeError("opencode CLI not found")
    chosen_model = model or "opencode/big-pickle"
    if chosen_model.startswith(("freellmapi/", "freemodel/")):
        raise ValueError(f"cross-engine model {chosen_model!r} cannot run on opencode")
    if "/" not in chosen_model:
        chosen_model = f"opencode/{chosen_model}"

    run_args = [rt["bin"], "run", "--model", chosen_model]
    if agentic:
        run_args.append("--auto")
    run_args += ["--format", "json", "--archived", prompt]

    if rt["mode"] == "wsl":
        workdir_wsl = _win_to_wsl_path(workdir)
        cmd = [
            "wsl", "-d", rt["distro"], "--cd", workdir_wsl, "-e",
            "timeout", "--signal=TERM", "--kill-after=5s", f"{int(timeout)}s",
            *run_args,
        ]
    else:
        cmd = run_args

    proc = subprocess.run(
        cmd,
        cwd=None if rt["mode"] == "wsl" else str(workdir),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout + 15,
    )
    text_parts: list[str] = []
    session_id: str | None = None
    tokens: dict[str, Any] = {}
    cost = 0
    errors: list[str] = []
    for raw_line in proc.stdout.splitlines():
        line = raw_line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        session_id = ev.get("sessionID") or session_id
        ev_type = ev.get("type")
        part = ev.get("part") or {}
        if ev_type == "text" and isinstance(part.get("text"), str):
            text_parts.append(part["text"])
        elif ev_type == "step_finish":
            tokens = part.get("tokens") or tokens
            cost = part.get("cost", cost)
        elif ev_type == "error":
            errors.append(json.dumps(ev.get("error") or ev))

    text = "".join(text_parts).strip()
    if proc.returncode != 0 or errors or not text:
        err = "; ".join(errors) or proc.stderr.strip() or f"exit {proc.returncode}"
        raise RuntimeError(f"opencode run failed: {err[:300]}")
    return {
        "ok": True,
        "engine": "opencode",
        "model": chosen_model,
        "session_id": session_id,
        "cost": cost,
        "tokens": tokens,
        "text": text,
    }


def ask_copilot(
    prompt: str, model: str | None, workdir: str, *, agentic: bool = False, timeout: float = 120.0
) -> dict[str, Any]:
    cmd_prefix = _resolve_copilot_cmd()
    if not cmd_prefix:
        raise RuntimeError("copilot CLI not found")
    cmd = [
        *cmd_prefix, "-p", prompt, "--output-format", "json",
        "--no-auto-update", "--no-color", "--no-ask-user", "-C", str(workdir),
    ]
    if model:
        cmd.extend(["--model", model])
    if agentic:
        cmd.append("--allow-all")
    else:
        cmd.extend(["--disable-builtin-mcps", "--no-custom-instructions"])

    proc = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout + 15,
    )
    session_id: str | None = None
    resolved_model: str | None = None
    available_models: list[str] = []
    final_texts: list[str] = []
    all_texts: list[str] = []
    usage: dict[str, Any] = {}
    accounting: dict[str, Any] = {}
    errors: list[str] = []
    for raw_line in proc.stdout.splitlines():
        line = raw_line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        ev_type = ev.get("type")
        data = ev.get("data") if isinstance(ev.get("data"), dict) else {}
        if ev_type == "session.start":
            session_id = data.get("sessionId") or session_id
        elif ev_type == "session.auto_mode_resolved":
            resolved_model = data.get("chosenModel") or resolved_model
            if isinstance(data.get("availableModels"), list):
                available_models = data["availableModels"]
        elif ev_type == "session.model_change" and not resolved_model:
            resolved_model = data.get("newModel")
        elif ev_type == "assistant.message":
            resolved_model = data.get("model") or resolved_model
            content = data.get("content")
            if isinstance(content, str) and content.strip():
                all_texts.append(content.strip())
                if data.get("phase") == "final_answer":
                    final_texts.append(content.strip())
        elif ev_type == "session.usage_record" and isinstance(data.get("usage"), dict):
            usage = data["usage"]
        elif ev_type == "session.shutdown":
            accounting = data["accountingSnapshot"] if isinstance(data.get("accountingSnapshot"), dict) else data
        elif ev_type in ("error", "session.error"):
            errors.append(str(data.get("message") or data or ev))

    if session_id and (not usage or not accounting):
        ev_file = pathlib.Path.home() / ".copilot" / "session-state" / session_id / "events.jsonl"
        if ev_file.exists():
            try:
                for raw_line in ev_file.read_text(encoding="utf-8", errors="replace").splitlines():
                    if not raw_line.startswith("{"):
                        continue
                    ev = json.loads(raw_line)
                    ev_type = ev.get("type")
                    data = ev.get("data") if isinstance(ev.get("data"), dict) else {}
                    if ev_type == "session.usage_record" and not usage and isinstance(data.get("usage"), dict):
                        usage = data["usage"]
                    elif ev_type == "session.shutdown" and not accounting:
                        accounting = data["accountingSnapshot"] if isinstance(data.get("accountingSnapshot"), dict) else data
            except Exception:
                pass

    text = "\n".join(final_texts) if final_texts else (all_texts[-1] if all_texts else "")
    if proc.returncode != 0 or errors or not text:
        err = "; ".join(errors) or proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}"
        raise RuntimeError(f"copilot CLI failed: {err[:300]}")
    return {
        "ok": True,
        "engine": "copilot",
        "mode": "agentic" if agentic else "non-interactive",
        "model": resolved_model or model or "auto",
        "session_id": session_id,
        "cost": accounting.get("totalPremiumRequestCost", usage.get("cost")),
        "duration_ms": accounting.get("totalApiDurationMs", usage.get("duration")),
        "tokens": accounting.get("tokenDetails") or usage,
        "available_models": available_models,
        "text": text,
    }


def ask_freellmapi(prompt: str, model: str | None, timeout: float = 90.0, task: str = "code") -> dict[str, Any]:
    key = _get_freellmapi_key()
    if not key:
        raise RuntimeError("missing apiKey for FreeLLMAPI / OpenAI-compatible endpoint (run `hxg setup`)")
    base_url = _get_freellmapi_url()
    chosen_model = (model or FREELLMAPI_TASK_MODELS.get(task, "auto:smartnfast")).removeprefix("freellmapi/")
    status, data = _http_json(
        f"{base_url}/v1/chat/completions",
        method="POST",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", "Accept": "application/json"},
        payload={"model": chosen_model, "messages": [{"role": "user", "content": prompt}], "stream": False},
        timeout=timeout,
    )
    choices = data.get("choices") or []
    msg = choices[0].get("message", {}) if choices else {}
    content = msg.get("content") or msg.get("reasoning_content") or ""
    if status != 200 or not content:
        raise RuntimeError(f"FreeLLMAPI returned HTTP {status} with empty content")
    return {
        "ok": True,
        "engine": "freellmapi",
        "model": data.get("model", chosen_model),
        "text": content,
        "usage": data.get("usage", {}),
    }


def ask_deepai_http(prompt: str, model: str | None, timeout: float = 90.0) -> dict[str, Any]:
    cfg = _select_live_deepai()
    if not cfg or not cfg.get("reachable") or not cfg.get("_api_key"):
        raise RuntimeError("DeepAI Code live proxy is unreachable or missing apiKey")
    chosen_model = (model or "glm-5.3-flash").removeprefix("deepai/")
    sid = str(uuid.uuid4())
    headers = {
        "Authorization": f"Bearer {cfg['_api_key']}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "pi (linux; x64)",
        "session_id": sid,
        "x-client-request-id": sid,
        "x-session-affinity": sid,
    }
    payload = {
        "model": chosen_model,
        "messages": [
            {"role": "system", "content": "You are a concise, accurate engineering assistant."},
            {"role": "user", "content": [{"type": "text", "text": prompt}]},
        ],
        "stream": True,
    }
    req = urllib.request.Request(
        f"{cfg['base_url']}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        resp = _http_opener().open(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"DeepAI Code HTTP {exc.code}: {body[:400]}") from exc
    deadline = time.time() + timeout
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    resolved_model = chosen_model
    usage: dict[str, Any] = {}
    try:
        for raw_line in resp:
            if time.time() > deadline:
                raise TimeoutError("DeepAI SSE stream exceeded total deadline")
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line.startswith("data:"):
                continue
            chunk_str = line[5:].strip()
            if chunk_str == "[DONE]":
                break
            try:
                chunk = json.loads(chunk_str)
            except json.JSONDecodeError:
                continue
            if chunk.get("model"):
                resolved_model = chunk["model"]
            if chunk.get("usage"):
                usage = chunk["usage"]
            for choice in chunk.get("choices", []):
                delta = choice.get("delta") or {}
                if delta.get("content"):
                    content_parts.append(delta["content"])
                elif delta.get("reasoning"):
                    reasoning_parts.append(delta["reasoning"])
    finally:
        try:
            resp.close()
        except Exception:
            pass
    text = "".join(content_parts).strip() or "".join(reasoning_parts).strip()
    if not text:
        raise RuntimeError("DeepAI returned empty SSE stream")
    return {
        "ok": True,
        "engine": "deepai",
        "mode": "http-sse",
        "base_url": cfg["base_url"],
        "model": resolved_model,
        "text": text,
        "usage": usage,
    }


def ask_deepai_agentic(prompt: str, model: str | None, workdir: str, timeout: float = 180.0) -> dict[str, Any]:
    cfg = _select_live_deepai()
    if not cfg or not cfg.get("reachable"):
        raise RuntimeError("DeepAI Code live proxy is unreachable")
    chosen_model = (model or "glm-5.3-flash").removeprefix("deepai/")
    agent_dir = str(pathlib.Path(cfg["path"]).parent)
    pi_args = ["pi", "--provider", "deepai", "--model", chosen_model, "--no-session", "--print", prompt]
    wsl_bin = shutil.which("wsl")
    pi_native = shutil.which("pi")
    if wsl_bin and os.name == "nt":
        cmd = [
            wsl_bin, "-d", _wsl_distro(), "--cd", _win_to_wsl_path(workdir), "-e",
            "timeout", "--signal=TERM", "--kill-after=5s", f"{int(timeout)}s",
            "env", f"PI_CODING_AGENT_DIR={_win_to_wsl_path(agent_dir)}", *pi_args,
        ]
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout + 15)
    elif pi_native:
        env = dict(os.environ, PI_CODING_AGENT_DIR=agent_dir)
        proc = subprocess.run([pi_native, *pi_args[1:]], cwd=str(workdir), env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout + 15)
    else:
        raise RuntimeError("pi CLI not found and wsl unavailable")
    text = proc.stdout.strip()
    if proc.returncode != 0 or not text:
        raise RuntimeError(f"pi exited {proc.returncode}: {proc.stderr.strip()[:300]}")
    return {"ok": True, "engine": "deepai", "mode": "pi-cli", "model": chosen_model, "text": text}


def ask_ollama(prompt: str, model: str | None, timeout: float = 120.0) -> dict[str, Any]:
    health = check_ollama_health()
    if health.get("status") != "healthy" or not health.get("models"):
        raise RuntimeError("ollama unreachable or no models installed")
    chosen = model or health["models"][0]
    base_url = _get_ollama_url()
    status, data = _http_json(
        f"{base_url}/v1/chat/completions",
        method="POST",
        headers={"Content-Type": "application/json"},
        payload={"model": chosen, "messages": [{"role": "user", "content": prompt}], "stream": False},
        timeout=timeout,
    )
    choices = data.get("choices") or []
    content = (choices[0].get("message", {}) if choices else {}).get("content") or ""
    if status != 200 or not content:
        raise RuntimeError(f"Ollama returned HTTP {status} with empty content")
    return {"ok": True, "engine": "ollama", "model": chosen, "text": content}


def _models_for_engine(
    eng: str,
    requested_model: str | None,
    failover: bool,
    task: str = "code",
    *,
    respect_cooldowns: bool = True,
) -> list[str | None]:
    if not failover:
        return [requested_model]
    if eng == "opencode":
        ladder: list[str | None] = list(OPENCODE_TASK_LADDERS.get(task, OPENCODE_TASK_LADDERS["code"]))
    elif eng == "copilot":
        ladder = list(COPILOT_MODEL_FALLBACKS)
    elif eng == "freellmapi":
        ladder = list(FREELLMAPI_TASK_LADDERS.get(task, FREELLMAPI_TASK_LADDERS["code"]))
    elif eng == "deepai":
        ladder = list(DEEPAI_TASK_LADDERS.get(task, DEEPAI_TASK_LADDERS["code"]))
    else:
        return [requested_model]

    # Data-driven, free-only task profile: this engine's preferred models go first,
    # then the existing ladder so no previously available route is ever dropped.
    preferred = routes_for_engine(task, eng)
    if preferred:
        ladder = preferred + [m for m in ladder if m not in preferred]

    # Merge dynamically discovered live catalog models so newly added models are automatically usable.
    try:
        live_rows = get_store().list_catalog(engine=eng, live_only=True)
        for row in live_rows:
            mid = row.get("model_id")
            if mid and mid not in ladder and not str(mid).startswith(("freellmapi/", "freemodel/")):
                ladder.append(str(mid))
    except Exception:
        pass

    out: list[str | None] = [requested_model] if requested_model else []
    for c in ladder:
        if c not in out:
            out.append(c)

    if respect_cooldowns and len(out) > 1:
        store = get_store()
        ready = [m for m in out if m is None or not store.is_model_on_cooldown(eng, str(m))]
        if ready:
            return ready
    return out


def _is_rate_limit_error(err_str: str) -> bool:
    low = err_str.lower()
    return any(tok in low for tok in ("429", "rate limit", "too many requests", "quota", "capacity"))


def dispatch_ask(
    *,
    prompt: str,
    engine: str = "auto",
    model: str | None = None,
    workdir: str = ".",
    agentic: bool = False,
    failover: bool = True,
    timeout: float = 120.0,
    task: str = "auto",
    allow_cross_engine_failover: bool = False,
    no_freellmapi: bool = False,
    budget_s: float | None = None,
) -> dict[str, Any]:
    attempts: list[dict[str, str]] = []
    run_id = uuid.uuid4().hex[:8]
    started_ts = time.time()
    preview = _preview(prompt)
    resolved_task = classify_task(prompt, agentic=agentic) if task == "auto" else task

    if budget_s is None:
        env_budget = os.environ.get("HARNESSXGATE_ASK_BUDGET_S") or os.environ.get("FLEET_ASK_BUDGET_S") or ""
        try:
            budget_s = float(env_budget) if env_budget else min(max(timeout * 4, timeout + 60), 900.0)
        except ValueError:
            budget_s = min(max(timeout * 4, timeout + 60), 900.0)

    if engine == "auto":
        order = ["opencode", "copilot", "freellmapi", "deepai", "ollama"]
    else:
        order = [engine]
        if failover and allow_cross_engine_failover:
            for fb in ("freellmapi", "ollama"):
                if fb not in order:
                    order.append(fb)
    if no_freellmapi:
        order = [e for e in order if e != "freellmapi"]

    _emit_event(
        f"[{run_id}] START task={resolved_task}"
        + (f"(from={task})" if task != resolved_task else "")
        + f" engine={engine} agentic={agentic} no_freellmapi={no_freellmapi} :: {preview}"
    )
    deadline_hit = False
    attempt_cap_hit = False
    attempt_count = 0
    for idx, eng in enumerate(order):
        if deadline_hit or attempt_cap_hit:
            break
        req_model = model if idx == 0 else None
        candidates = _models_for_engine(eng, req_model, failover, task=resolved_task)
        if no_freellmapi:
            candidates = [m for m in candidates if not (isinstance(m, str) and m.startswith("freellmapi/"))]
        for use_model in candidates:
            if FAST_FALLBACK_MAX_ATTEMPTS > 0 and attempt_count >= FAST_FALLBACK_MAX_ATTEMPTS:
                attempt_cap_hit = True
                _emit_event(f"[{run_id}] ATTEMPT_CAP max={FAST_FALLBACK_MAX_ATTEMPTS}")
                break
            if time.time() - started_ts > budget_s:
                attempts.append({"engine": eng, "model": str(use_model or "default"), "error": f"overall deadline exceeded ({budget_s:.0f}s budget)"})
                _emit_event(f"[{run_id}] DEADLINE budget={budget_s:.0f}s")
                deadline_hit = True
                break
            # First attempt keeps the caller's full timeout; every failover candidate
            # gets the short fast-fallback timeout so a dead model cannot stall us.
            fast_timeout = FAST_FALLBACK_ATTEMPT_TIMEOUT_S
            attempt_timeout = (
                timeout
                if (attempt_count == 0 or agentic or fast_timeout <= 0)
                else min(timeout, fast_timeout)
            )
            attempt_count += 1
            model_label = str(use_model or "default")
            _update_run_state(
                run_id,
                {
                    "engine": eng,
                    "model": model_label,
                    "task": resolved_task,
                    "route": model_label,
                    "agentic": agentic,
                    "workdir": str(workdir),
                    "started_ts": started_ts,
                    "status": "running",
                    "prompt_preview": preview,
                },
            )
            _emit_event(f"[{run_id}] TRY engine={eng} model={model_label}")
            try:
                if eng == "opencode":
                    res = ask_opencode(prompt, use_model, workdir, timeout=attempt_timeout, agentic=agentic)
                elif eng == "copilot":
                    res = ask_copilot(prompt, use_model, workdir, agentic=agentic, timeout=attempt_timeout)
                elif eng == "freellmapi":
                    res = ask_freellmapi(
                        prompt,
                        use_model,
                        timeout=min(attempt_timeout, FREELLMAPI_ATTEMPT_TIMEOUT_S),
                        task=resolved_task,
                    )
                elif eng == "deepai":
                    res = (
                        ask_deepai_agentic(prompt, use_model, workdir, timeout=attempt_timeout)
                        if agentic
                        else ask_deepai_http(prompt, use_model, timeout=attempt_timeout)
                    )
                elif eng == "ollama":
                    res = ask_ollama(prompt, use_model, timeout=attempt_timeout)
                else:
                    raise ValueError(f"Unsupported engine: {eng}")
                elapsed = round(time.time() - started_ts, 2)
                res["run_id"] = run_id
                res["elapsed_s"] = elapsed
                res["routed_task"] = resolved_task
                res["routed_route"] = model_label
                if attempts:
                    res["failover_from"] = attempts
                _update_run_state(
                    run_id,
                    None,
                    finish={
                        "run_id": run_id,
                        "ok": True,
                        "engine": res.get("engine", eng),
                        "model": res.get("model", model_label),
                        "task": resolved_task,
                        "route": model_label,
                        "elapsed_s": elapsed,
                        "failovers": len(attempts),
                        "prompt_preview": preview,
                        "reply_preview": _preview(str(res.get("text", "")), limit=240),
                    },
                )
                _emit_event(f"[{run_id}] DONE engine={res.get('engine', eng)} model={res.get('model', model_label)} elapsed={elapsed}s")
                return res
            except Exception as exc:
                err_str = str(exc)
                attempts.append({"engine": eng, "model": model_label, "error": err_str})
                _emit_event(f"[{run_id}] FAILOVER engine={eng} model={model_label} err={err_str[:120]}")
                if use_model:
                    try:
                        if eng == "freellmapi":
                            secs = (
                                FREELLMAPI_RATE_LIMIT_COOLDOWN_S
                                if _is_rate_limit_error(err_str)
                                else FREELLMAPI_FAILURE_COOLDOWN_S
                            )
                        elif _is_rate_limit_error(err_str):
                            secs = 120.0
                        else:
                            secs = None
                        if secs is not None:
                            get_store().set_model_cooldown(eng, str(use_model), secs, err_str)
                    except Exception:
                        pass
                # Engine-level failures (binary/key/endpoint gone) stop this engine's
                # candidate loop; timeouts, deadlines and rate limits fall through to
                # the next candidate immediately (fast fallback, cooldown already set).
                if any(
                    tok in err_str.lower()
                    for tok in ("unreachable", "missing apikey", "not found", "connection refused", "winerror 10061")
                ):
                    break

    elapsed = round(time.time() - started_ts, 2)
    _update_run_state(
        run_id,
        None,
        finish={
            "run_id": run_id,
            "ok": False,
            "engine": engine,
            "model": model or "auto",
            "task": resolved_task,
            "route": model or "auto",
            "elapsed_s": elapsed,
            "failovers": len(attempts),
            "prompt_preview": preview,
            "reply_preview": attempts[-1]["error"][:240] if attempts else "All engines failed",
        },
    )
    _emit_event(f"[{run_id}] ERROR engine={engine} elapsed={elapsed}s")
    return {"ok": False, "run_id": run_id, "elapsed_s": elapsed, "engine": engine, "routed_task": resolved_task, "attempts": attempts, "error": attempts[-1]["error"][:400] if attempts else "All engines failed"}


def dispatch_brain(
    profile_name: str,
    prompt: str,
    *,
    workdir: str = ".",
    timeout: float = 120.0,
) -> dict[str, Any]:
    """Dispatch a Tier-1 Brain request using a named profile (e.g., `neon`, `sonnet_med`)."""
    profiles = get_brain_profiles()
    prof = profiles.get(profile_name) or DEFAULT_BRAIN_PROFILES["neon"]
    res = dispatch_ask(
        prompt=prompt,
        engine=str(prof.get("engine") or "auto"),
        model=prof.get("model"),
        workdir=workdir,
        agentic=False,
        failover=True,
        allow_cross_engine_failover=(str(prof.get("engine") or "auto") == "auto"),
        timeout=timeout,
        task=str(prof.get("task") or "deep"),
    )
    res["brain_profile"] = profile_name
    res["brain_family"] = prof.get("family", "unknown")
    return res


# ---------------------------------------------------------------------------
# Detailed Sessions Inspection (OpenCode, Copilot CLI, DeepAI Code)
# ---------------------------------------------------------------------------

def list_opencode_sessions(limit: int = 10, session_id: str | None = None) -> dict[str, Any]:
    rt = _resolve_opencode_runtime()
    auth_hdr = _get_opencode_service_auth(rt)
    base_url = rt.get("url") or os.environ.get("OPENCODE_URL") or "http://127.0.0.1:49374"
    if not auth_hdr:
        return {"ok": False, "error": "OpenCode daemon unavailable"}
    headers = {"Authorization": auth_hdr, "Accept": "application/json"}
    try:
        if session_id:
            sid = urllib.parse.quote(str(session_id), safe="")
            _, detail = _http_json(f"{base_url}/api/session/{sid}", headers=headers, timeout=5.0)
            _, msgs = _http_json(f"{base_url}/api/session/{sid}/message?limit={limit}", headers=headers, timeout=5.0)
            return {"ok": True, "session": detail.get("data", detail), "messages": msgs.get("data", [])}
        _, data = _http_json(f"{base_url}/api/session?limit={limit}", headers=headers, timeout=5.0)
        rows = data.get("data", []) if isinstance(data, dict) else []
        summary = [
            {
                "id": r.get("id"),
                "title": r.get("title"),
                "agent": r.get("agent"),
                "model": f"{(r.get('model') or {}).get('providerID')}/{(r.get('model') or {}).get('id')}",
                "outcome": r.get("outcome"),
                "cost": r.get("cost"),
                "tokens": r.get("tokens"),
                "directory": (r.get("location") or {}).get("directory"),
            }
            for r in rows[:limit]
        ]
        return {"ok": True, "count": len(summary), "sessions": summary}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def list_deepai_sessions(limit: int = 10, session_id: str | None = None) -> dict[str, Any]:
    home = pathlib.Path.home()
    wsl_h = _wsl_home()
    roots = [
        home / ".deepai-code" / "userdata" / "deepai" / "pi" / "deepai" / "sessions",
        pathlib.Path(wsl_h) / ".deepai-code/userdata/deepai/pi/deepai/sessions",
        pathlib.Path(wsl_h) / ".config/deepai-pi/sessions",
    ]
    items: list[dict[str, Any]] = []
    for root in roots:
        if not root.exists():
            continue
        for fp in root.rglob("*.jsonl"):
            if session_id and session_id not in fp.name:
                continue
            try:
                stat = fp.stat()
                with fp.open("r", encoding="utf-8", errors="replace") as fh:
                    first_line = fh.readline().strip()
                meta = json.loads(first_line) if first_line.startswith("{") else {}
                items.append({
                    "id": meta.get("id") or fp.stem,
                    "source": str(root),
                    "file": str(fp),
                    "cwd": meta.get("cwd"),
                    "timestamp": meta.get("timestamp"),
                    "size_bytes": stat.st_size,
                    "mtime": stat.st_mtime,
                })
            except Exception:
                continue
    items.sort(key=lambda x: x.get("mtime", 0), reverse=True)
    for it in items:
        it.pop("mtime", None)
    out: dict[str, Any] = {"ok": True, "count": len(items[:limit]), "sessions": items[:limit]}
    if session_id and items:
        tail_lines = pathlib.Path(items[0]["file"]).read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]
        recs = []
        for ln in tail_lines:
            if ln.startswith("{"):
                try:
                    recs.append(json.loads(ln))
                    continue
                except Exception:
                    pass
            recs.append(ln)
        out["tail_records"] = recs
    return out


def list_copilot_sessions(limit: int = 10, session_id: str | None = None) -> dict[str, Any]:
    db_path = pathlib.Path.home() / ".copilot" / "session-store.db"
    if not db_path.exists():
        return {"ok": False, "error": "Copilot session DB not found"}
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        try:
            if session_id:
                sess = con.execute(
                    "SELECT id, cwd, repository, branch, summary, created_at, updated_at FROM sessions WHERE id = ?",
                    (session_id,),
                ).fetchone()
                turns = con.execute(
                    "SELECT turn_index, user_message, assistant_response, timestamp FROM turns WHERE session_id = ? ORDER BY turn_index DESC LIMIT ?",
                    (session_id, limit),
                ).fetchall()
                return {
                    "ok": True,
                    "session": dict(sess) if sess else None,
                    "turns": [dict(r) for r in reversed(turns)],
                }
            rows = con.execute(
                """
                SELECT s.id, s.cwd, s.branch, s.summary, s.created_at, s.updated_at,
                       (SELECT COUNT(*) FROM turns t WHERE t.session_id = s.id) AS turn_count,
                       (SELECT GROUP_CONCAT(DISTINCT u.model)
                        FROM assistant_usage_events u WHERE u.session_id = s.id) AS models
                FROM sessions s
                ORDER BY s.updated_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            items = [dict(r) for r in rows]
            return {"ok": True, "count": len(items), "sessions": items}
        finally:
            con.close()
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def list_sessions(engine: str = "all", limit: int = 10, session_id: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if engine in ("all", "opencode"):
        out["opencode"] = list_opencode_sessions(limit=limit, session_id=session_id)
    if engine in ("all", "copilot"):
        out["copilot"] = list_copilot_sessions(limit=limit, session_id=session_id)
    if engine in ("all", "deepai"):
        out["deepai"] = list_deepai_sessions(limit=limit, session_id=session_id)
    return out
