#!/usr/bin/env python3
"""HarnessXGate SQLite WAL runtime store (zero external dependencies).

Provides crash-safe concurrent persistence for:
  - active & recent fleet runs (with stale-run reaping)
  - structured event log
  - live model catalog & per-(engine, model) rate-limit cooldowns
  - autonomous projects & mission DAGs
  - "Needs Eli ONLY" escalation inbox
  - ECC-style persistent session instincts / project memory
"""

from __future__ import annotations

import contextlib
import json
import os
import pathlib
import sqlite3
import threading
import time
from typing import Any

_DB_LOCK = threading.RLock()

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    ok INTEGER,
    engine TEXT NOT NULL,
    model TEXT NOT NULL,
    task TEXT NOT NULL,
    route TEXT,
    agentic INTEGER NOT NULL DEFAULT 0,
    workdir TEXT,
    started_ts REAL NOT NULL,
    finished_ts REAL,
    elapsed_s REAL,
    failovers INTEGER NOT NULL DEFAULT 0,
    prompt_preview TEXT,
    reply_preview TEXT
);
CREATE INDEX IF NOT EXISTS idx_runs_status ON runs(status, started_ts DESC);
CREATE INDEX IF NOT EXISTS idx_runs_finished ON runs(finished_ts DESC);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    line TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS model_catalog (
    engine TEXT NOT NULL,
    model_id TEXT NOT NULL,
    live INTEGER NOT NULL DEFAULT 1,
    meta_json TEXT NOT NULL DEFAULT '{}',
    discovered_at REAL NOT NULL,
    cooldown_until REAL NOT NULL DEFAULT 0.0,
    last_error TEXT,
    PRIMARY KEY (engine, model_id)
);

CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    repo_path TEXT NOT NULL,
    target_branch TEXT NOT NULL,
    automerge_main INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'draft',
    context_brief TEXT NOT NULL DEFAULT '',
    meta_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS missions (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    title TEXT NOT NULL,
    prompt TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'coder',
    assigned_engine TEXT NOT NULL DEFAULT 'auto',
    assigned_model TEXT,
    assigned_skills_json TEXT NOT NULL DEFAULT '[]',
    depends_on_json TEXT NOT NULL DEFAULT '[]',
    scope_paths_json TEXT NOT NULL DEFAULT '[]',
    worktree_path TEXT,
    branch_name TEXT,
    status TEXT NOT NULL DEFAULT 'queued',
    tier INTEGER NOT NULL DEFAULT 0,
    repair_attempts INTEGER NOT NULL DEFAULT 0,
    max_repairs INTEGER NOT NULL DEFAULT 3,
    signoff_json TEXT NOT NULL DEFAULT '{}',
    result_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    FOREIGN KEY (project_id) REFERENCES projects(id)
);
CREATE INDEX IF NOT EXISTS idx_missions_project ON missions(project_id, status);

CREATE TABLE IF NOT EXISTS escalations (
    id TEXT PRIMARY KEY,
    project_id TEXT,
    mission_id TEXT,
    category TEXT NOT NULL,
    summary TEXT NOT NULL,
    details_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'open',
    resolution TEXT,
    created_at REAL NOT NULL,
    resolved_at REAL
);
CREATE INDEX IF NOT EXISTS idx_escalations_status ON escalations(status, created_at DESC);

CREATE TABLE IF NOT EXISTS instincts (
    id TEXT PRIMARY KEY,
    project_key TEXT NOT NULL,
    kind TEXT NOT NULL,
    summary TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 0.7,
    source TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_instincts_project ON instincts(project_key, confidence DESC);

CREATE TABLE IF NOT EXISTS qualifications (
    tool_name TEXT NOT NULL,
    version TEXT NOT NULL,
    qualified INTEGER NOT NULL DEFAULT 0,
    canary_json TEXT NOT NULL DEFAULT '{}',
    checked_at REAL NOT NULL,
    PRIMARY KEY (tool_name, version)
);
"""


def _default_db_path() -> pathlib.Path:
    home = pathlib.Path(os.environ.get("HARNESSXGATE_HOME") or (pathlib.Path.home() / ".harnessxgate"))
    return home / "fleet.db"


class FleetStore:
    """Thread-safe & process-safe SQLite WAL runtime store."""

    def __init__(self, db_path: pathlib.Path | str | None = None) -> None:
        self.db_path = pathlib.Path(db_path) if db_path is not None else _default_db_path()
        self._initialized = False

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(self.db_path), timeout=15.0, isolation_level=None)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
        con.execute("PRAGMA foreign_keys=ON")
        con.execute("PRAGMA busy_timeout=15000")
        if not self._initialized:
            con.executescript(_SCHEMA_SQL)
            try:
                os.chmod(self.db_path, 0o600)
            except OSError:
                pass
            self._initialized = True
        return con

    @contextlib.contextmanager
    def _tx(self):
        with _DB_LOCK:
            con = self._connect()
            try:
                con.execute("BEGIN IMMEDIATE")
                yield con
                con.execute("COMMIT")
            except Exception:
                try:
                    con.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                con.close()

    @contextlib.contextmanager
    def _read_tx(self):
        with _DB_LOCK:
            con = self._connect()
        try:
            con.execute("BEGIN DEFERRED")
            yield con
            con.execute("COMMIT")
        except Exception:
            try:
                con.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            con.close()

    # ------------------------------------------------------------------
    # Runs & Events
    # ------------------------------------------------------------------

    def upsert_active_run(self, run_id: str, entry: dict[str, Any]) -> None:
        started = _safe_float(entry.get("started_ts"), time.time())
        with self._tx() as con:
            con.execute(
                """
                INSERT INTO runs (
                    run_id, status, ok, engine, model, task, route, agentic, workdir,
                    started_ts, finished_ts, elapsed_s, failovers, prompt_preview, reply_preview
                ) VALUES (?, 'running', NULL, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, 0, ?, NULL)
                ON CONFLICT(run_id) DO UPDATE SET
                    status='running',
                    engine=excluded.engine,
                    model=excluded.model,
                    task=excluded.task,
                    route=excluded.route,
                    agentic=excluded.agentic,
                    workdir=excluded.workdir,
                    started_ts=excluded.started_ts,
                    prompt_preview=excluded.prompt_preview
                """,
                (
                    run_id,
                    str(entry.get("engine", "unknown")),
                    str(entry.get("model", "default")),
                    str(entry.get("task", "code")),
                    str(entry.get("route", entry.get("model", "default"))),
                    1 if entry.get("agentic") else 0,
                    str(entry.get("workdir", ".")),
                    started,
                    str(entry.get("prompt_preview", "")),
                ),
            )

    def finish_run(self, run_id: str, finish: dict[str, Any]) -> None:
        now = time.time()
        ok_int = 1 if finish.get("ok") else 0
        with self._tx() as con:
            row = con.execute("SELECT started_ts, agentic, workdir FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            started = float(row["started_ts"]) if row else now
            agentic = int(row["agentic"]) if row else (1 if finish.get("agentic") else 0)
            workdir = str(row["workdir"]) if row else str(finish.get("workdir", "."))
            con.execute(
                """
                INSERT INTO runs (
                    run_id, status, ok, engine, model, task, route, agentic, workdir,
                    started_ts, finished_ts, elapsed_s, failovers, prompt_preview, reply_preview
                ) VALUES (?, 'done', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    status='done',
                    ok=excluded.ok,
                    engine=excluded.engine,
                    model=excluded.model,
                    task=excluded.task,
                    route=excluded.route,
                    finished_ts=excluded.finished_ts,
                    elapsed_s=excluded.elapsed_s,
                    failovers=excluded.failovers,
                    prompt_preview=excluded.prompt_preview,
                    reply_preview=excluded.reply_preview
                """,
                (
                    run_id,
                    ok_int,
                    str(finish.get("engine", "unknown")),
                    str(finish.get("model", "unknown")),
                    str(finish.get("task", "code")),
                    str(finish.get("route", finish.get("model", "unknown"))),
                    agentic,
                    workdir,
                    started,
                    now,
                    _safe_float(finish.get("elapsed_s"), round(max(0.0, now - started), 2)),
                    int(finish.get("failovers", 0)),
                    str(finish.get("prompt_preview", "")),
                    str(finish.get("reply_preview", "")),
                ),
            )

    def reap_stale_runs(self, ttl_s: float) -> list[str]:
        now = time.time()
        reaped: list[str] = []
        with self._tx() as con:
            rows = con.execute("SELECT run_id, started_ts FROM runs WHERE status = 'running'").fetchall()
            for r in rows:
                started = _safe_float(r["started_ts"], now)
                if now - started > ttl_s:
                    con.execute(
                        """
                        UPDATE runs
                        SET status='done', ok=0, finished_ts=?, elapsed_s=?,
                            reply_preview='[reaped: stale run exceeded TTL]'
                        WHERE run_id=?
                        """,
                        (now, round(max(0.0, now - started), 2), r["run_id"]),
                    )
                    reaped.append(str(r["run_id"]))
        return reaped

    def append_event(self, line: str, *, max_rows: int = 2000) -> None:
        with self._tx() as con:
            con.execute("INSERT INTO events (ts, line) VALUES (?, ?)", (time.time(), line))
            con.execute(
                "DELETE FROM events WHERE id <= (SELECT COALESCE(MAX(id), 0) - ? FROM events)",
                (max_rows,),
            )

    def clear_events(self) -> None:
        with self._tx() as con:
            con.execute("DELETE FROM events")

    def get_engine_telemetry(self, *, window_s: float = 86400.0) -> dict[str, dict[str, Any]]:
        """Aggregate rolling success rate and median (p50) latency per engine from completed runs."""
        cutoff = time.time() - max(60.0, window_s)
        with self._read_tx() as con:
            rows = con.execute(
                """
                SELECT engine, ok, elapsed_s
                FROM runs
                WHERE status = 'done' AND COALESCE(finished_ts, started_ts) >= ?
                """,
                (cutoff,),
            ).fetchall()
        grouped: dict[str, list[tuple[bool, float]]] = {}
        for row in rows:
            eng = str(row["engine"] or "unknown")
            if eng in ("auto", "unknown"):
                continue
            grouped.setdefault(eng, []).append((bool(row["ok"]), _safe_float(row["elapsed_s"], 0.0)))
        out: dict[str, dict[str, Any]] = {}
        for eng, samples in grouped.items():
            total = len(samples)
            ok_cnt = sum(1 for ok_flag, _ in samples if ok_flag)
            ok_latencies = sorted(lat for ok_flag, lat in samples if ok_flag and lat > 0)
            p50 = ok_latencies[len(ok_latencies) // 2] if ok_latencies else None
            out[eng] = {
                "total": total,
                "ok": ok_cnt,
                "success_rate": round(ok_cnt / total, 3) if total else 0.0,
                "p50_elapsed_s": round(p50, 2) if p50 is not None else None,
            }
        return out

    def get_status(self, *, events_limit: int = 30, recent_limit: int = 20, ttl_s: float = 900.0) -> dict[str, Any]:
        now = time.time()
        cutoff = now - ttl_s
        with self._read_tx() as con:
            active_rows = con.execute(
                "SELECT * FROM runs WHERE status = 'running' AND COALESCE(started_ts, 0) >= ? ORDER BY started_ts DESC",
                (cutoff,),
            ).fetchall()
            stale_count = con.execute(
                "SELECT COUNT(*) FROM runs WHERE status = 'running' AND COALESCE(started_ts, 0) < ?",
                (cutoff,),
            ).fetchone()[0]
            recent_rows = con.execute(
                "SELECT * FROM runs WHERE status != 'running' ORDER BY COALESCE(finished_ts, started_ts) DESC LIMIT ?",
                (recent_limit,),
            ).fetchall()
            ev_rows = con.execute(
                "SELECT line FROM events ORDER BY id DESC LIMIT ?",
                (events_limit,),
            ).fetchall()

        active_runs: list[dict[str, Any]] = []
        by_engine: dict[str, int] = {}
        for r in active_rows:
            rec = dict(r)
            rec["agentic"] = bool(rec.get("agentic"))
            rec["elapsed_s"] = round(max(0.0, now - _safe_float(rec.get("started_ts"), now)), 1)
            active_runs.append(rec)
            eng = str(rec.get("engine", "unknown"))
            by_engine[eng] = by_engine.get(eng, 0) + 1

        recent_runs: list[dict[str, Any]] = []
        for r in recent_rows:
            rec = dict(r)
            rec["ok"] = bool(rec.get("ok"))
            rec["agentic"] = bool(rec.get("agentic"))
            recent_runs.append(rec)

        return {
            "ok": True,
            "active_count": len(active_runs),
            "stale_count": stale_count,
            "by_engine": by_engine,
            "active_runs": active_runs,
            "recent_runs": recent_runs,
            "recent_events": [str(r["line"]) for r in reversed(ev_rows)],
        }

    # ------------------------------------------------------------------
    # Model Catalog & Cooldowns
    # ------------------------------------------------------------------

    def upsert_catalog_models(self, engine: str, models: list[dict[str, Any]]) -> None:
        now = time.time()
        seen_ids: set[str] = set()
        with self._tx() as con:
            for item in models:
                mid = str(item.get("model_id") or "").strip()
                if not mid:
                    continue
                seen_ids.add(mid)
                meta = json.dumps(item.get("meta") or {}, ensure_ascii=False)
                live = 1 if item.get("live", True) else 0
                con.execute(
                    """
                    INSERT INTO model_catalog (engine, model_id, live, meta_json, discovered_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(engine, model_id) DO UPDATE SET
                        live=excluded.live,
                        meta_json=excluded.meta_json,
                        discovered_at=excluded.discovered_at
                    """,
                    (engine, mid, live, meta, now),
                )
            if seen_ids:
                placeholders = ",".join("?" for _ in seen_ids)
                # Placeholders are literal '?' tokens; values bound via params.
                con.execute(
                    f"UPDATE model_catalog SET live=0 WHERE engine=? AND model_id NOT IN ({placeholders})",  # nosec B608
                    (engine, *seen_ids),
                )

    def set_model_cooldown(self, engine: str, model_id: str, cooldown_s: float, error: str = "") -> None:
        until = time.time() + max(1.0, cooldown_s)
        with self._tx() as con:
            con.execute(
                """
                INSERT INTO model_catalog (engine, model_id, live, meta_json, discovered_at, cooldown_until, last_error)
                VALUES (?, ?, 1, '{}', ?, ?, ?)
                ON CONFLICT(engine, model_id) DO UPDATE SET
                    cooldown_until=excluded.cooldown_until,
                    last_error=excluded.last_error
                """,
                (engine, model_id, time.time(), until, error[:300]),
            )

    def is_model_on_cooldown(self, engine: str, model_id: str) -> bool:
        now = time.time()
        with self._tx() as con:
            row = con.execute(
                "SELECT cooldown_until FROM model_catalog WHERE engine=? AND model_id=?",
                (engine, model_id),
            ).fetchone()
        return bool(row and float(row["cooldown_until"]) > now)

    def list_catalog(self, engine: str | None = None, *, live_only: bool = False) -> list[dict[str, Any]]:
        now = time.time()
        clauses: list[str] = []
        params: list[Any] = []
        if engine:
            clauses.append("engine=?")
            params.append(engine)
        if live_only:
            clauses.append("live=1")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._tx() as con:
            # Clauses are static literals; all values are bound via params.
            rows = con.execute(
                f"SELECT * FROM model_catalog {where} ORDER BY engine ASC, live DESC, model_id ASC",  # nosec B608
                params,
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            rec = dict(r)
            rec["live"] = bool(rec["live"])
            rec["meta"] = _safe_json_loads(rec.pop("meta_json", "{}"), {})
            cd = float(rec.get("cooldown_until") or 0.0)
            rec["on_cooldown"] = cd > now
            rec["cooldown_remaining_s"] = round(max(0.0, cd - now), 1)
            out.append(rec)
        return out

    # ------------------------------------------------------------------
    # Projects, Missions & Escalations
    # ------------------------------------------------------------------

    def upsert_project(self, project: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        pid = str(project["id"])
        with self._tx() as con:
            existing = con.execute("SELECT created_at FROM projects WHERE id=?", (pid,)).fetchone()
            created = float(existing["created_at"]) if existing else now
            con.execute(
                """
                INSERT INTO projects (
                    id, name, repo_path, target_branch, automerge_main,
                    status, context_brief, meta_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name=excluded.name,
                    repo_path=excluded.repo_path,
                    target_branch=excluded.target_branch,
                    automerge_main=excluded.automerge_main,
                    status=excluded.status,
                    context_brief=excluded.context_brief,
                    meta_json=excluded.meta_json,
                    updated_at=excluded.updated_at
                """,
                (
                    pid,
                    str(project["name"]),
                    str(project["repo_path"]),
                    str(project.get("target_branch", f"hxg/stage/{pid}")),
                    1 if project.get("automerge_main") else 0,
                    str(project.get("status", "draft")),
                    str(project.get("context_brief", "")),
                    json.dumps(project.get("meta") or {}, ensure_ascii=False),
                    created,
                    now,
                ),
            )
        return self.get_project(pid) or project

    def get_project(self, project_id: str) -> dict[str, Any] | None:
        with self._tx() as con:
            row = con.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
        if not row:
            return None
        rec = dict(row)
        rec["automerge_main"] = bool(rec["automerge_main"])
        rec["meta"] = _safe_json_loads(rec.pop("meta_json", "{}"), {})
        return rec

    def list_projects(self) -> list[dict[str, Any]]:
        with self._tx() as con:
            rows = con.execute("SELECT * FROM projects ORDER BY updated_at DESC").fetchall()
        out = []
        for row in rows:
            rec = dict(row)
            rec["automerge_main"] = bool(rec["automerge_main"])
            rec["meta"] = _safe_json_loads(rec.pop("meta_json", "{}"), {})
            out.append(rec)
        return out

    def upsert_mission(self, mission: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        mid = str(mission["id"])
        with self._tx() as con:
            existing = con.execute("SELECT created_at FROM missions WHERE id=?", (mid,)).fetchone()
            created = float(existing["created_at"]) if existing else now
            con.execute(
                """
                INSERT INTO missions (
                    id, project_id, title, prompt, role, assigned_engine, assigned_model,
                    assigned_skills_json, depends_on_json, scope_paths_json,
                    worktree_path, branch_name, status, tier, repair_attempts, max_repairs,
                    signoff_json, result_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    title=excluded.title,
                    prompt=excluded.prompt,
                    role=excluded.role,
                    assigned_engine=excluded.assigned_engine,
                    assigned_model=excluded.assigned_model,
                    assigned_skills_json=excluded.assigned_skills_json,
                    depends_on_json=excluded.depends_on_json,
                    scope_paths_json=excluded.scope_paths_json,
                    worktree_path=excluded.worktree_path,
                    branch_name=excluded.branch_name,
                    status=excluded.status,
                    tier=excluded.tier,
                    repair_attempts=excluded.repair_attempts,
                    max_repairs=excluded.max_repairs,
                    signoff_json=excluded.signoff_json,
                    result_json=excluded.result_json,
                    updated_at=excluded.updated_at
                """,
                (
                    mid,
                    str(mission["project_id"]),
                    str(mission["title"]),
                    str(mission["prompt"]),
                    str(mission.get("role", "coder")),
                    str(mission.get("assigned_engine", "auto")),
                    mission.get("assigned_model"),
                    json.dumps(mission.get("assigned_skills") or [], ensure_ascii=False),
                    json.dumps(mission.get("depends_on") or [], ensure_ascii=False),
                    json.dumps(mission.get("scope_paths") or [], ensure_ascii=False),
                    mission.get("worktree_path"),
                    mission.get("branch_name"),
                    str(mission.get("status", "queued")),
                    int(mission.get("tier", 0)),
                    int(mission.get("repair_attempts", 0)),
                    int(mission.get("max_repairs", 3)),
                    json.dumps(mission.get("signoff") or {}, ensure_ascii=False),
                    json.dumps(mission.get("result") or {}, ensure_ascii=False),
                    created,
                    now,
                ),
            )
        return self.get_mission(mid) or mission

    def get_mission(self, mission_id: str) -> dict[str, Any] | None:
        with self._tx() as con:
            row = con.execute("SELECT * FROM missions WHERE id=?", (mission_id,)).fetchone()
        return _decode_mission_row(row) if row else None

    def list_missions(self, project_id: str | None = None, status: str | None = None) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if project_id:
            clauses.append("project_id=?")
            params.append(project_id)
        if status:
            clauses.append("status=?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._tx() as con:
            # Clauses are static literals; all values are bound via params.
            rows = con.execute(
                f"SELECT * FROM missions {where} ORDER BY created_at ASC",  # nosec B608
                params,
            ).fetchall()
        return [_decode_mission_row(r) for r in rows]

    def create_escalation(
        self,
        *,
        escalation_id: str,
        category: str,
        summary: str,
        project_id: str | None = None,
        mission_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = time.time()
        with self._tx() as con:
            con.execute(
                """
                INSERT INTO escalations (
                    id, project_id, mission_id, category, summary, details_json, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'open', ?)
                """,
                (
                    escalation_id,
                    project_id,
                    mission_id,
                    category,
                    summary,
                    json.dumps(details or {}, ensure_ascii=False),
                    now,
                ),
            )
        return self.get_escalation(escalation_id) or {"id": escalation_id, "status": "open"}

    def get_escalation(self, escalation_id: str) -> dict[str, Any] | None:
        with self._tx() as con:
            row = con.execute("SELECT * FROM escalations WHERE id=?", (escalation_id,)).fetchone()
        if not row:
            return None
        rec = dict(row)
        rec["details"] = _safe_json_loads(rec.pop("details_json", "{}"), {})
        return rec

    def resolve_escalation(self, escalation_id: str, resolution: str) -> dict[str, Any] | None:
        with self._tx() as con:
            con.execute(
                "UPDATE escalations SET status='resolved', resolution=?, resolved_at=? WHERE id=?",
                (resolution, time.time(), escalation_id),
            )
        return self.get_escalation(escalation_id)

    def list_escalations(self, status: str | None = "open") -> list[dict[str, Any]]:
        with self._tx() as con:
            if status:
                rows = con.execute(
                    "SELECT * FROM escalations WHERE status=? ORDER BY created_at DESC", (status,)
                ).fetchall()
            else:
                rows = con.execute("SELECT * FROM escalations ORDER BY created_at DESC").fetchall()
        out = []
        for r in rows:
            rec = dict(r)
            rec["details"] = _safe_json_loads(rec.pop("details_json", "{}"), {})
            out.append(rec)
        return out

    # ------------------------------------------------------------------
    # ECC Instincts & Tool Qualifications
    # ------------------------------------------------------------------

    def upsert_instinct(
        self,
        *,
        instinct_id: str,
        project_key: str,
        kind: str,
        summary: str,
        confidence: float = 0.7,
        source: str = "team",
    ) -> dict[str, Any]:
        now = time.time()
        with self._tx() as con:
            existing = con.execute("SELECT created_at FROM instincts WHERE id=?", (instinct_id,)).fetchone()
            created = float(existing["created_at"]) if existing else now
            con.execute(
                """
                INSERT INTO instincts (id, project_key, kind, summary, confidence, source, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    summary=excluded.summary,
                    confidence=excluded.confidence,
                    source=excluded.source,
                    updated_at=excluded.updated_at
                """,
                (instinct_id, project_key, kind, summary, float(confidence), source, created, now),
            )
            row = con.execute("SELECT * FROM instincts WHERE id=?", (instinct_id,)).fetchone()
        return dict(row) if row else {"id": instinct_id}

    def list_instincts(self, project_key: str | None = None, limit: int = 25) -> list[dict[str, Any]]:
        with self._tx() as con:
            if project_key:
                rows = con.execute(
                    "SELECT * FROM instincts WHERE project_key=? ORDER BY confidence DESC, updated_at DESC LIMIT ?",
                    (project_key, limit),
                ).fetchall()
            else:
                rows = con.execute(
                    "SELECT * FROM instincts ORDER BY updated_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [dict(r) for r in rows]

    def record_qualification(
        self, tool_name: str, version: str, qualified: bool, canary: dict[str, Any]
    ) -> dict[str, Any]:
        now = time.time()
        with self._tx() as con:
            con.execute(
                """
                INSERT INTO qualifications (tool_name, version, qualified, canary_json, checked_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(tool_name, version) DO UPDATE SET
                    qualified=excluded.qualified,
                    canary_json=excluded.canary_json,
                    checked_at=excluded.checked_at
                """,
                (tool_name, version, 1 if qualified else 0, json.dumps(canary, ensure_ascii=False), now),
            )
        return self.get_qualification(tool_name, version) or {
            "tool_name": tool_name,
            "version": version,
            "qualified": qualified,
        }

    def get_qualification(self, tool_name: str, version: str) -> dict[str, Any] | None:
        with self._tx() as con:
            row = con.execute(
                "SELECT * FROM qualifications WHERE tool_name=? AND version=?",
                (tool_name, version),
            ).fetchone()
        if not row:
            return None
        rec = dict(row)
        rec["qualified"] = bool(rec["qualified"])
        rec["canary"] = _safe_json_loads(rec.pop("canary_json", "{}"), {})
        return rec


def _safe_float(value: Any, fallback: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return fallback


def _safe_json_loads(raw: Any, fallback: Any) -> Any:
    if not isinstance(raw, str):
        return fallback
    try:
        return json.loads(raw)
    except Exception:
        return fallback


def _decode_mission_row(row: sqlite3.Row) -> dict[str, Any]:
    rec = dict(row)
    rec["assigned_skills"] = _safe_json_loads(rec.pop("assigned_skills_json", "[]"), [])
    rec["depends_on"] = _safe_json_loads(rec.pop("depends_on_json", "[]"), [])
    rec["scope_paths"] = _safe_json_loads(rec.pop("scope_paths_json", "[]"), [])
    rec["signoff"] = _safe_json_loads(rec.pop("signoff_json", "{}"), {})
    rec["result"] = _safe_json_loads(rec.pop("result_json", "{}"), {})
    return rec
