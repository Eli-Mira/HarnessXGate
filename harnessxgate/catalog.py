#!/usr/bin/env python3
"""Live model catalog, cooldown filtering, and adaptive telemetry engine ranking (stdlib only)."""

from __future__ import annotations

import logging
import os
import sqlite3
import subprocess
from collections.abc import Callable
from typing import Any

from harnessxgate.classifier import (
    COPILOT_MODEL_FALLBACKS,
    DEEPAI_TASK_LADDERS,
    FREELLMAPI_TASK_LADDERS,
    OPENCODE_TASK_LADDERS,
    get_task_routing_profiles,
)
from harnessxgate.routing_profiles import routes_for_engine
from harnessxgate.store import FleetStore

logger = logging.getLogger("harnessxgate.catalog")


def models_for_engine(
    eng: str,
    requested_model: str | None,
    failover: bool,
    task: str = "code",
    *,
    store: FleetStore,
    respect_cooldowns: bool = True,
) -> list[str | None]:
    """Build the ordered candidate model list for one engine (profiles -> ladder -> live catalog -> cooldown filter)."""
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

    preferred: list[str | None] = list(routes_for_engine(task, eng))
    if preferred:
        ladder = preferred + [m for m in ladder if m not in preferred]

    try:
        live_rows = store.list_catalog(engine=eng, live_only=True)
        for row in live_rows:
            mid = row.get("model_id")
            if mid and mid not in ladder and not str(mid).startswith(("freellmapi/", "freemodel/")):
                ladder.append(str(mid))
    except (sqlite3.Error, OSError) as exc:
        logger.debug("Catalog read skipped for %s: %s", eng, exc)

    out: list[str | None] = [requested_model] if requested_model else []
    for candidate in ladder:
        if candidate not in out:
            out.append(candidate)

    if respect_cooldowns and len(out) > 1:
        ready = [m for m in out if m is None or not store.is_model_on_cooldown(eng, str(m))]
        if ready:
            return ready
    return out


def compute_engine_telemetry(store: FleetStore, *, window_s: float = 86400.0) -> dict[str, dict[str, Any]]:
    """Compute rolling success rate and p50 latency per engine from SQLite WAL runs."""
    try:
        return store.get_engine_telemetry(window_s=window_s)
    except (sqlite3.Error, OSError) as exc:
        logger.debug("Engine telemetry unavailable: %s", exc)
        return {}


def rank_engines_adaptive(
    base_order: list[str],
    store: FleetStore,
    *,
    min_samples: int = 3,
    window_s: float = 86400.0,
) -> list[str]:
    """Reorder `base_order` using rolling success-rate + latency telemetry when enough samples exist.

    Engines without `min_samples` recent runs keep their default priority score so fresh
    installs and unit tests preserve exact deterministic failover ordering.
    """
    if os.environ.get("HARNESSXGATE_ADAPTIVE_ROUTING", "1").strip() == "0":
        return list(base_order)
    telemetry = compute_engine_telemetry(store, window_s=window_s)
    if not any(int((telemetry.get(eng) or {}).get("total", 0)) >= min_samples for eng in base_order):
        return list(base_order)

    def _score(idx_eng: tuple[int, str]) -> tuple[float, int]:
        idx, eng = idx_eng
        stats = telemetry.get(eng)
        if not stats or int(stats.get("total", 0)) < min_samples:
            # Neutral baseline keeps untested engines ahead of known-failing ones
            return (0.75 - idx * 0.01, idx)
        rate = float(stats.get("success_rate", 0.0))
        p50 = float(stats.get("p50_elapsed_s") or 10.0)
        latency_bonus = 1.0 / (1.0 + max(0.0, p50) / 10.0)
        return (rate * 0.8 + latency_bonus * 0.2, -idx)

    ranked = sorted(enumerate(base_order), key=_score, reverse=True)
    return [eng for _, eng in ranked]


def refresh_model_catalog(
    *,
    store: FleetStore,
    health: dict[str, Any] | None,
    check_all_health_fn: Callable[[], dict[str, Any]],
    resolve_opencode_runtime_fn: Callable[[], dict[str, Any]],
    brain_profiles_fn: Callable[[], dict[str, dict[str, Any]]],
) -> dict[str, Any]:
    """Dynamically discover live models across all 5 engines and persist to SQLite WAL."""
    h = health or check_all_health_fn()
    summary: dict[str, int] = {}

    fl_models = h.get("freellmapi", {}).get("models") or []
    if fl_models:
        store.upsert_catalog_models("freellmapi", [{"model_id": m, "live": True} for m in fl_models])
        summary["freellmapi"] = len(fl_models)

    ol_models = h.get("ollama", {}).get("models") or []
    if ol_models:
        store.upsert_catalog_models("ollama", [{"model_id": m, "live": True} for m in ol_models])
        summary["ollama"] = len(ol_models)

    da_info = h.get("deepai", {})
    da_models = da_info.get("models") or []
    if da_models:
        paid = da_info.get("paid_theos_models") or {}
        store.upsert_catalog_models(
            "deepai",
            [
                {"model_id": m, "live": da_info.get("status") == "healthy", "meta": {"theos": paid.get(m, 0)}}
                for m in da_models
            ],
        )
        summary["deepai"] = len(da_models)

    cp_models = h.get("copilot", {}).get("observed_models") or []
    if cp_models:
        store.upsert_catalog_models("copilot", [{"model_id": m, "live": True} for m in cp_models])
        summary["copilot"] = len(cp_models)

    oc_info = h.get("opencode", {})
    if oc_info.get("status") == "healthy":
        rt = resolve_opencode_runtime_fn()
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
        except (OSError, subprocess.SubprocessError) as exc:
            logger.debug("OpenCode live model probe failed: %s", exc)
        if discovered_oc:
            store.upsert_catalog_models("opencode", [{"model_id": m, "live": True} for m in discovered_oc])
            summary["opencode"] = len(discovered_oc)

    return {
        "ok": True,
        "discovered_counts": summary,
        "catalog": store.list_catalog(),
        "telemetry": compute_engine_telemetry(store),
        "brain_profiles": brain_profiles_fn(),
        "task_profiles": get_task_routing_profiles(),
    }
