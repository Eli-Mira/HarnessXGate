#!/usr/bin/env python3
"""HarnessXGate v2 Core Router Facade — decomposed, zero-dependency multi-engine dispatcher.

Clean modular architecture (all public symbols re-exported here for backward compatibility):
  - `classifier.py`: task classification, task ladders, Brain profiles, rate-limit detection
  - `catalog.py`:    live model discovery, cooldown filtering, adaptive telemetry engine ranking
  - `drivers.py`:    OpenCode, Copilot CLI, FreeLLMAPI (+ SSE stream), DeepAI Code, Ollama drivers
  - `router.py`:     runtime paths, SQLite WAL state/event mirror, Brain & failover orchestration
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import pathlib
import sqlite3
import sys
import threading
import time
import uuid
from collections.abc import Iterator
from typing import Any

from harnessxgate import catalog, classifier, drivers
from harnessxgate.classifier import (  # noqa: F401
    COPILOT_MODEL_FALLBACKS,
    DEEPAI_TASK_LADDERS,
    DEFAULT_BRAIN_PROFILES,
    FREELLMAPI_TASK_LADDERS,
    FREELLMAPI_TASK_MODELS,
    OPENCODE_FREE_MODELS,
    OPENCODE_STRONG_MODELS,
    OPENCODE_TASK_CURATED_LADDERS,
    OPENCODE_TASK_LADDERS,
    classify_task,
    get_task_routing_profiles,
)
from harnessxgate.classifier import env_number as _env_number
from harnessxgate.classifier import is_rate_limit_error as _is_rate_limit_error
from harnessxgate.drivers import (  # noqa: F401
    _deepai_models_candidates,
    _detect_wsl_opencode,
    _env_path,
    _get_freellmapi_key,
    _get_freellmapi_url,
    _get_ollama_url,
    _get_opencode_service_auth,
    _http_json,
    _http_opener,
    _probe_deepai_configs,
    _probe_deepai_transport,
    _read_env_files,
    _resolve_copilot_bin,
    _resolve_copilot_cmd,
    _resolve_deepai_cli,
    _resolve_opencode_runtime,
    _select_live_deepai,
    _tcp_alive,
    _win_to_wsl_path,
    _wsl_distro,
    _wsl_home,
    _wsl_unc,
    ask_copilot,
    ask_deepai_agentic,
    ask_deepai_http,
    ask_freellmapi,
    ask_ollama,
    ask_opencode,
    check_all_health,
    check_copilot_health,
    check_deepai_health,
    check_freellmapi_health,
    check_ollama_health,
    check_opencode_health,
    list_copilot_sessions,
    list_deepai_sessions,
    list_opencode_sessions,
    list_sessions,
    start_deepai_server,
    start_opencode_service,
    stream_freellmapi,
)
from harnessxgate.store import FleetStore

logger = logging.getLogger("harnessxgate.router")

# ---------------------------------------------------------------------------
# Portable Paths & Runtime Store
# ---------------------------------------------------------------------------

HOME_DIR = pathlib.Path(os.environ.get("HARNESSXGATE_HOME") or (pathlib.Path.home() / ".harnessxgate"))
STATE_PATH = HOME_DIR / "fleet_state.json"
EVENTS_LOG_PATH = HOME_DIR / "fleet_events.log"
CONFIG_PATH = HOME_DIR / "config.json"
EVENTS_MAX_BYTES = 2_000_000

FREELLMAPI_ATTEMPT_TIMEOUT_S = 45.0
FREELLMAPI_FAILURE_COOLDOWN_S = 60.0
FREELLMAPI_RATE_LIMIT_COOLDOWN_S = 120.0
FAST_FALLBACK_ATTEMPT_TIMEOUT_S = _env_number("HARNESSXGATE_FAST_ATTEMPT_TIMEOUT_S", 45.0)
FAST_FALLBACK_MAX_ATTEMPTS = int(_env_number("HARNESSXGATE_FAST_MAX_ATTEMPTS", 0))

_STATE_LOCK = threading.RLock()
_LOCK_LOCAL = threading.local()
_STORES: dict[str, FleetStore] = {}

_opencode_ladder = classifier.build_opencode_ladder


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


@contextlib.contextmanager
def _state_file_lock() -> Iterator[None]:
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

            fcntl.flock(fd, fcntl.LOCK_EX)  # type: ignore[attr-defined]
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

                fcntl.flock(fd, fcntl.LOCK_UN)  # type: ignore[attr-defined]
        except OSError as exc:
            logger.debug("State file unlock failed: %s", exc)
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


def ensure_home() -> pathlib.Path:
    HOME_DIR.mkdir(parents=True, exist_ok=True)
    return HOME_DIR


def load_user_config() -> dict[str, Any]:
    if not CONFIG_PATH.exists():
        return {}
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8", errors="replace"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError) as exc:
        logger.debug("Could not load user config %s: %s", CONFIG_PATH, exc)
        return {}


def save_user_config(cfg: dict[str, Any]) -> pathlib.Path:
    ensure_home()
    tmp = _unique_tmp(CONFIG_PATH)
    tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError as exc:
        logger.debug("chmod 0600 skipped on tmp config: %s", exc)
    tmp.replace(CONFIG_PATH)
    try:
        os.chmod(CONFIG_PATH, 0o600)
    except OSError as exc:
        logger.debug("chmod 0600 skipped on config: %s", exc)
    return CONFIG_PATH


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


# ---------------------------------------------------------------------------
# Live State Registry (SQLite WAL + Legacy JSON/Log Mirror)
# ---------------------------------------------------------------------------

def _emit_event(msg: str) -> None:
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    try:
        get_store().append_event(line)
    except (sqlite3.Error, OSError) as exc:
        logger.debug("Failed appending event to SQLite: %s", exc)
    try:
        with _state_file_lock():
            try:
                if EVENTS_LOG_PATH.exists() and EVENTS_LOG_PATH.stat().st_size > EVENTS_MAX_BYTES:
                    EVENTS_LOG_PATH.replace(EVENTS_LOG_PATH.with_suffix(".log.1"))
            except OSError as exc:
                logger.debug("Event log rotation skipped: %s", exc)
            EVENTS_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            with EVENTS_LOG_PATH.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
    except OSError as exc:
        logger.debug("Event log file write skipped: %s", exc)
    try:
        sys.stderr.write(line + "\n")
        sys.stderr.flush()
    except OSError:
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
    except (sqlite3.Error, OSError) as exc:
        logger.debug("State JSON mirror skipped: %s", exc)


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
    """Return live status as a pure read (polling never takes a write lock)."""
    st = get_store().get_status(events_limit=events_limit, recent_limit=20, ttl_s=_stale_ttl_s())
    if not st["recent_events"] and EVENTS_LOG_PATH.exists():
        try:
            st["recent_events"] = EVENTS_LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()[-events_limit:]
        except OSError as exc:
            logger.debug("Could not read fallback events log: %s", exc)
    return st


def clear_events() -> None:
    get_store().clear_events()
    with _state_file_lock():
        EVENTS_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        EVENTS_LOG_PATH.write_text("", encoding="utf-8")


# ---------------------------------------------------------------------------
# Catalog, Adaptive Ranking & Failover Orchestration
# ---------------------------------------------------------------------------

def refresh_model_catalog(health: dict[str, Any] | None = None) -> dict[str, Any]:
    return catalog.refresh_model_catalog(
        store=get_store(),
        health=health,
        check_all_health_fn=check_all_health,
        resolve_opencode_runtime_fn=_resolve_opencode_runtime,
        brain_profiles_fn=get_brain_profiles,
    )


def get_live_models(engine: str | None = None) -> list[dict[str, Any]]:
    return get_store().list_catalog(engine=engine, live_only=True)


def get_engine_telemetry(window_s: float = 86400.0) -> dict[str, dict[str, Any]]:
    return catalog.compute_engine_telemetry(get_store(), window_s=window_s)


def _models_for_engine(
    eng: str, requested_model: str | None, failover: bool, task: str = "code", *, respect_cooldowns: bool = True
) -> list[str | None]:
    return catalog.models_for_engine(
        eng, requested_model, failover, task=task, store=get_store(), respect_cooldowns=respect_cooldowns
    )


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
        order = catalog.rank_engines_adaptive(["opencode", "copilot", "freellmapi", "deepai", "ollama"], get_store())
    else:
        order = [engine]
        if failover and allow_cross_engine_failover:
            order.extend(fb for fb in ("freellmapi", "ollama") if fb not in order)
    if no_freellmapi:
        order = [e for e in order if e != "freellmapi"]
    _emit_event(
        f"[{run_id}] START task={resolved_task}"
        + (f"(from={task})" if task != resolved_task else "")
        + f" engine={engine} agentic={agentic} no_freellmapi={no_freellmapi} :: {preview}"
    )
    deadline_hit = attempt_cap_hit = False
    attempt_count = 0
    for idx, eng in enumerate(order):
        if deadline_hit or attempt_cap_hit:
            break
        candidates = _models_for_engine(eng, model if idx == 0 else None, failover, task=resolved_task)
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
            fast_timeout = FAST_FALLBACK_ATTEMPT_TIMEOUT_S
            attempt_timeout = timeout if (attempt_count == 0 or agentic or fast_timeout <= 0) else min(timeout, fast_timeout)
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
                    res = ask_freellmapi(prompt, use_model, timeout=min(attempt_timeout, FREELLMAPI_ATTEMPT_TIMEOUT_S), task=resolved_task)
                elif eng == "deepai":
                    res = ask_deepai_agentic(prompt, use_model, workdir, timeout=attempt_timeout) if agentic else ask_deepai_http(prompt, use_model, timeout=attempt_timeout)
                elif eng == "ollama":
                    res = ask_ollama(prompt, use_model, timeout=attempt_timeout)
                else:
                    raise ValueError(f"Unsupported engine: {eng}")
                elapsed = round(time.time() - started_ts, 2)
                res.update({"run_id": run_id, "elapsed_s": elapsed, "routed_task": resolved_task, "routed_route": model_label})
                if attempts:
                    res["failover_from"] = attempts
                _update_run_state(
                    run_id,
                    None,
                    finish={
                        "run_id": run_id, "ok": True, "engine": res.get("engine", eng), "model": res.get("model", model_label),
                        "task": resolved_task, "route": model_label, "elapsed_s": elapsed, "failovers": len(attempts),
                        "prompt_preview": preview, "reply_preview": _preview(str(res.get("text", "")), limit=240),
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
                            secs: float | None = FREELLMAPI_RATE_LIMIT_COOLDOWN_S if _is_rate_limit_error(err_str) else FREELLMAPI_FAILURE_COOLDOWN_S
                        else:
                            secs = 120.0 if _is_rate_limit_error(err_str) else None
                        if secs is not None:
                            get_store().set_model_cooldown(eng, str(use_model), secs, err_str)
                    except (sqlite3.Error, OSError) as cd_exc:
                        logger.debug("Could not persist model cooldown: %s", cd_exc)
                if any(tok in err_str.lower() for tok in ("unreachable", "missing apikey", "not found", "connection refused", "winerror 10061")):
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
    return {
        "ok": False,
        "run_id": run_id,
        "elapsed_s": elapsed,
        "engine": engine,
        "routed_task": resolved_task,
        "attempts": attempts,
        "error": attempts[-1]["error"][:400] if attempts else "All engines failed",
    }


def stream_ask(
    *,
    prompt: str,
    engine: str = "auto",
    model: str | None = None,
    workdir: str = ".",
    task: str = "auto",
    timeout: float = 120.0,
) -> Iterator[dict[str, Any]]:
    """Stream tokens over SSE when FreeLLMAPI is available, falling back seamlessly to `dispatch_ask`."""
    resolved_task = classify_task(prompt, agentic=False) if task == "auto" else task
    if engine in ("auto", "freellmapi") and drivers._get_freellmapi_key():
        try:
            yield from stream_freellmapi(prompt, model, timeout=min(timeout, FREELLMAPI_ATTEMPT_TIMEOUT_S), task=resolved_task)
            return
        except Exception as exc:
            logger.debug("Streaming fallback to dispatch_ask: %s", exc)
    res = dispatch_ask(
        prompt=prompt,
        engine=engine,
        model=model,
        workdir=workdir,
        failover=True,
        allow_cross_engine_failover=(engine == "auto"),
        timeout=timeout,
        task=resolved_task,
    )
    if res.get("ok"):
        yield {"type": "delta", "engine": res.get("engine"), "model": res.get("model"), "delta": str(res.get("text") or "")}
    yield {"type": "done", **res}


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
