#!/usr/bin/env python3
"""Vex Unified Fleet Dispatcher for FreeLLMAPI, DeepAI Code, OpenCode v2.3.0, and GitHub Copilot CLI.

Pure Python stdlib (`urllib.request`, `subprocess`, `sqlite3`, `shutil`, `json`, `pathlib`, `argparse`).
Zero external pip dependencies.

SECURITY:
- Reads API keys, local auth state, and service passwords strictly in memory from local files:
  * FreeLLMAPI: <hermes>/.env (FREELLMAPI_API_KEY / HERMES_CUSTOM_1_API_KEY)
  * DeepAI Code: <deepai userdata>/deepai/pi/deepai/models.json and/or the WSL
                 ~/.config/deepai-pi/models.json (see FLEET_WSL_HOME / FLEET_WSL_DISTRO)
  * OpenCode:    ~/.config/opencode/service.json (native or WSL)
  * Copilot CLI: ~/.copilot/config.json (reads auth status/count only)
- NEVER prints, logs, or serializes raw API keys, Bearer tokens, Basic passwords, or account identifiers.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import json
import os
import pathlib
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
import urllib.error
import urllib.request
from typing import Any


# Portable candidates: env overrides first (FLEET_HERMES_ENV, DEEPAI_MODELS_JSON,
# OPENCODE_SERVICE_JSON, FLEET_WSL_HOME, FLEET_WSL_DISTRO), then Path.home()-based
# locations. No personal usernames/distro literals are baked in.
_HOME = pathlib.Path.home()
def _env_path(name: str) -> pathlib.Path | None:
    v = os.environ.get(name, "").strip()
    return pathlib.Path(v) if v else None

HERMES_ENV_PATH = _env_path("FLEET_HERMES_ENV") or _HOME / "AppData" / "Local" / "hermes" / ".env"
_WS_HOME_ENV = os.environ.get("FLEET_WSL_HOME", "").strip()
WSL_HOME = _WS_HOME_ENV or (str(_HOME) if os.name == "posix" else "/home/user")
WSL_DISTRO = os.environ.get("FLEET_WSL_DISTRO", "").strip() or "Debian"  # override per machine
def _wsl_unc(rel: str) -> pathlib.Path:
    return pathlib.Path("\\\\wsl.localhost\\" + WSL_DISTRO + "\\" + WSL_HOME.replace("/", "\\") + "\\" + rel)
DEEPAI_MODELS_CANDIDATES = [p for p in [
    _env_path("DEEPAI_MODELS_JSON"),
    _HOME / ".deepai-code" / "userdata" / "deepai" / "pi" / "deepai" / "models.json",
    pathlib.Path(WSL_HOME) / ".deepai-code/userdata/deepai/pi/deepai/models.json",
    pathlib.Path(WSL_HOME) / ".config/deepai-pi/models.json",
    _wsl_unc(".config\\deepai-pi\\models.json"),
] if p is not None]
DEEPAI_SESSION_ROOTS = [
    _HOME / ".deepai-code" / "userdata" / "deepai" / "pi" / "deepai" / "sessions",
    pathlib.Path(WSL_HOME) / ".deepai-code/userdata/deepai/pi/deepai/sessions",
    pathlib.Path(WSL_HOME) / ".config/deepai-pi/sessions",
]
DEEPAI_OWNERSHIP_PATH = _HOME / ".deepai-code" / "userdata" / "deepai-history" / "ownership.json"
OPENCODE_SERVICE_CANDIDATES = [p for p in [
    _env_path("OPENCODE_SERVICE_JSON"),
    _HOME / ".config" / "opencode" / "service.json",
    pathlib.Path(WSL_HOME) / ".config/opencode/service.json",
    _wsl_unc(".config\\opencode\\service.json"),
] if p is not None]
OPENCODE_BIN_WSL = os.environ.get("OPENCODE_BIN_WSL", "").strip() or f"{WSL_HOME}/.opencode/bin/opencode"
OPENCODE_DEFAULT_URL = os.environ.get("OPENCODE_URL", "").strip().rstrip("/") or "http://127.0.0.1:49374"
FREELLMAPI_DEFAULT_URL = os.environ.get("FREELLMAPI_URL", "").strip().rstrip("/") or "http://127.0.0.1:31415"
COPILOT_BIN_CANDIDATES = [
    _HOME / "AppData" / "Local" / "Programs" / "Microsoft VS Code" / "bin" / "copilot-shim" / "copilot.exe",
    _HOME / "AppData" / "Roaming" / "npm" / "copilot.cmd",
    _HOME / ".local" / "bin" / "copilot",
]
COPILOT_CONFIG_PATH = _HOME / ".copilot" / "config.json"
COPILOT_SESSION_DB_PATH = _HOME / ".copilot" / "session-store.db"
COPILOT_SESSION_STATE_DIR = _HOME / ".copilot" / "session-state"


def _preview(text: str, limit: int = 100) -> str:
    norm = " ".join(str(text).strip().split())
    if os.environ.get("FLEET_PERSIST_PREVIEW") == "1":
        return norm[:limit]
    digest = hashlib.sha256(norm.encode("utf-8", errors="replace")).hexdigest()[:12]
    return f"[redacted:{digest} {len(norm)} chars]" 


def _http_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _tcp_alive(host: str, port: int, timeout: float = 0.2) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _read_hermes_env_keys() -> dict[str, str]:
    keys: dict[str, str] = {}
    try:
        if not HERMES_ENV_PATH.exists() or not HERMES_ENV_PATH.is_file():
            return keys
        lines = HERMES_ENV_PATH.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return keys
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k in {"FREELLMAPI_API_KEY", "HERMES_CUSTOM_1_API_KEY", "DEEPAI_BEARER_TOKEN"} and v:
            keys[k] = v
    return keys


def _get_freellmapi_key() -> str | None:
    keys = _read_hermes_env_keys()
    for env_name in ("FREELLMAPI_API_KEY", "HERMES_CUSTOM_1_API_KEY"):
        if keys.get(env_name):
            return keys[env_name]
    for env_name in ("FREELLMAPI_API_KEY", "HERMES_CUSTOM_1_API_KEY"):
        val = os.environ.get(env_name, "").strip()
        if val:
            return val
    return None


def _probe_deepai_configs() -> list[dict[str, Any]]:
    configs: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for path in DEEPAI_MODELS_CANDIDATES:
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
        api_key = _read_hermes_env_keys().get("DEEPAI_BEARER_TOKEN") or os.environ.get("DEEPAI_BEARER_TOKEN", "").strip() or str(prov.get("apiKey", ""))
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
    t3_port = os.environ.get("T3CODE_PORT", "6299").strip() or "6299"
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


def _get_opencode_auth_header() -> str | None:
    for path in OPENCODE_SERVICE_CANDIDATES:
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            pwd = str(data.get("password", "")).strip()
            if pwd:
                token = base64.b64encode(f"opencode:{pwd}".encode("utf-8")).decode("ascii")
                return f"Basic {token}"
        except Exception:
            continue
    return None


_WIN_DRIVE_RE = re.compile(r"^([A-Za-z]):[\\/]")


def _win_to_wsl_path(path_str: str) -> str:
    s = str(path_str).strip()
    m = _WIN_DRIVE_RE.match(s)
    if m:  # works on POSIX too (Path.resolve() would mangle a Windows path there)
        return f"/mnt/{m.group(1).lower()}{s[2:].replace(chr(92), '/')}"
    return pathlib.Path(s).resolve().as_posix()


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
    raw = resp.read(5_242_881).decode("utf-8", errors="replace")  # 5 MiB cap
    return resp.status, json.loads(raw) if raw.strip() else {}


# ---------------------------------------------------------------------------
# Engine Health Checks
# ---------------------------------------------------------------------------

def check_freellmapi_health() -> dict[str, Any]:
    opener = _http_opener()
    result: dict[str, Any] = {
        "engine": "freellmapi",
        "base_url": FREELLMAPI_DEFAULT_URL,
        "status": "down",
        "key_configured": False,
        "model_count": 0,
        "sample_models": [],
    }
    try:
        resp = opener.open(f"{FREELLMAPI_DEFAULT_URL}/livez", timeout=3.0)
        livez = json.loads(resp.read().decode("utf-8", errors="replace"))
        result["livez"] = livez
        result["status"] = "healthy" if livez.get("status") == "ok" else "degraded"
    except Exception as exc:
        result["error"] = f"livez failed: {exc}"
        return result

    key = _get_freellmapi_key()
    result["key_configured"] = bool(key)
    if key:
        try:
            _, models_data = _http_json(
                f"{FREELLMAPI_DEFAULT_URL}/v1/models",
                headers={"Authorization": f"Bearer {key}"},
                timeout=5.0,
            )
            ids = [m.get("id") for m in models_data.get("data", []) if isinstance(m, dict) and m.get("id")]
            result["model_count"] = len(ids)
            preferred = [
                "auto:vex-code-elite",
                "auto:vex-turbo",
                "auto:best-free-pool",
                "auto:smartnfast",
                "auto",
                "fusion",
                "nemotron-3-ultra-550b",
                "qwen3.8-flash-next",
                "deepseek-v4-flash",
                "mistral-code",
                "laguna-xs-2.1",
            ]
            result["sample_models"] = [m for m in preferred if m in ids] or ids[:10]
        except Exception as exc:
            result["models_error"] = str(exc)
    return result


def _probe_deepai_transport(opener: urllib.request.OpenerDirector, base_url: str, api_key: str) -> tuple[bool, bool, str]:
    """Return (reachable, transport_authed, probe_detail)."""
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

    # Probe POST /chat/completions to distinguish live transport auth from 403 Model transport auth required.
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
    zero_theos = [m for m, cost in theos_map.items() if cost == 0]
    paid_theos = {m: cost for m, cost in theos_map.items() if cost > 0}
    status = "healthy" if active else ("auth_required" if auth_blocked else "down")
    return {
        "engine": "deepai",
        "status": status,
        "active_base_url": chosen["entry"]["base_url"] if chosen else None,
        "active_config": chosen["entry"]["config_path"] if chosen else None,
        "model_count": chosen["entry"]["model_count"] if chosen else 0,
        "zero_theos_models": zero_theos,
        "paid_theos_models": paid_theos,
        "models": chosen["models"] if chosen else [],
        "discovered_configs": endpoints,
        "note": (
            "DeepAI Code Desktop binds a dynamic port unless T3CODE_PORT=6299 is set; "
            "0-Theos models are preferred for quick/code tasks and paid-Theos models for deep/review."
        ),
    }


def check_opencode_health() -> dict[str, Any]:
    auth_hdr = _get_opencode_auth_header()
    result: dict[str, Any] = {
        "engine": "opencode",
        "base_url": OPENCODE_DEFAULT_URL,
        "status": "down",
        "auth_configured": bool(auth_hdr),
        "version": None,
        "providers": [],
        "standalone_diagnosis": (
            "`opencode run --standalone` spawns `opencode serve --stdio --port 0` and subscribes "
            "filesystem watchers up to `/mnt/c`; leaving stdin open or running without a git root "
            "stalls stdio. Attach to the running background daemon (`127.0.0.1:49374`) by omitting "
            "`--standalone` and passing `stdin=DEVNULL`."
        ),
    }
    if not auth_hdr:
        result["error"] = "OpenCode service.json password not found"
        return result
    try:
        _, info = _http_json(
            f"{OPENCODE_DEFAULT_URL}/api/info",
            headers={"Authorization": auth_hdr, "Accept": "application/json"},
            timeout=3.0,
        )
        result["status"] = "healthy"
        result["version"] = info.get("version")
        result["pid"] = info.get("pid")
        result["urls"] = info.get("urls", [])
    except Exception as exc:
        result["error"] = str(exc)
        return result

    try:
        _, prov = _http_json(
            f"{OPENCODE_DEFAULT_URL}/api/provider",
            headers={"Authorization": auth_hdr, "Accept": "application/json"},
            timeout=5.0,
        )
        items = prov.get("data", []) if isinstance(prov, dict) else []
        result["providers"] = [
            {"id": p.get("id"), "name": p.get("name"), "activation": p.get("activation")}
            for p in items
            if isinstance(p, dict)
        ]
    except Exception as exc:
        result["providers_error"] = str(exc)

    return result


COPILOT_NPM_LOADER = _HOME / "AppData" / "Roaming" / "npm" / "node_modules" / "@github" / "copilot" / "npm-loader.js"


def _resolve_copilot_bin() -> str | None:
    found = shutil.which("copilot")
    if found:
        return found
    for cand in COPILOT_BIN_CANDIDATES:
        if cand.exists():
            return str(cand)
    return None


def _resolve_copilot_cmd() -> list[str] | None:
    """Resolve Copilot CLI command bypassing Windows .cmd wrappers.

    Invoking `node npm-loader.js` directly avoids `UnsupportedWindowsCommandValue`
    when `-p` prompts contain newlines or shell metacharacters.
    """
    node_bin = shutil.which("node")
    if node_bin and COPILOT_NPM_LOADER.exists():
        return [node_bin, str(COPILOT_NPM_LOADER)]
    bin_path = _resolve_copilot_bin()
    return [bin_path] if bin_path else None


def _read_copilot_config() -> dict[str, Any]:
    if not COPILOT_CONFIG_PATH.exists():
        return {}
    try:
        raw = COPILOT_CONFIG_PATH.read_text(encoding="utf-8", errors="replace")
        lines = [ln for ln in raw.splitlines() if not ln.lstrip().startswith("//")]
        data = json.loads("\n".join(lines))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def check_copilot_health() -> dict[str, Any]:
    bin_path = _resolve_copilot_bin()
    cfg = _read_copilot_config()
    logged_in_users = cfg.get("loggedInUsers")
    user_count = len(logged_in_users) if isinstance(logged_in_users, list) else 0
    auth_configured = bool(user_count or cfg.get("lastLoggedInUser"))
    result: dict[str, Any] = {
        "engine": "copilot",
        "binary": bin_path,
        "status": "down",
        "version": None,
        "auth_configured": auth_configured,
        "logged_in_users_count": user_count,
        "configured_model": cfg.get("model") or "auto",
        "session_db_exists": COPILOT_SESSION_DB_PATH.exists(),
    }
    if not bin_path:
        result["error"] = "copilot CLI binary not found"
        return result

    try:
        proc = subprocess.run(
            [bin_path, "--version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=8.0,
        )
        ver_line = (proc.stdout or proc.stderr or "").strip().splitlines()
        result["version"] = ver_line[0].strip() if ver_line else None
        if proc.returncode != 0:
            result["error"] = f"copilot --version exited {proc.returncode}"
            return result
    except Exception as exc:
        result["error"] = str(exc)
        return result

    if COPILOT_SESSION_DB_PATH.exists():
        try:
            con = sqlite3.connect(f"file:{COPILOT_SESSION_DB_PATH}?mode=ro", uri=True)
            try:
                sess_cnt = con.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
                seen_models = [
                    r[0]
                    for r in con.execute(
                        "SELECT DISTINCT model FROM assistant_usage_events WHERE model IS NOT NULL"
                    ).fetchall()
                ]
            finally:
                con.close()
            result["session_count"] = sess_cnt
            result["observed_models"] = seen_models
        except Exception as exc:
            result["session_db_error"] = str(exc)

    result["status"] = "healthy" if auth_configured else "down"
    if not auth_configured:
        result["error"] = "No logged-in Copilot user found in ~/.copilot/config.json"
    return result


# ---------------------------------------------------------------------------
# Engine Execution (`ask`)
# ---------------------------------------------------------------------------

def ask_freellmapi(prompt: str, model: str | None, timeout: float = 90.0) -> dict[str, Any]:
    key = _get_freellmapi_key()
    if not key:
        raise RuntimeError("FreeLLMAPI key unavailable in environment or hermes/.env")
    chosen_model = (model or "auto:vex-code-elite").removeprefix("freellmapi/")
    payload = {
        "model": chosen_model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
    }
    status, data = _http_json(
        f"{FREELLMAPI_DEFAULT_URL}/v1/chat/completions",
        method="POST",
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        payload=payload,
        timeout=timeout,
    )
    choices = data.get("choices") or []
    msg = choices[0].get("message", {}) if choices else {}
    content = msg.get("content") or ""
    if not content and msg.get("reasoning_content"):
        content = msg["reasoning_content"]
    return {
        "ok": status == 200 and bool(content),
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
        "User-Agent": "pi (linux 6.6.87.2-microsoft-standard-WSL2; x64)",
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
    opener = _http_opener()
    req = urllib.request.Request(
        f"{cfg['base_url']}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    resp = opener.open(req, timeout=timeout)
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
    text = "".join(content_parts).strip()
    if not text and reasoning_parts:
        text = "".join(reasoning_parts).strip()
    return {
        "ok": bool(text),
        "engine": "deepai",
        "mode": "http-sse",
        "base_url": cfg["base_url"],
        "model": resolved_model,
        "text": text,
        "usage": usage,
    }


def ask_deepai_agentic(
    prompt: str, model: str | None, workdir: str, timeout: float = 180.0
) -> dict[str, Any]:
    cfg = _select_live_deepai()
    if not cfg or not cfg.get("reachable"):
        raise RuntimeError("DeepAI Code live proxy is unreachable")
    chosen_model = (model or "glm-5.3-flash").removeprefix("deepai/")
    agent_dir_win = str(pathlib.Path(cfg["path"]).parent)
    pi_args = ["pi", "--provider", "deepai", "--model", chosen_model, "--no-session", "--print", prompt]
    wsl_bin = shutil.which("wsl")
    pi_native = shutil.which("pi")
    if wsl_bin and os.name == "nt":
        agent_dir_wsl = _win_to_wsl_path(agent_dir_win)
        cmd = [wsl_bin, "-d", WSL_DISTRO, "--cd", _win_to_wsl_path(workdir), "-e",
               "timeout", "--signal=TERM", "--kill-after=5s", f"{int(timeout)}s",
               "env", f"PI_CODING_AGENT_DIR={agent_dir_wsl}", *pi_args]
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout + 15)
    elif pi_native:
        env = dict(os.environ, PI_CODING_AGENT_DIR=agent_dir_win)
        proc = subprocess.run([pi_native, *pi_args[1:]], cwd=str(workdir), env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout + 15)
    elif wsl_bin:  # POSIX host with wsl interop: argv form, no shell interpolation
        agent_dir_wsl = agent_dir_win
        cmd = [wsl_bin, "-d", WSL_DISTRO, "--cd", _win_to_wsl_path(workdir), "-e",
               "timeout", "--signal=TERM", "--kill-after=5s", f"{int(timeout)}s",
               "env", f"PI_CODING_AGENT_DIR={agent_dir_wsl}", *pi_args]
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout + 15)
    else:
        raise RuntimeError("pi CLI not found and wsl unavailable")
    text = proc.stdout.strip()
    if proc.returncode != 0 or not text:
        raise RuntimeError(f"pi exited {proc.returncode}: {proc.stderr.strip()[:300]}")
    return {
        "ok": True,
        "engine": "deepai",
        "mode": "pi-cli",
        "model": chosen_model,
        "text": text,
    }


def ask_opencode(
    prompt: str,
    model: str | None,
    workdir: str,
    *,
    archived: bool = True,
    timeout: float = 120.0,
    agentic: bool = False,
) -> dict[str, Any]:
    chosen_model = model or "opencode/hy4-flash-free"
    if "/" not in chosen_model:
        chosen_model = f"opencode/{chosen_model}"
    run_args = ["run", "--model", chosen_model]
    if agentic:
        run_args.append("--auto")  # autonomous edits only with explicit consent
    run_args += ["--format", "json"]
    if archived:
        run_args.append("--archived")
    run_args.append(prompt)

    native = os.environ.get("OPENCODE_BIN", "").strip() or shutil.which("opencode")
    if not native:
        cand = pathlib.Path.home() / ".opencode" / "bin" / ("opencode.exe" if os.name == "nt" else "opencode")
        native = str(cand) if cand.exists() else None
    if native and os.name != "nt":
        proc = subprocess.run([native, *run_args], cwd=str(workdir), stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=timeout + 15)
    else:
        cmd = [shutil.which("wsl") or "wsl", "-d", WSL_DISTRO, "--cd", _win_to_wsl_path(workdir), "-e",
               "timeout", "--signal=TERM", "--kill-after=5s", f"{int(timeout)}s", OPENCODE_BIN_WSL, *run_args]
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout + 15)
    text_parts: list[str] = []
    session_id: str | None = None
    tokens: dict[str, Any] = {}
    cost = 0
    errors: list[str] = []

    for line in proc.stdout.splitlines():
        line = line.strip()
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
        err_msg = "; ".join(errors) or proc.stderr.strip() or f"exit {proc.returncode}"
        raise RuntimeError(f"opencode run failed: {err_msg[:300]}")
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
    prompt: str,
    model: str | None,
    workdir: str,
    *,
    agentic: bool = False,
    timeout: float = 120.0,
) -> dict[str, Any]:
    cmd_prefix = _resolve_copilot_cmd()
    if not cmd_prefix:
        raise RuntimeError("copilot CLI binary not found")

    cmd = [
        *cmd_prefix,
        "-p",
        prompt,
        "--output-format",
        "json",
        "--no-auto-update",
        "--no-color",
        "--no-ask-user",
        "-C",
        str(workdir),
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
        elif ev_type == "session.usage_record":
            if isinstance(data.get("usage"), dict):
                usage = data["usage"]
        elif ev_type == "session.shutdown":
            if isinstance(data.get("accountingSnapshot"), dict):
                accounting = data["accountingSnapshot"]
            elif data:
                accounting = data
        elif ev_type in ("error", "session.error"):
            errors.append(json.dumps(data or ev))

    if session_id and (not usage or not accounting):
        ev_file = COPILOT_SESSION_STATE_DIR / session_id / "events.jsonl"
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
                        accounting = (
                            data["accountingSnapshot"]
                            if isinstance(data.get("accountingSnapshot"), dict)
                            else data
                        )
            except Exception:
                pass

    text = "\n".join(final_texts) if final_texts else (all_texts[-1] if all_texts else "")
    if proc.returncode != 0 or errors or not text:
        err_msg = "; ".join(errors) or proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}"
        raise RuntimeError(f"copilot CLI failed: {err_msg[:300]}")

    tokens = accounting.get("tokenDetails") or {
        "input": usage.get("inputTokens"),
        "output": usage.get("outputTokens"),
        "cache_read": usage.get("cacheReadTokens"),
        "cache_write": usage.get("cacheWriteTokens"),
    }
    return {
        "ok": True,
        "engine": "copilot",
        "mode": "agentic" if agentic else "non-interactive",
        "model": resolved_model or model or "auto",
        "session_id": session_id,
        "cost": accounting.get("totalPremiumRequestCost", usage.get("cost")),
        "duration_ms": accounting.get("totalApiDurationMs", usage.get("duration")),
        "tokens": tokens,
        "available_models": available_models,
        "text": text,
    }


OPENCODE_TASK_LADDERS: dict[str, list[str]] = {
    "quick": [
        "opencode/hy4-flash-free",
        "opencode/nemotron-3.5-lightning-free",
        "opencode/mimo-v2.6-flash-free",
        "opencode/flint-40b-free",
        "opencode/tidepool-alpha-free",
        "freellmapi/auto:vex-turbo",
    ],
    "code": [
        "opencode/big-pickle",
        "opencode/deepseek-v4.1-flash-free",
        "opencode/hy4-flash-free",
        "opencode/iceman-free",
        "opencode/mimo-v2.6-flash-free",
        "opencode/nemotron-3.5-super-vl-free",
        "freellmapi/auto:vex-code-elite",
    ],
    "deep": [
        "opencode/deepseek-v4.1-flash-free",
        "opencode/nemotron-3.5-super-vl-free",
        "opencode/big-pickle",
        "opencode/beam-free",
        "opencode/longcat-2.5-free",
        "opencode/iceman-free",
        "freellmapi/auto:vex-code-elite",
    ],
    "review": [
        "opencode/deepseek-v4.1-flash-free",
        "opencode/big-pickle",
        "opencode/nemotron-3.5-super-vl-free",
        "opencode/beam-free",
        "opencode/flint-40b-free",
        "freellmapi/auto:vex-code-elite",
    ],
}
COPILOT_MODEL_FALLBACKS = [None, "mai-code-2-flash", "gpt-6-luna"]
DEEPAI_TASK_LADDERS: dict[str, list[str]] = {
    "quick": ["glm-5.3-flash", "deepseek-v4.1-flash", "mimo-2.6-flash", "qwen-3.8-flash", "minimax-m3.1-flash"],
    "code": ["glm-5.3-flash", "deepseek-v4.1-flash", "qwen-3.8-flash", "mimo-2.6-flash", "minimax-m3.1-flash"],
    "deep": ["deepseek-v4.1-flash", "glm-5.3-flash", "minimax-m3", "glm-5.3", "kimi-k3.1-pro"],
    "review": ["deepseek-v4.1-flash", "glm-5.3", "kimi-k3.1-pro", "minimax-m3"],
}
FREELLMAPI_TASK_LADDERS: dict[str, list[str]] = {
    "quick": [
        "auto:vex-turbo",
        "mistral-code",
        "laguna-xs-2.1",
        "agnes-3.0-flash",
        "auto:best-free-pool",
        "auto",
    ],
    "code": [
        "auto:vex-code-elite",
        "qwen3.8-flash-next",
        "deepseek-v4-flash",
        "mistral-code",
        "laguna-xs-2.1",
        "auto:best-free-pool",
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


def _models_for_engine(
    eng: str,
    requested_model: str | None,
    failover: bool,
    task: str = "code",
) -> list[str | None]:
    if not failover:
        return [requested_model]
    if eng == "opencode":
        ladder: list[str | None] = list(OPENCODE_TASK_LADDERS.get(task, OPENCODE_TASK_LADDERS["code"]))
    elif eng == "copilot":
        ladder = list(COPILOT_MODEL_FALLBACKS)
    elif eng == "deepai":
        ladder = list(DEEPAI_TASK_LADDERS.get(task, DEEPAI_TASK_LADDERS["code"]))
    elif eng == "freellmapi":
        ladder = list(FREELLMAPI_TASK_LADDERS.get(task, FREELLMAPI_TASK_LADDERS["code"]))
    else:
        return [requested_model]
    out: list[str | None] = [requested_model] if requested_model else []
    for candidate in ladder:
        if candidate not in out:
            out.append(candidate)
    return out


STATE_PATH = pathlib.Path(__file__).resolve().parent / "fleet_state.json"
EVENTS_LOG_PATH = pathlib.Path(__file__).resolve().parent / "fleet_events.log"
_STATE_LOCK = threading.RLock()
_LOCK_LOCAL = threading.local()
EVENTS_MAX_BYTES = 2_000_000


@contextlib.contextmanager
def _state_file_lock():
    depth = getattr(_LOCK_LOCAL, "depth", 0)
    if depth > 0:
        _LOCK_LOCAL.depth = depth + 1
        try:
            yield
        finally:
            _LOCK_LOCAL.depth = depth
        return
    lock_path = STATE_PATH.with_suffix(".lock")
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    _LOCK_LOCAL.depth = 1
    try:
        if os.name == "nt":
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
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_UN)
        except Exception:
            pass
        os.close(fd)


def _safe_ts(value: object, fallback: float) -> float:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return fallback


def _stale_ttl_s() -> float:
    try:
        return max(60.0, float(os.environ.get("FLEET_STALE_TTL_S", "900")))
    except ValueError:
        return 900.0


def _emit_event(msg: str) -> None:
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    try:
        with _state_file_lock():
            try:
                if EVENTS_LOG_PATH.exists() and EVENTS_LOG_PATH.stat().st_size > EVENTS_MAX_BYTES:
                    EVENTS_LOG_PATH.replace(EVENTS_LOG_PATH.with_suffix(".log.1"))
            except OSError:
                pass
            with EVENTS_LOG_PATH.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
    except Exception:
        pass
    try:
        sys.stderr.write(line + "\n")
        sys.stderr.flush()
    except Exception:
        pass


def _read_state_file() -> dict[str, Any]:
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8")) if STATE_PATH.exists() else {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_state_file(active: dict[str, Any], recent: list[Any]) -> None:
    by_engine: dict[str, int] = {}
    for item in active.values():
        if isinstance(item, dict):
            eng = str(item.get("engine", "unknown"))
            by_engine[eng] = by_engine.get(eng, 0) + 1
    new_state = {"active_count": len(active), "by_engine": by_engine, "active": active, "recent": recent}
    tmp = STATE_PATH.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(new_state, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(STATE_PATH)


def _reap_stale_runs(
    active: dict[str, Any], recent: list[Any], now: float, ttl: float
) -> list[str]:
    """Drop stale runs into recent. Pure mutation; caller decides whether to persist."""
    reaped: list[str] = []
    for rid in list(active):
        item = active[rid] if isinstance(active[rid], dict) else {}
        started = _safe_ts(item.get("started_ts"), now)
        if now - started > ttl:
            recent.insert(
                0,
                {
                    "run_id": rid,
                    "ok": False,
                    "engine": item.get("engine", "unknown"),
                    "model": item.get("model", "unknown"),
                    "task": item.get("task", "auto"),
                    "route": item.get("model", "unknown"),
                    "elapsed_s": round(now - started, 2),
                    "prompt_preview": item.get("prompt_preview", ""),
                    "reply_preview": "[reaped: stale run exceeded TTL]",
                },
            )
            del active[rid]
            reaped.append(rid)
    return reaped


def _update_run_state(run_id: str, entry: dict[str, Any] | None, *, finish: dict[str, Any] | None = None) -> None:
    with _state_file_lock():
        state = _read_state_file()
        active = state.get("active")
        recent = state.get("recent")
        if not isinstance(active, dict):
            active = {}
        if not isinstance(recent, list):
            recent = []
        _reap_stale_runs(active, recent, time.time(), _stale_ttl_s())
        if entry is not None:
            active[run_id] = entry
        if finish is not None:
            active.pop(run_id, None)
            recent.insert(0, finish)
            recent = recent[:20]
        _write_state_file(active, recent)


def get_fleet_status(events_limit: int = 15) -> dict[str, Any]:
    now = time.time()
    ttl = _stale_ttl_s()
    with _state_file_lock():
        state = _read_state_file()
        active_dict = state.get("active")
        recent = state.get("recent")
        if not isinstance(active_dict, dict):
            active_dict = {}
        if not isinstance(recent, list):
            recent = []
        reaped = _reap_stale_runs(active_dict, recent, now, ttl)
        events: list[str] = []
        if EVENTS_LOG_PATH.exists():
            events = EVENTS_LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()[-events_limit:]
    active_list = []
    by_engine: dict[str, int] = {}
    for rid, item in active_dict.items():
        rec = dict(item) if isinstance(item, dict) else {}
        rec["run_id"] = rid
        rec["elapsed_s"] = round(max(0.0, now - _safe_ts(rec.get("started_ts"), now)), 1)
        active_list.append(rec)
        eng = str(rec.get("engine", "unknown"))
        by_engine[eng] = by_engine.get(eng, 0) + 1
    return {
        "ok": True,
        "active_count": len(active_list),
        "stale_count": len(reaped),
        "by_engine": by_engine,
        "active_runs": active_list,
        "recent_runs": recent[:10],
        "recent_events": events,
    }


def dispatch_ask(
    *,
    engine: str,
    model: str | None,
    prompt: str,
    workdir: str,
    agentic: bool,
    failover: bool,
    timeout: float,
    task: str = "auto",
    no_freellmapi: bool = False,
) -> dict[str, Any]:
    attempts: list[dict[str, str]] = []
    run_id = uuid.uuid4().hex[:8]
    started_ts = time.time()
    preview = _preview(prompt)
    _env_budget = os.environ.get("FLEET_ASK_BUDGET_S", "")
    try:
        budget_s = float(_env_budget) if _env_budget else min(max(timeout * 4, timeout + 60), 900.0)
    except ValueError:
        budget_s = min(max(timeout * 4, timeout + 60), 900.0)
    requested_task = task
    resolved_task = classify_task(prompt, agentic=agentic) if task == "auto" else task

    if engine == "auto":
        from urllib.parse import urlparse as _urlparse
        _oc_port = _urlparse(OPENCODE_DEFAULT_URL).port or 49374
        _fl_port = _urlparse(FREELLMAPI_DEFAULT_URL).port or 31415
        opencode_up = _tcp_alive("127.0.0.1", _oc_port)
        freellmapi_up = (not no_freellmapi) and bool(_get_freellmapi_key()) and _tcp_alive("127.0.0.1", _fl_port)
        if agentic:
            order = []
            if opencode_up:
                order.append("opencode")
            order.append("copilot")
            if freellmapi_up:
                order.append("freellmapi")
        else:
            order = []
            if freellmapi_up:
                order.append("freellmapi")
            if opencode_up:
                order.append("opencode")
            order.append("copilot")
    else:
        order = [engine]
        if failover and engine != "freellmapi":
            order.append("freellmapi")
    if no_freellmapi:
        order = [e for e in order if e != "freellmapi"]

    _emit_event(
        f"[{run_id}] START task={resolved_task}"
        + (f"(from={requested_task})" if requested_task != resolved_task else "")
        + f" engine={engine} agentic={agentic} no_freellmapi={no_freellmapi} :: {preview}"
    )
    deadline_hit = False
    for idx, eng in enumerate(order):
        if deadline_hit:
            break
        req_model = model if idx == 0 else None
        candidate_models = _models_for_engine(eng, req_model, failover, task=resolved_task)
        if no_freellmapi:
            candidate_models = [m for m in candidate_models if not (isinstance(m, str) and m.startswith("freellmapi/"))]
        for use_model in candidate_models:
            if time.time() - started_ts > budget_s:
                attempts.append({"engine": eng, "model": str(use_model or "default"), "error": f"overall deadline exceeded ({budget_s:.0f}s budget)"})
                _emit_event(f"[{run_id}] DEADLINE budget={budget_s:.0f}s")
                deadline_hit = True
                break
            model_label = str(use_model or "default")
            _update_run_state(
                run_id,
                {
                    "engine": eng,
                    "model": model_label,
                    "task": resolved_task,
                    "agentic": agentic,
                    "workdir": workdir,
                    "started_ts": started_ts,
                    "status": "running",
                    "prompt_preview": preview,
                },
            )
            _emit_event(f"[{run_id}] TRY engine={eng} model={model_label}")
            try:
                if eng == "deepai":
                    res = (
                        ask_deepai_agentic(prompt, use_model, workdir, timeout=timeout)
                        if agentic
                        else ask_deepai_http(prompt, use_model, timeout=timeout)
                    )
                elif eng == "opencode":
                    res = ask_opencode(prompt, use_model, workdir, timeout=timeout, agentic=agentic)
                elif eng == "copilot":
                    res = ask_copilot(prompt, use_model, workdir, agentic=agentic, timeout=timeout)
                elif eng == "freellmapi":
                    res = ask_freellmapi(prompt, use_model, timeout=timeout)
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
                        "prompt_preview": preview,
                    },
                )
                _emit_event(
                    f"[{run_id}] DONE engine={res.get('engine', eng)} route={model_label} "
                    f"model={res.get('model', model_label)} elapsed={elapsed}s"
                )
                return res
            except Exception as exc:
                err_str = str(exc)
                attempts.append({"engine": eng, "model": model_label, "error": err_str})
                _emit_event(f"[{run_id}] FAILOVER engine={eng} model={model_label} err={err_str[:120]}")
                if (
                    "unreachable" in err_str
                    or "missing apiKey" in err_str
                    or "not found" in err_str
                    or "WinError 10061" in err_str
                    or "Connection refused" in err_str
                    or "timed out" in err_str.lower()
                    or "deadline" in err_str.lower()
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
            "elapsed_s": elapsed,
            "prompt_preview": preview,
        },
    )
    _emit_event(f"[{run_id}] ERROR engine={engine} elapsed={elapsed}s")
    return {"ok": False, "run_id": run_id, "elapsed_s": elapsed, "engine": engine, "attempts": attempts}


# ---------------------------------------------------------------------------
# Sessions & Reports Inspection (`sessions`)
# ---------------------------------------------------------------------------

def list_opencode_sessions(limit: int = 10, session_id: str | None = None) -> dict[str, Any]:
    auth_hdr = _get_opencode_auth_header()
    if not auth_hdr:
        return {"ok": False, "error": "OpenCode service.json unavailable"}
    headers = {"Authorization": auth_hdr, "Accept": "application/json"}
    try:
        if session_id:
            import urllib.parse as _up
            _sid = _up.quote(str(session_id), safe="")
            _, detail = _http_json(f"{OPENCODE_DEFAULT_URL}/api/session/{_sid}", headers=headers, timeout=5.0)
            _, msgs = _http_json(
                f"{OPENCODE_DEFAULT_URL}/api/session/{_sid}/message?limit={limit}",
                headers=headers,
                timeout=5.0,
            )
            return {"ok": True, "session": detail.get("data", detail), "messages": msgs.get("data", [])}
        _, data = _http_json(f"{OPENCODE_DEFAULT_URL}/api/session?limit={limit}", headers=headers, timeout=5.0)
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
            for r in rows
        ]
        return {"ok": True, "count": len(summary), "sessions": summary}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def list_deepai_sessions(limit: int = 10, session_id: str | None = None) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for root in DEEPAI_SESSION_ROOTS:
        if not root.exists():
            continue
        for fp in root.rglob("*.jsonl"):
            if session_id and session_id not in fp.name:
                continue
            try:
                stat = fp.stat()
                first_line = ""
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
        def _tail_rec(l: str) -> object:
            if l.startswith("{"):
                try:
                    return json.loads(l)
                except Exception:
                    return l
            return l
        out["tail_records"] = [_tail_rec(l) for l in tail_lines]
    if DEEPAI_OWNERSHIP_PATH.exists() and not session_id:
        try:
            own = json.loads(DEEPAI_OWNERSHIP_PATH.read_text(encoding="utf-8", errors="replace"))
            owners = own.get("owners", {})
            out["desktop_threads"] = [
                {"thread_id": k, "revision": v.get("observedRevision")}
                for k, v in list(owners.items())[:limit]
                if isinstance(v, dict)
            ]
        except Exception:
            pass
    return out


def list_copilot_sessions(limit: int = 10, session_id: str | None = None) -> dict[str, Any]:
    if not COPILOT_SESSION_DB_PATH.exists():
        return {"ok": False, "error": f"{COPILOT_SESSION_DB_PATH} not found"}
    try:
        con = sqlite3.connect(f"file:{COPILOT_SESSION_DB_PATH}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        try:
            if session_id:
                sess = con.execute(
                    "SELECT id, cwd, repository, branch, summary, created_at, updated_at "
                    "FROM sessions WHERE id = ?",
                    (session_id,),
                ).fetchone()
                turns = con.execute(
                    "SELECT turn_index, user_message, assistant_response, timestamp "
                    "FROM turns WHERE session_id = ? ORDER BY turn_index DESC LIMIT ?",
                    (session_id, limit),
                ).fetchall()
                usage = con.execute(
                    "SELECT turn_index, model, input_tokens, output_tokens, cache_read_tokens, "
                    "request_multiplier, duration_ms FROM assistant_usage_events "
                    "WHERE session_id = ? ORDER BY id DESC LIMIT ?",
                    (session_id, limit),
                ).fetchall()
                return {
                    "ok": True,
                    "session": dict(sess) if sess else None,
                    "turns": [dict(r) for r in reversed(turns)],
                    "usage_events": [dict(r) for r in reversed(usage)],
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


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Vex Unified Fleet Dispatcher (FreeLLMAPI / DeepAI Code / OpenCode / Copilot CLI)"
    )
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("health", help="Check live status and available models across all 4 engines")
    stat_p = sub.add_parser("status", help="Show active running workers, engine counts, and recent events")
    stat_p.add_argument("--limit", type=int, default=15)

    ask_p = sub.add_parser("ask", help="Run a completion or agentic task with automatic failover")
    ask_p.add_argument("--engine", choices=["auto", "deepai", "opencode", "copilot", "freellmapi"], default="auto")
    ask_p.add_argument(
        "--model",
        default=None,
        help="Model or route ID (e.g. auto:vex-code-elite, auto:vex-turbo, auto:best-free-pool, nemotron-3-ultra-550b)",
    )
    ask_p.add_argument(
        "--task",
        choices=["auto", "quick", "code", "deep", "review"],
        default="auto",
        help="Task tier for route/model selection (default: auto-classified from prompt)",
    )
    ask_p.add_argument("--prompt", required=True, help="Prompt text")
    ask_p.add_argument("--workdir", default=".", help="Working directory for CLI engines")
    ask_p.add_argument("--agentic", action="store_true", help="Enable agentic tool execution for DeepAI / Copilot CLI")
    ask_p.add_argument("--no-failover", action="store_true", help="Disable automatic FreeLLMAPI failover")
    ask_p.add_argument("--no-freellmapi", action="store_true", help="Hard-block FreeLLMAPI engine and freellmapi/* models")
    ask_p.add_argument("--timeout", type=float, default=90.0, help="Request timeout in seconds")
    ask_p.add_argument("--raw-text", action="store_true", help="Print only response text on success")

    sess_p = sub.add_parser("sessions", help="List or inspect recent OpenCode, DeepAI Code, & Copilot CLI sessions")
    sess_p.add_argument("--engine", choices=["all", "opencode", "deepai", "copilot"], default="all")
    sess_p.add_argument("--limit", type=int, default=10)
    sess_p.add_argument("--session-id", default=None, help="Inspect details/messages for a specific session ID")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "health":
        report = {
            "freellmapi": check_freellmapi_health(),
            "deepai": check_deepai_health(),
            "opencode": check_opencode_health(),
            "copilot": check_copilot_health(),
        }
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0 if all(v.get("status") == "healthy" for v in report.values()) else 1

    if args.command == "status":
        print(json.dumps(get_fleet_status(events_limit=args.limit), indent=2, ensure_ascii=False))
        return 0

    if args.command == "ask":
        res = dispatch_ask(
            engine=args.engine,
            model=args.model,
            prompt=args.prompt,
            workdir=args.workdir,
            agentic=args.agentic,
            failover=not args.no_failover,
            timeout=args.timeout,
            task=args.task,
            no_freellmapi=args.no_freellmapi,
        )
        if args.raw_text and res.get("ok"):
            print(res.get("text", ""))
        else:
            print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res.get("ok") else 1

    if args.command == "sessions":
        out: dict[str, Any] = {}
        if args.engine in ("all", "opencode"):
            out["opencode"] = list_opencode_sessions(limit=args.limit, session_id=args.session_id)
        if args.engine in ("all", "deepai"):
            out["deepai"] = list_deepai_sessions(limit=args.limit, session_id=args.session_id)
        if args.engine in ("all", "copilot"):
            out["copilot"] = list_copilot_sessions(limit=args.limit, session_id=args.session_id)
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
