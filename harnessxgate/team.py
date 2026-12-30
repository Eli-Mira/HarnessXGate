#!/usr/bin/env python3
"""HarnessXGate Autonomous Team Orchestrator — Persistent DAG & Self-Repair.

Supports:
  - Host-driven OR Headless Dual-Brain planning & review (Neon + Sonnet Med)
  - Dynamic ECC agent & skill routing per mission (`skills.SkillPackRegistry`)
  - Parallel isolated git worktrees (`hxg/<project_id>/<mission_id>`)
  - Automated build/test verification + up to `max_repairs` self-repair loops
  - Autonomous Tier-1 cross-family sign-off & auto-merge to staging branch
  - "Needs Eli ONLY" escalation inbox for deadlocks, repairs, or conflicts
"""

from __future__ import annotations

import concurrent.futures
import json
import logging
import os
import pathlib
import re
import shutil
import subprocess
import uuid
from typing import Any

from harnessxgate import context_seeder, router, sandbox, skills

_LOG = logging.getLogger("harnessxgate.team")

ELI_ONLY_CATEGORIES = {
    "external_push_or_release",
    "brain_deadlock",
    "repair_exhausted",
    "security_violation",
    "destructive_or_credential_op",
    "product_ambiguity",
}

_REPO_MAP_IGNORE: frozenset[str] = frozenset(
    {
        ".git",
        ".hxg-worktrees",
        "__pycache__",
        "node_modules",
        ".build-venv",
        "dist",
        "build",
    }
)

_CONFLICT_MARKER_RE = re.compile(r"^(?:<{7}|={7}|>{7})(?:\s|$)", re.MULTILINE)
_MAX_AUTO_CONFLICT_FILES = 5


def _git(
    repo: pathlib.Path, *args: str, timeout: float = 30.0
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _safe_id(raw: str, prefix: str = "m") -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(raw).strip()).strip("-")
    if not cleaned or cleaned.startswith("-"):
        return f"{prefix}-{uuid.uuid4().hex[:8]}"
    return cleaned[:48]


def _safe_branch(branch: str, fallback: str) -> str:
    b = str(branch or "").strip()
    if not b or b.startswith("-") or ".." in b or any(ch.isspace() for ch in b):
        return fallback
    return b


def _slug(text: str, limit: int = 24) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "-", text.strip().lower()).strip("-")
    return (s or "item")[:limit]


def _build_repo_map(root: pathlib.Path, max_files: int = 80) -> str:
    """Build a compact, bounded repository file list for worker prompts."""
    if max_files <= 0 or not root.is_dir():
        return ""
    resolved_root = root.resolve()
    entries: list[str] = []
    truncated = False

    def _on_walk_error(exc: OSError) -> None:
        _LOG.debug("Skipping unreadable directory during repo map walk: %s", exc)

    try:
        for dirpath, dirnames, filenames in os.walk(
            resolved_root,
            topdown=True,
            onerror=_on_walk_error,
            followlinks=False,
        ):
            dirnames[:] = sorted(d for d in dirnames if d not in _REPO_MAP_IGNORE)
            current = pathlib.Path(dirpath)
            for fname in sorted(filenames):
                if len(entries) >= max_files:
                    truncated = True
                    break
                try:
                    rel = (current / fname).relative_to(resolved_root).as_posix()
                except ValueError:
                    continue
                entries.append(rel)
            if truncated:
                break
    except OSError as exc:
        _LOG.debug("Failed to build repository map for %s: %s", resolved_root, exc)
        return ""

    if not entries:
        return ""
    if truncated:
        entries.append(f"... (truncated at {max_files} files)")
    return "\n".join(entries)


def _ensure_worktree_excluded(repo: pathlib.Path) -> None:
    exclude = repo / ".git" / "info" / "exclude"
    if not exclude.parent.is_dir():
        return
    try:
        current = (
            exclude.read_text(encoding="utf-8", errors="replace")
            if exclude.exists()
            else ""
        )
        if ".hxg-worktrees/" not in current:
            with exclude.open("a", encoding="utf-8") as fh:
                if current and not current.endswith("\n"):
                    fh.write("\n")
                fh.write(".hxg-worktrees/\n")
    except OSError as exc:
        _LOG.debug("Could not update git exclude file %s: %s", exclude, exc)


def validate_dag(missions: list[dict[str, Any]]) -> list[str]:
    """Validate that mission dependencies exist and form an acyclic DAG."""
    by_id = {str(m["id"]): m for m in missions}
    errors: list[str] = []
    for m in missions:
        mid = str(m["id"])
        for dep in m.get("depends_on") or []:
            if dep == mid:
                errors.append(f"Mission {mid} depends on itself")
            elif dep not in by_id:
                errors.append(f"Mission {mid} references unknown dependency {dep}")
    if errors:
        return errors

    # Depth-first cycle check
    visiting: set[str] = set()
    visited: set[str] = set()

    def _dfs(node: str) -> bool:
        if node in visiting:
            return True
        if node in visited:
            return False
        visiting.add(node)
        for dep in by_id[node].get("depends_on") or []:
            if _dfs(str(dep)):
                return True
        visiting.remove(node)
        visited.add(node)
        return False

    for mid in by_id:
        if _dfs(mid):
            errors.append(f"Circular dependency detected involving mission {mid}")
            break
    return errors


# ---------------------------------------------------------------------------
# Project & Mission Management
# ---------------------------------------------------------------------------


def create_project(
    *,
    name: str,
    repo_path: str,
    target_branch: str | None = None,
    automerge_main: bool = False,
    context_brief: str = "",
    context_sources: list[str] | None = None,
    use_freellmapi_seed: bool = True,
) -> dict[str, Any]:
    pid = f"{_slug(name, 16)}-{uuid.uuid4().hex[:6]}"
    repo = pathlib.Path(repo_path).resolve()
    branch = _safe_branch(target_branch or f"hxg/stage/{pid}", f"hxg/stage/{pid}")
    if branch in ("main", "master") and not automerge_main:
        branch = f"hxg/stage/{pid}"

    brief = context_brief
    seed_report: dict[str, Any] | None = None
    if context_sources:
        seed_report = context_seeder.seed_project_context(
            context_sources, goal=name, use_freellmapi=use_freellmapi_seed
        )
        if seed_report.get("ok"):
            prefix = brief + "\n\n" if brief else ""
            brief = prefix + str(seed_report.get("brief") or "")

    seed_meta = (
        {
            "distiller": seed_report.get("distiller"),
            "sources_loaded": seed_report.get("sources_loaded"),
        }
        if seed_report
        else None
    )
    proj = router.get_store().upsert_project(
        {
            "id": pid,
            "name": name,
            "repo_path": str(repo),
            "target_branch": branch,
            "automerge_main": automerge_main,
            "status": "planned" if brief else "draft",
            "context_brief": brief,
            "meta": {"seed_report": seed_meta},
        }
    )
    return {"ok": True, "project": proj, "seed_report": seed_report}


def create_mission(
    *,
    project_id: str,
    title: str,
    prompt: str,
    role: str = "coder",
    depends_on: list[str] | None = None,
    scope_paths: list[str] | None = None,
    assigned_engine: str = "auto",
    assigned_model: str | None = None,
    assigned_skills: list[str] | None = None,
    tier: int = 0,
    max_repairs: int = 3,
    mission_id: str | None = None,
    registry: skills.SkillPackRegistry | None = None,
) -> dict[str, Any]:
    store = router.get_store()
    proj = store.get_project(project_id)
    if not proj:
        return {"ok": False, "error": f"Unknown project_id: {project_id}"}

    reg = registry or skills.SkillPackRegistry()
    bundle = reg.select_bundle_for_mission(
        title=title,
        prompt=prompt,
        role=role,
        explicit_skills=assigned_skills,
        max_skills=3,
    )
    resolved_skills = [s["name"] for s in bundle.get("skills", [])]
    # Pre-check scope paths for Tier-1 protected domains
    auto_tier = 1 if sandbox.detect_tier1_paths(scope_paths or []) else 0
    eff_tier = max(int(tier), auto_tier)

    mid = (
        _safe_id(mission_id, "m")
        if mission_id
        else f"m-{_slug(title, 14)}-{uuid.uuid4().hex[:6]}"
    )
    mission = store.upsert_mission(
        {
            "id": mid,
            "project_id": project_id,
            "title": title,
            "prompt": prompt,
            "role": role,
            "assigned_engine": assigned_engine,
            "assigned_model": assigned_model,
            "assigned_skills": resolved_skills,
            "depends_on": list(depends_on or []),
            "scope_paths": list(scope_paths or []),
            "branch_name": f"hxg/{project_id}/{mid}",
            "status": "queued",
            "tier": eff_tier,
            "repair_attempts": 0,
            "max_repairs": max(0, int(max_repairs)),
            "signoff": {"approvals": [], "rejections": []},
            "result": {},
        }
    )
    dag_errors = validate_dag(store.list_missions(project_id=project_id))
    return {
        "ok": len(dag_errors) == 0,
        "mission": mission,
        "skill_bundle": bundle,
        "dag_errors": dag_errors,
    }


def cancel_mission(
    mission_id: str,
    reason: str = "cancelled_by_operator",
) -> dict[str, Any]:
    """Cancel a mission, remove its disposable worktree if present, and persist."""
    store = router.get_store()
    m = store.get_mission(mission_id)
    if not m:
        return {"ok": False, "error": f"Unknown mission_id: {mission_id}"}

    proj = store.get_project(m["project_id"])
    worktree_cleaned = False
    wt_raw = m.get("worktree_path")
    if wt_raw and proj and proj.get("repo_path"):
        repo = pathlib.Path(proj["repo_path"]).resolve()
        wt_root = (repo / ".hxg-worktrees").resolve()
        wt_path = pathlib.Path(wt_raw).resolve()
        if wt_path.is_relative_to(wt_root) and wt_path != wt_root:
            if wt_path.exists():
                try:
                    _git(repo, "worktree", "remove", "--force", str(wt_path))
                except (subprocess.SubprocessError, OSError) as exc:
                    _LOG.debug(
                        "git worktree remove failed for %s during cancel: %s",
                        wt_path,
                        exc,
                    )
                shutil.rmtree(wt_path, ignore_errors=True)
                worktree_cleaned = not wt_path.exists()
            m["worktree_path"] = None
        else:
            _LOG.warning(
                "Refusing to remove worktree outside .hxg-worktrees for mission %s: %s",
                mission_id,
                wt_path,
            )

    existing_result = dict(m.get("result") or {})
    existing_result.update(
        {
            "ok": False,
            "cancelled": True,
            "reason": str(reason),
            "worktree_cleaned": worktree_cleaned,
        }
    )
    m["status"] = "cancelled"
    m["result"] = existing_result
    updated = store.upsert_mission(m)
    router._emit_event(
        f"[CANCELLED:{mission_id}] reason={str(reason)[:120]} "
        f"worktree_cleaned={worktree_cleaned}"
    )
    return {
        "ok": True,
        "status": "cancelled",
        "mission": updated,
        "worktree_cleaned": worktree_cleaned,
        "reason": str(reason),
    }


def plan_project(
    *,
    project_id: str,
    goal: str,
    missions_spec: list[dict[str, Any]] | None = None,
    use_brain: bool = True,
    registry: skills.SkillPackRegistry | None = None,
) -> dict[str, Any]:
    """Populate a project's mission DAG from specs or headless Tier-1 planner."""
    store = router.get_store()
    proj = store.get_project(project_id)
    if not proj:
        return {"ok": False, "error": f"Unknown project_id: {project_id}"}

    specs = list(missions_spec or [])
    planner_source = "host_brain"
    if not specs and use_brain:
        seeded = (
            f"\nSeeded Context:\n{proj['context_brief'][:2000]}\n"
            if proj.get("context_brief")
            else ""
        )
        plan_prompt = (
            "You are the Tier-1 Principal Architect (ECC `planner` + `architect`).\n"
            "Break the goal into an ordered DAG of small, parallelizable missions.\n"
            "Return ONLY a JSON array where each element has:\n"
            '{"id":"m1","title":"...","prompt":"...",'
            '"role":"coder|tester|security-reviewer",'
            '"depends_on":[],"scope_paths":[],"tier":0}\n\n'
            f"Project: {proj['name']}\nGoal: {goal}\n"
            + seeded
        )
        res = router.dispatch_brain(
            "neon", plan_prompt, workdir=proj["repo_path"], timeout=90.0
        )
        if not res.get("ok"):
            return {"ok": False, "error": "Tier-1 Planner brain failed", "detail": res}
        raw_text = str(res.get("text") or "")
        match = re.search(r"\[[\s\S]*\]", raw_text)
        if not match:
            return {
                "ok": False,
                "error": "Planner did not return a JSON mission array",
                "raw": raw_text[:500],
            }
        try:
            parsed = json.loads(match.group(0))
            if isinstance(parsed, list):
                specs = [x for x in parsed if isinstance(x, dict)]
                planner_source = f"headless:{res.get('engine')}/{res.get('model')}"
        except (json.JSONDecodeError, ValueError, TypeError) as exc:
            _LOG.debug("Failed to parse planner JSON for %s: %s", project_id, exc)
            return {"ok": False, "error": f"Invalid planner JSON: {exc}"}

    if not specs:
        return {"ok": False, "error": "No missions provided or generated"}

    # Remap symbolic local IDs (e.g. m1, m2) to unique persisted mission IDs
    id_map: dict[str, str] = {}
    for idx, sp in enumerate(specs):
        sym = str(sp.get("id") or f"m{idx + 1}")
        id_map[sym] = f"{_slug(sym, 10)}-{uuid.uuid4().hex[:6]}"

    reg = registry or skills.SkillPackRegistry()
    created: list[dict[str, Any]] = []
    for idx, sp in enumerate(specs):
        sym = str(sp.get("id") or f"m{idx + 1}")
        deps = [id_map.get(str(d), str(d)) for d in (sp.get("depends_on") or [])]
        r = create_mission(
            project_id=project_id,
            title=str(sp.get("title") or f"Mission {idx + 1}"),
            prompt=str(sp.get("prompt") or goal),
            role=str(sp.get("role") or "coder"),
            depends_on=deps,
            scope_paths=list(sp.get("scope_paths") or []),
            assigned_engine=str(sp.get("assigned_engine") or "auto"),
            assigned_model=sp.get("assigned_model"),
            assigned_skills=list(sp.get("assigned_skills") or []),
            tier=int(sp.get("tier", 0)),
            max_repairs=int(sp.get("max_repairs", 3)),
            mission_id=id_map[sym],
            registry=reg,
        )
        created.append(r["mission"])

    dag_errors = validate_dag(store.list_missions(project_id=project_id))
    if not dag_errors:
        proj["status"] = "ready"
        store.upsert_project(proj)
    return {
        "ok": len(dag_errors) == 0,
        "planner_source": planner_source,
        "project_id": project_id,
        "missions": created,
        "dag_errors": dag_errors,
    }


# ---------------------------------------------------------------------------
# Tier-1 Consensus Sign-Off & "Needs Eli ONLY" Escalation Logic
# ---------------------------------------------------------------------------


def escalate_to_eli(
    *,
    category: str,
    summary: str,
    project_id: str | None = None,
    mission_id: str | None = None,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cat = category if category in ELI_ONLY_CATEGORIES else "product_ambiguity"
    eid = f"esc-{uuid.uuid4().hex[:8]}"
    rec = router.get_store().create_escalation(
        escalation_id=eid,
        category=cat,
        summary=summary,
        project_id=project_id,
        mission_id=mission_id,
        details=details or {},
    )
    router._emit_event(
        f"[ESCALATION:{eid}] category={cat} mission={mission_id or '-'} :: "
        f"{summary[:120]}"
    )
    return rec


def record_signoff(
    *,
    mission_id: str,
    reviewer: str,
    family: str,
    approved: bool,
    notes: str = "",
) -> dict[str, Any]:
    """Record a Tier-1 Brain (e.g., `neon`/gemini or `sonnet_med`/claude) sign-off."""
    store = router.get_store()
    m = store.get_mission(mission_id)
    if not m:
        return {"ok": False, "error": f"Unknown mission_id: {mission_id}"}
    signoff = dict(m.get("signoff") or {})
    approvals = [
        a for a in (signoff.get("approvals") or []) if a.get("reviewer") != reviewer
    ]
    rejections = [
        r for r in (signoff.get("rejections") or []) if r.get("reviewer") != reviewer
    ]
    entry = {"reviewer": reviewer, "family": family.lower(), "notes": notes[:500]}
    if approved:
        approvals.append(entry)
    else:
        rejections.append(entry)
    signoff["approvals"] = approvals
    signoff["rejections"] = rejections
    m["signoff"] = signoff
    store.upsert_mission(m)
    verdict = evaluate_signoff(m)
    return {"ok": True, "mission_id": mission_id, "signoff": signoff, "verdict": verdict}


def evaluate_signoff(
    mission: dict[str, Any], tier0_report: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Evaluate Autonomous Tier-1 Sign-Off or determine if Eli escalation is needed."""
    t0_tier = int((tier0_report or {}).get("required_tier", 0))
    effective_tier = max(int(mission.get("tier", 0)), t0_tier)
    signoff = mission.get("signoff") or {}
    approvals = signoff.get("approvals") or []
    rejections = signoff.get("rejections") or []

    if tier0_report is not None and not tier0_report.get("ok"):
        return {
            "approved": False,
            "status": "blocked_security",
            "effective_tier": effective_tier,
            "reason": "Tier-0 security gate failed",
        }

    # Disagreement between Brains => deadlock -> escalate to Eli ONLY
    if approvals and rejections:
        return {
            "approved": False,
            "status": "brain_deadlock",
            "effective_tier": effective_tier,
            "reason": (
                "Cross-family Brain disagreement (approval + rejection recorded); "
                "needs Eli decision"
            ),
        }
    if rejections:
        return {
            "approved": False,
            "status": "rejected",
            "effective_tier": effective_tier,
            "reason": "Reviewer rejected changes",
        }

    families = {str(a.get("family", "")).lower() for a in approvals if a.get("family")}
    if effective_tier >= 1:
        if len(families) >= 2:
            return {
                "approved": True,
                "status": "tier1_consensus_approved",
                "effective_tier": effective_tier,
                "families": sorted(families),
            }
        return {
            "approved": False,
            "status": "awaiting_cross_family_signoff",
            "effective_tier": effective_tier,
            "families": sorted(families),
            "reason": (
                "Tier-1 requires approvals from >=2 distinct model families "
                "(e.g., gemini/neon + claude/sonnet_med)"
            ),
        }

    # Tier 0: 1 approval or clean automated pass when explicitly marked
    if len(approvals) >= 1:
        return {
            "approved": True,
            "status": "tier0_approved",
            "effective_tier": 0,
            "families": sorted(families),
        }
    return {
        "approved": False,
        "status": "awaiting_review",
        "effective_tier": 0,
        "reason": "Awaiting review approval",
    }


# ---------------------------------------------------------------------------
# Git Worktree Isolation, Execution, Self-Repair & Auto-Merge
# ---------------------------------------------------------------------------


def _create_worktree(
    repo: pathlib.Path, branch_name: str, mission_id: str, base_branch: str
) -> pathlib.Path:
    _ensure_worktree_excluded(repo)
    wt_root = (repo / ".hxg-worktrees").resolve()
    wt_root.mkdir(parents=True, exist_ok=True)
    safe_mid = _safe_id(mission_id, "m")
    wt_path = (wt_root / safe_mid).resolve()
    if not wt_path.is_relative_to(wt_root) or wt_path == wt_root:
        raise ValueError(f"Invalid worktree path for mission_id={mission_id!r}")
    if wt_path.exists():
        _git(repo, "worktree", "remove", "--force", str(wt_path))
        shutil.rmtree(wt_path, ignore_errors=True)
    # Ensure base ref exists
    has_base = _git(repo, "rev-parse", "--verify", base_branch).returncode == 0
    base_ref = base_branch if has_base else "HEAD"
    _git(repo, "branch", "-D", branch_name)
    proc = _git(repo, "worktree", "add", "-b", branch_name, str(wt_path), base_ref)
    if proc.returncode != 0:
        raise RuntimeError(f"git worktree add failed: {proc.stderr.strip()[:240]}")
    return wt_path


def _worktree_diff_and_files(wt_path: pathlib.Path) -> tuple[list[str], str]:
    # Include untracked files safely by listing them, plus git diff HEAD
    st = _git(wt_path, "status", "--porcelain")
    changed: list[str] = []
    for line in st.stdout.splitlines():
        if len(line) >= 4:
            rel = line[3:].strip().split(" -> ")[-1].strip('"')
            changed.append(rel)
    diff = _git(wt_path, "diff", "HEAD").stdout
    # Inspect untracked files so secret/danger scans cover brand-new files
    untracked = _git(
        wt_path, "ls-files", "--others", "--exclude-standard"
    ).stdout.splitlines()
    extra_diffs: list[str] = []
    for rel in untracked:
        fp = wt_path / rel
        if fp.is_file() and fp.stat().st_size <= 256_000:
            try:
                content = fp.read_text(encoding="utf-8", errors="replace")
                added_body = "\n".join("+" + ln for ln in content.splitlines())
                extra_diffs.append(f"+++ b/{rel}\n{added_body}")
            except OSError as exc:
                _LOG.debug("Skipping unreadable untracked file %s: %s", fp, exc)
    full_diff = diff + ("\n" + "\n".join(extra_diffs) if extra_diffs else "")
    return sorted(set(changed)), full_diff


def _attempt_conflict_resolution(
    stage_wt: pathlib.Path,
    conflict_files: list[str],
    title: str,
) -> dict[str, Any]:
    """Attempt bounded LLM conflict resolution on <=5 conflicted files.

    If every conflicted file resolves cleanly inside `stage_wt` with no git
    conflict markers remaining, stages and commits the merge. Otherwise aborts
    the merge cleanly and returns `{"ok": False, "conflict": True, ...}`.
    """
    if not conflict_files or len(conflict_files) > _MAX_AUTO_CONFLICT_FILES:
        _git(stage_wt, "merge", "--abort")
        return {
            "ok": False,
            "conflict": True,
            "conflict_files": conflict_files,
            "error": (
                f"Auto-conflict resolution skipped: {len(conflict_files)} file(s) "
                f"(limit {_MAX_AUTO_CONFLICT_FILES})"
            ),
        }

    wt_root = stage_wt.resolve()
    resolved_paths: list[pathlib.Path] = []
    for rel in conflict_files:
        fp = (wt_root / rel).resolve()
        if not fp.is_relative_to(wt_root) or fp == wt_root:
            _LOG.warning("Unsafe conflict path outside worktree: %s", rel)
            _git(stage_wt, "merge", "--abort")
            return {
                "ok": False,
                "conflict": True,
                "conflict_files": conflict_files,
                "error": f"Unsafe conflict file path: {rel}",
            }
        resolved_paths.append(fp)

    resolve_prompt = (
        f"Resolve the git merge conflict in these file(s) ONLY: "
        f"{', '.join(conflict_files)}\n"
        f"Mission title: {title}\n"
        "Remove all git conflict markers (<<<<<<<, =======, >>>>>>>) while "
        "preserving valid changes from both sides. Do NOT edit unrelated files "
        "or run git push."
    )
    res = router.dispatch_ask(
        prompt=resolve_prompt,
        engine="auto",
        workdir=str(wt_root),
        agentic=True,
        failover=True,
        allow_cross_engine_failover=True,
        task="code",
    )
    if not res.get("ok"):
        _git(stage_wt, "merge", "--abort")
        return {
            "ok": False,
            "conflict": True,
            "conflict_files": conflict_files,
            "error": "Auto-conflict resolver dispatch failed",
        }

    for rel, fp in zip(conflict_files, resolved_paths, strict=True):
        if not fp.is_file():
            _git(stage_wt, "merge", "--abort")
            return {
                "ok": False,
                "conflict": True,
                "conflict_files": conflict_files,
                "error": f"Conflict file missing after auto-resolution: {rel}",
            }
        try:
            content = fp.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            _LOG.debug("Failed reading resolved conflict file %s: %s", fp, exc)
            _git(stage_wt, "merge", "--abort")
            return {
                "ok": False,
                "conflict": True,
                "conflict_files": conflict_files,
                "error": f"Could not verify conflict file {rel}: {exc}",
            }
        if "<<<<<<<" in content or _CONFLICT_MARKER_RE.search(content):
            _git(stage_wt, "merge", "--abort")
            return {
                "ok": False,
                "conflict": True,
                "conflict_files": conflict_files,
                "error": f"Conflict markers remain in {rel}",
            }

    add = _git(stage_wt, "add", "--", *conflict_files)
    if add.returncode != 0:
        _git(stage_wt, "merge", "--abort")
        return {
            "ok": False,
            "conflict": True,
            "conflict_files": conflict_files,
            "error": f"git add after conflict resolution failed: {add.stderr[:180]}",
        }

    remaining_unmerged = _git(stage_wt, "ls-files", "-u").stdout.strip()
    if remaining_unmerged:
        _git(stage_wt, "merge", "--abort")
        return {
            "ok": False,
            "conflict": True,
            "conflict_files": conflict_files,
            "error": "Unmerged index entries remain after auto-resolution",
        }

    # Re-verify Tier-0 static security gate on the resolved conflict diff before committing.
    resolved_diff = _git(stage_wt, "diff", "--cached", "--", *conflict_files).stdout
    tier0 = sandbox.run_tier0_gate(
        changed_files=list(conflict_files),
        diff_text=resolved_diff,
        scope_paths=list(conflict_files),
    )
    if not tier0.get("ok"):
        _git(stage_wt, "merge", "--abort")
        return {
            "ok": False,
            "conflict": True,
            "conflict_files": conflict_files,
            "error": f"Tier-0 gate blocked auto-resolved conflict: {tier0.get('violations', [])[:2]}",
        }

    commit = _git(stage_wt, "commit", "--no-edit")
    if commit.returncode != 0:
        _git(stage_wt, "merge", "--abort")
        return {
            "ok": False,
            "conflict": True,
            "conflict_files": conflict_files,
            "error": f"Merge resolution commit failed: {commit.stderr.strip()[:200]}",
        }

    return {"ok": True, "auto_resolved": True, "conflict_files": conflict_files}


def _merge_worktree_branch(
    repo: pathlib.Path,
    wt_path: pathlib.Path,
    branch_name: str,
    target_branch: str,
    title: str,
    *,
    auto_resolve_conflicts: bool = False,
) -> dict[str, Any]:
    # Commit changes inside worktree
    add = _git(wt_path, "add", "-A")
    if add.returncode != 0:
        return {"ok": False, "error": f"git add failed: {add.stderr.strip()[:200]}"}
    st = _git(wt_path, "status", "--porcelain")
    if st.stdout.strip():
        commit = _git(wt_path, "commit", "-m", f"hxg(mission): {title[:72]}")
        if commit.returncode != 0:
            return {
                "ok": False,
                "error": f"git commit failed: {commit.stderr.strip()[:200]}",
            }

    # Ensure target branch exists locally (never touches remote / never pushes)
    cur = _git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if _git(repo, "rev-parse", "--verify", target_branch).returncode != 0:
        _git(repo, "branch", target_branch, "HEAD")

    # Merge inside a temporary integration worktree to preserve user checkout
    stage_wt = repo / ".hxg-worktrees" / f"_merge-{uuid.uuid4().hex[:6]}"
    try:
        if cur == target_branch:
            merge_dir = repo
        else:
            mk = _git(repo, "worktree", "add", str(stage_wt), target_branch)
            if mk.returncode != 0:
                return {
                    "ok": False,
                    "error": f"stage worktree failed: {mk.stderr.strip()[:200]}",
                }
            merge_dir = stage_wt

        merge = _git(merge_dir, "merge", "--no-ff", "--no-edit", branch_name)
        if merge.returncode != 0:
            conflict_files = [
                ln.strip()
                for ln in _git(
                    merge_dir, "diff", "--name-only", "--diff-filter=U"
                ).stdout.splitlines()
                if ln.strip()
            ]
            if (
                auto_resolve_conflicts
                and 0 < len(conflict_files) <= _MAX_AUTO_CONFLICT_FILES
            ):
                resolved = _attempt_conflict_resolution(
                    merge_dir, conflict_files, title
                )
                if resolved.get("ok"):
                    return {
                        "ok": True,
                        "merged_into": target_branch,
                        "source_branch": branch_name,
                        "auto_resolved_conflicts": conflict_files,
                    }
                return {
                    "ok": False,
                    "conflict": True,
                    "conflict_files": conflict_files,
                    "error": resolved.get("error") or merge.stderr.strip()[:240],
                }
            _git(merge_dir, "merge", "--abort")
            return {
                "ok": False,
                "conflict": True,
                "conflict_files": conflict_files,
                "error": merge.stderr.strip()[:240],
            }
        return {
            "ok": True,
            "merged_into": target_branch,
            "source_branch": branch_name,
        }
    finally:
        if stage_wt.exists():
            _git(repo, "worktree", "remove", "--force", str(stage_wt))
            shutil.rmtree(stage_wt, ignore_errors=True)


def _run_verification_command(
    wt_path: pathlib.Path,
    test_command: list[str] | None,
    *,
    use_container_sandbox: bool = False,
) -> dict[str, Any]:
    if not test_command:
        return {"ok": True, "skipped": True, "stdout": "", "stderr": ""}
    if use_container_sandbox:
        sres = sandbox.run_container_sandbox(wt_path, test_command)
        return {
            "ok": sres.status == "completed",
            "sandboxed": True,
            "status": sres.status,
            "exit_code": sres.exit_code,
            "stdout": sres.stdout,
            "stderr": sres.stderr,
            "error": sres.error,
        }
    try:
        proc = subprocess.run(
            test_command,
            cwd=str(wt_path),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180.0,
        )
        return {
            "ok": proc.returncode == 0,
            "sandboxed": False,
            "exit_code": proc.returncode,
            "stdout": proc.stdout[-4000:],
            "stderr": proc.stderr[-4000:],
        }
    except (subprocess.SubprocessError, OSError) as exc:
        _LOG.debug("Verification command failed in %s: %s", wt_path, exc)
        return {
            "ok": False,
            "sandboxed": False,
            "exit_code": -1,
            "stdout": "",
            "stderr": str(exc),
        }


def _run_headless_brain_review(
    mission: dict[str, Any],
    diff_text: str,
    tier0: dict[str, Any],
    *,
    profile: str,
    workdir: str,
) -> dict[str, Any]:
    profiles = router.get_brain_profiles()
    family = str((profiles.get(profile) or {}).get("family") or profile)
    review_prompt = (
        f"You are Tier-1 Reviewer ({profile} / family={family}).\n"
        f"Mission: {mission['title']}\nScope: {mission.get('scope_paths')}\n"
        f"Tier-0 report: {json.dumps(tier0)}\n\n"
        f"Diff (truncated):\n{diff_text[:6000]}\n\n"
        'Respond with ONLY JSON: {"approved": true|false, "notes": "concise reason"}'
    )
    res = router.dispatch_brain(profile, review_prompt, workdir=workdir, timeout=60.0)
    if not res.get("ok"):
        return {
            "ok": False,
            "reviewer": profile,
            "family": family,
            "error": "reviewer unreachable",
        }
    txt = str(res.get("text") or "")
    match = re.search(r"\{[\s\S]*\}", txt)
    approved = False
    notes = txt[:300]
    if match:
        try:
            obj = json.loads(match.group(0))
            approved = bool(obj.get("approved"))
            notes = str(obj.get("notes") or notes)[:300]
        except (json.JSONDecodeError, ValueError, TypeError) as exc:
            _LOG.debug(
                "Could not parse JSON review response from %s: %s", profile, exc
            )
    record_signoff(
        mission_id=mission["id"],
        reviewer=profile,
        family=family,
        approved=approved,
        notes=notes,
    )
    return {
        "ok": True,
        "reviewer": profile,
        "family": family,
        "approved": approved,
        "notes": notes,
    }


def execute_mission(
    mission_id: str,
    *,
    test_command: list[str] | None = None,
    use_container_sandbox: bool = False,
    headless_review: bool = True,
    auto_resolve_conflicts: bool = False,
    worker_fn: Any | None = None,
    registry: skills.SkillPackRegistry | None = None,
) -> dict[str, Any]:
    """Execute one mission in an isolated worktree with self-repair and sign-off."""
    store = router.get_store()
    m = store.get_mission(mission_id)
    if not m:
        return {"ok": False, "error": f"Unknown mission_id: {mission_id}"}
    proj = store.get_project(m["project_id"])
    if not proj:
        return {"ok": False, "error": f"Unknown project_id: {m['project_id']}"}

    repo = pathlib.Path(proj["repo_path"])
    reg = registry or skills.SkillPackRegistry()
    bundle = reg.select_bundle_for_mission(
        title=m["title"],
        prompt=m["prompt"],
        role=m["role"],
        explicit_skills=m.get("assigned_skills") or None,
    )

    is_git_repo = (repo / ".git").exists()
    wt_path = repo
    if is_git_repo:
        wt_path = _create_worktree(
            repo, m["branch_name"], m["id"], proj["target_branch"]
        )
        m["worktree_path"] = str(wt_path)

    m["status"] = "running"
    store.upsert_mission(m)

    # Close self-improving memory loop & pre-compute bounded repository map once
    instincts = store.list_instincts(proj["id"], limit=6)
    instinct_lines = [
        f"- [{ins.get('kind', 'pattern')}] {str(ins.get('summary') or '')[:200]}"
        for ins in instincts
        if str(ins.get("summary") or "").strip()
    ]
    repo_map = _build_repo_map(wt_path)

    last_error = ""
    tier0: dict[str, Any] = {
        "ok": True,
        "required_tier": m["tier"],
        "violations": [],
        "warnings": [],
    }
    verify_res: dict[str, Any] = {"ok": True}
    changed_files: list[str] = []
    diff_text = ""

    max_attempts = max(1, int(m.get("max_repairs", 3)) + 1)
    for attempt in range(1, max_attempts + 1):
        prompt_parts = [
            f"# Mission: {m['title']}",
            f"Role: {m['role']}",
        ]
        if proj.get("context_brief"):
            prompt_parts.append(
                f"## Seeded Project Context\n{proj['context_brief'][:2000]}"
            )
        if instinct_lines:
            prompt_parts.append(
                "## Learned Project Instincts\n" + "\n".join(instinct_lines)
            )
        if repo_map:
            prompt_parts.append(f"## Repository Map\n{repo_map}")
        if bundle.get("prompt_header"):
            prompt_parts.append(
                f"## Assigned ECC Skills & Role Guidance\n{bundle['prompt_header']}"
            )
        if m.get("scope_paths"):
            scope_csv = ", ".join(m["scope_paths"])
            prompt_parts.append(
                f"## Strict Scope Paths (edit ONLY within these)\n{scope_csv}"
            )
        prompt_parts.append(f"## Task Instructions\n{m['prompt']}")
        if last_error:
            resolver = reg.select_bundle_for_mission(
                title="fix build/test failure",
                prompt=last_error,
                role="build-error-resolver",
                max_skills=1,
                max_chars=1500,
            )
            prompt_parts.append(
                f"## Self-Repair Attempt {attempt - 1}/{m['max_repairs']}\n"
                f"Previous failure:\n{last_error[:2000]}\n"
                f"{resolver.get('prompt_header', '')}"
            )

        full_prompt = "\n\n".join(prompt_parts)
        if worker_fn is not None:
            wres = worker_fn(
                mission=m, workdir=str(wt_path), prompt=full_prompt, attempt=attempt
            )
        else:
            wres = router.dispatch_ask(
                prompt=full_prompt,
                engine=m["assigned_engine"],
                model=m.get("assigned_model"),
                workdir=str(wt_path),
                agentic=True,
                failover=True,
                allow_cross_engine_failover=(m["assigned_engine"] == "auto"),
                task="code",
            )

        if not wres.get("ok"):
            err_blob = json.dumps(
                wres.get("attempts") or wres.get("error") or "unknown"
            )[:800]
            last_error = f"Worker failed: {err_blob}"
            m["repair_attempts"] = attempt
            store.upsert_mission(m)
            continue

        if is_git_repo:
            changed_files, diff_text = _worktree_diff_and_files(wt_path)
        tier0 = sandbox.run_tier0_gate(
            changed_files=changed_files,
            diff_text=diff_text,
            scope_paths=m.get("scope_paths") or None,
        )
        m["tier"] = max(int(m["tier"]), int(tier0["required_tier"]))
        if not tier0["ok"]:
            last_error = "Tier-0 security gate violations: " + json.dumps(
                tier0["violations"]
            )
            m["repair_attempts"] = attempt
            store.upsert_mission(m)
            continue

        should_sandbox = use_container_sandbox or (
            m["tier"] >= 1 and sandbox.container_preflight()["image_present"]
        )
        verify_res = _run_verification_command(
            wt_path, test_command, use_container_sandbox=should_sandbox
        )
        if not verify_res.get("ok"):
            err_detail = (
                verify_res.get("stderr")
                or verify_res.get("stdout")
                or verify_res.get("error")
            )
            last_error = (
                f"Verification failed (exit {verify_res.get('exit_code')}):\n"
                f"{err_detail}"
            )
            m["repair_attempts"] = attempt
            store.upsert_mission(m)
            continue

        last_error = ""
        break

    if last_error:
        m["status"] = "escalated"
        m["result"] = {
            "ok": False,
            "error": last_error[:1000],
            "tier0": tier0,
            "verify": verify_res,
        }
        store.upsert_mission(m)
        esc = escalate_to_eli(
            category="security_violation" if not tier0["ok"] else "repair_exhausted",
            summary=(
                f"Mission '{m['title']}' stopped after {m['repair_attempts']} "
                f"attempt(s): {last_error[:160]}"
            ),
            project_id=proj["id"],
            mission_id=m["id"],
            details={"tier0": tier0, "verify": verify_res},
        )
        return {"ok": False, "status": "escalated", "mission": m, "escalation": esc}

    # Refresh mission signoff state and optionally run headless dual-brain reviewers
    m = store.get_mission(mission_id) or m
    verdict = evaluate_signoff(m, tier0)
    if not verdict["approved"] and headless_review:
        _run_headless_brain_review(
            m, diff_text, tier0, profile="neon", workdir=str(wt_path)
        )
        if max(int(m["tier"]), int(tier0["required_tier"])) >= 1:
            _run_headless_brain_review(
                m, diff_text, tier0, profile="sonnet_med", workdir=str(wt_path)
            )
        m = store.get_mission(mission_id) or m
        verdict = evaluate_signoff(m, tier0)

    if verdict["status"] == "brain_deadlock":
        m["status"] = "escalated"
        m["result"] = {
            "ok": False,
            "verdict": verdict,
            "tier0": tier0,
            "verify": verify_res,
            "changed_files": changed_files,
        }
        store.upsert_mission(m)
        esc = escalate_to_eli(
            category="brain_deadlock",
            summary=f"Tier-1 Brain disagreement on mission '{m['title']}'",
            project_id=proj["id"],
            mission_id=m["id"],
            details={"signoff": m["signoff"], "changed_files": changed_files},
        )
        return {"ok": False, "status": "escalated", "mission": m, "escalation": esc}

    if not verdict["approved"]:
        m["status"] = "awaiting_signoff"
        m["result"] = {
            "ok": True,
            "verdict": verdict,
            "tier0": tier0,
            "verify": verify_res,
            "changed_files": changed_files,
        }
        store.upsert_mission(m)
        return {
            "ok": True,
            "status": "awaiting_signoff",
            "mission": m,
            "verdict": verdict,
        }

    # Autonomous Sign-Off PASSED -> auto-merge to target branch (never pushes)
    merge_res: dict[str, Any] = {"ok": True, "skipped": not is_git_repo}
    if is_git_repo:
        merge_res = _merge_worktree_branch(
            repo,
            wt_path,
            m["branch_name"],
            proj["target_branch"],
            m["title"],
            auto_resolve_conflicts=auto_resolve_conflicts,
        )
        if not merge_res.get("ok"):
            m["status"] = "escalated"
            m["result"] = {
                "ok": False,
                "merge": merge_res,
                "tier0": tier0,
                "verdict": verdict,
            }
            store.upsert_mission(m)
            esc = escalate_to_eli(
                category="repair_exhausted",
                summary=(
                    f"Merge conflict on mission '{m['title']}' into "
                    f"{proj['target_branch']}"
                ),
                project_id=proj["id"],
                mission_id=m["id"],
                details={"merge": merge_res, "branch": m["branch_name"]},
            )
            return {
                "ok": False,
                "status": "escalated",
                "mission": m,
                "escalation": esc,
            }
        # Clean up disposable worktree after clean merge
        _git(repo, "worktree", "remove", "--force", str(wt_path))
        shutil.rmtree(wt_path, ignore_errors=True)

    m["status"] = "completed"
    m["result"] = {
        "ok": True,
        "verdict": verdict,
        "tier0": tier0,
        "verify": verify_res,
        "merge": merge_res,
        "changed_files": changed_files,
    }
    store.upsert_mission(m)
    store.upsert_instinct(
        instinct_id=f"done-{m['id']}",
        project_key=proj["id"],
        kind="mission_pattern",
        summary=(
            f"Completed '{m['title']}' (tier={m['tier']}, "
            f"skills={m['assigned_skills']}, files={len(changed_files)})"
        ),
        confidence=0.8,
        source="team",
    )
    return {
        "ok": True,
        "status": "completed",
        "mission": m,
        "verdict": verdict,
        "merge": merge_res,
    }


def run_project(
    project_id: str,
    *,
    max_workers: int = 3,
    test_command: list[str] | None = None,
    use_container_sandbox: bool = False,
    headless_review: bool = True,
    auto_resolve_conflicts: bool = False,
    worker_fn: Any | None = None,
) -> dict[str, Any]:
    """Execute a project's mission DAG in parallel waves until settled."""
    store = router.get_store()
    proj = store.get_project(project_id)
    if not proj:
        return {"ok": False, "error": f"Unknown project_id: {project_id}"}
    all_missions = store.list_missions(project_id=project_id)
    dag_errors = validate_dag(all_missions)
    if dag_errors:
        return {"ok": False, "error": "Invalid mission DAG", "dag_errors": dag_errors}

    proj["status"] = "running"
    store.upsert_project(proj)
    reg = skills.SkillPackRegistry()
    results: dict[str, Any] = {}

    while True:
        missions = store.list_missions(project_id=project_id)
        done_ids = {m["id"] for m in missions if m["status"] == "completed"}
        ready = [
            m
            for m in missions
            if m["status"] == "queued"
            and all(dep in done_ids for dep in (m.get("depends_on") or []))
        ]
        if not ready:
            break
        worker_count = max(1, min(max_workers, len(ready)))
        with concurrent.futures.ThreadPoolExecutor(max_workers=worker_count) as pool:
            futs = {
                pool.submit(
                    execute_mission,
                    m["id"],
                    test_command=test_command,
                    use_container_sandbox=use_container_sandbox,
                    headless_review=headless_review,
                    auto_resolve_conflicts=auto_resolve_conflicts,
                    worker_fn=worker_fn,
                    registry=reg,
                ): m["id"]
                for m in ready
            }
            for fut in concurrent.futures.as_completed(futs):
                mid = futs[fut]
                try:
                    results[mid] = fut.result()
                except Exception as exc:
                    _LOG.warning("Mission %s failed with unhandled error: %s", mid, exc)
                    results[mid] = {"ok": False, "error": str(exc)}

    final_missions = store.list_missions(project_id=project_id)
    counts: dict[str, int] = {}
    for m in final_missions:
        counts[m["status"]] = counts.get(m["status"], 0) + 1
    if counts.get("completed", 0) == len(final_missions) and final_missions:
        proj["status"] = "completed"
    elif counts.get("escalated", 0) > 0:
        proj["status"] = "needs_eli"
    elif counts.get("awaiting_signoff", 0) > 0:
        proj["status"] = "awaiting_signoff"
    else:
        proj["status"] = "paused"
    store.upsert_project(proj)

    open_escalations = [
        e for e in store.list_escalations("open") if e.get("project_id") == project_id
    ]
    return {
        "ok": proj["status"] == "completed",
        "project": proj,
        "counts": counts,
        "escalations": open_escalations,
        "results": results,
    }
