#!/usr/bin/env python3
"""HarnessXGate Unified AI Command Center (strictly read-only over project boards).

Folds Project X's honest read-only multi-project board aggregator directly into HarnessXGate:
  - Reads project board registries (`HARNESSXGATE_PROJECTS_REGISTRY` or config `projects_registry`)
  - Computes SHA-256, size, mtime, line count, and heuristic first NN/MM fraction
  - Verifies read-only invariant (board file SHA-256 hashes unchanged across aggregation)
  - Combines board snapshots + live team DAGs + Eli-only escalations + ECC pack +
    OpenCode qualification + container sandbox + live model catalog into one HUD payload.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import os
import pathlib
import re
import subprocess
from typing import Any

from harnessxgate import router, sandbox, skills

_FRACTION_RE = re.compile(r"(\d+)\s*/\s*(\d+)")
_WSL_MNT_RE = re.compile(r"^/mnt/([A-Za-z])/(.*)$")


def _portable_path(raw: str | pathlib.Path) -> pathlib.Path:
    """Resolve `/mnt/<drive>/...` on Windows and `<drive>:/...` on WSL seamlessly."""
    s = str(raw).strip()
    if os.name == "nt":
        m = _WSL_MNT_RE.match(s)
        if m:
            return pathlib.Path(f"{m.group(1).upper()}:/{m.group(2)}")
    return pathlib.Path(s)


def _sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _parse_toml(raw: str) -> dict[str, Any]:
    try:
        import tomllib  # Python 3.11+

        return tomllib.loads(raw)
    except ModuleNotFoundError:
        # Minimal stdlib fallback for simple [[projects]] registries on Python 3.10
        data: dict[str, Any] = {"projects": []}
        cur: dict[str, Any] | None = None
        for line in raw.splitlines():
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            if s == "[[projects]]":
                cur = {}
                data["projects"].append(cur)
                continue
            if cur is not None and "=" in s:
                k, v = s.split("=", 1)
                k = k.strip()
                v = v.strip()
                if v.startswith("[") and v.endswith("]"):
                    cur[k] = [x.strip().strip('"').strip("'") for x in v[1:-1].split(",") if x.strip()]
                elif v.isdigit():
                    cur[k] = int(v)
                else:
                    cur[k] = v.strip('"').strip("'")
        return data


def resolve_registry_path(explicit: str | pathlib.Path | None = None) -> pathlib.Path | None:
    if explicit:
        p = pathlib.Path(explicit)
        return p if p.is_file() else None
    cfg = router.load_user_config()
    for raw in (
        os.environ.get("HARNESSXGATE_PROJECTS_REGISTRY", "").strip(),
        str(cfg.get("projects_registry") or "").strip(),
    ):
        if raw:
            p = pathlib.Path(raw)
            if p.is_file():
                return p
    default_reg = router.HOME_DIR / "projects.toml"
    return default_reg if default_reg.is_file() else None


def file_record(path: pathlib.Path) -> dict[str, Any]:
    st = path.stat()
    text = path.read_text(encoding="utf-8", errors="replace")
    m = _FRACTION_RE.search(text)
    return {
        "path": str(path),
        "name": path.name,
        "sha256": _sha256_file(path),
        "size_bytes": st.st_size,
        "mtime_utc": _dt.datetime.fromtimestamp(st.st_mtime, tz=_dt.timezone.utc).isoformat(),
        "lines": text.count("\n") + 1,
        # Explicitly heuristic-labelled; never presented as authoritative done/total.
        "heuristic_first_fraction": ({"done": int(m.group(1)), "total": int(m.group(2))} if m else None),
    }


def git_findings(path: pathlib.Path) -> dict[str, Any]:
    out: dict[str, Any] = {"path": str(path)}
    for label, args in (
        ("branch", ["git", "-C", str(path), "rev-parse", "--abbrev-ref", "HEAD"]),
        ("head", ["git", "-C", str(path), "log", "-1", "--oneline"]),
        ("dirty_count", ["git", "-C", str(path), "status", "--porcelain"]),
    ):
        try:
            proc = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=8)
            if proc.returncode != 0:
                out[label] = None
                out[f"{label}_error"] = (proc.stderr or proc.stdout).strip()[:200]
            elif label == "dirty_count":
                out[label] = len([ln for ln in proc.stdout.splitlines() if ln.strip()])
            else:
                out[label] = proc.stdout.strip()[:200]
        except Exception as exc:
            out[label] = None
            out[f"{label}_error"] = str(exc)[:200]
    return out


def aggregate_boards(
    registry_path: str | pathlib.Path | None = None,
    *,
    check_readonly: bool = True,
) -> dict[str, Any]:
    """Read registered project boards strictly read-only and verify SHA-256 immutability."""
    reg_file = resolve_registry_path(registry_path)
    if not reg_file:
        return {
            "ok": True,
            "registry": None,
            "projects": [],
            "board_files_checked": 0,
            "readonly_verified": True,
            "findings": ["No project board registry configured (set HARNESSXGATE_PROJECTS_REGISTRY or ~/.harnessxgate/projects.toml)."],
        }

    reg_data = _parse_toml(reg_file.read_text(encoding="utf-8", errors="replace"))
    projects: list[dict[str, Any]] = []
    hashes_before: dict[str, str] = {}
    findings: list[str] = []

    for proj in reg_data.get("projects", []):
        if not isinstance(proj, dict) or not proj.get("board_dir"):
            continue
        board_dir = _portable_path(proj["board_dir"])
        entry: dict[str, Any] = {
            "name": proj.get("name", "?"),
            "priority": proj.get("priority"),
            "board_dir": str(board_dir),
            "board_files": [],
        }
        for fname in proj.get("board_files", []):
            fp = board_dir / fname
            if fp.is_file():
                rec = file_record(fp)
                hashes_before[str(fp)] = rec["sha256"]
                entry["board_files"].append(rec)
            else:
                entry["board_files"].append({"path": str(fp), "name": fname, "error": "missing"})
                findings.append(f"Board file missing: {fp}")
        if board_dir.is_dir():
            entry["git"] = git_findings(board_dir)
        if proj.get("worktree"):
            wt = _portable_path(proj["worktree"])
            entry["worktree_git"] = git_findings(wt)
        projects.append(entry)

    readonly_verified = True
    if check_readonly and hashes_before:
        hashes_after = {p: _sha256_file(pathlib.Path(p)) for p in hashes_before}
        readonly_verified = hashes_after == hashes_before
        if not readonly_verified:
            findings.append("READONLY VIOLATION: one or more board files changed during aggregation!")

    return {
        "ok": readonly_verified,
        "registry": str(reg_file),
        "projects": projects,
        "board_files_checked": len(hashes_before),
        "readonly_verified": readonly_verified,
        "findings": findings,
    }


def get_command_center_snapshot(
    *,
    registry_path: str | pathlib.Path | None = None,
    check_readonly: bool = True,
    include_health: bool = False,
) -> dict[str, Any]:
    """Build the unified AI Command Center HUD snapshot."""
    store = router.get_store()
    boards = aggregate_boards(registry_path=registry_path, check_readonly=check_readonly)
    team_projects = store.list_projects()
    all_missions = store.list_missions()
    open_escalations = store.list_escalations("open")
    catalog = store.list_catalog()
    skill_summary = skills.SkillPackRegistry().summary()
    oc_qual = sandbox.check_opencode_qualification()
    container_pf = sandbox.container_preflight()

    findings = list(boards.get("findings") or [])
    if not oc_qual.get("qualified"):
        findings.append(oc_qual.get("reason") or "OpenCode binary unqualified pending canary")
    if open_escalations:
        findings.append(f"{len(open_escalations)} escalation(s) awaiting Eli decision")

    snap: dict[str, Any] = {
        "ok": bool(boards.get("ok")),
        "generated_at_utc": _dt.datetime.now(tz=_dt.timezone.utc).isoformat(),
        "boards": boards,
        "team": {
            "project_count": len(team_projects),
            "mission_count": len(all_missions),
            "open_escalation_count": len(open_escalations),
            "projects": team_projects[:20],
            "escalations": open_escalations[:20],
        },
        "skills": skill_summary,
        "opencode_qualification": oc_qual,
        "container_sandbox": container_pf,
        "catalog": {
            "total": len(catalog),
            "live": sum(1 for c in catalog if c.get("live")),
            "on_cooldown": sum(1 for c in catalog if c.get("on_cooldown")),
            "brain_profiles": router.get_brain_profiles(),
        },
        "fleet_status": router.get_fleet_status(events_limit=15),
        "findings": findings,
    }
    if include_health:
        snap["health"] = router.check_all_health()
    return snap


def render_markdown_snapshot(snap: dict[str, Any]) -> str:
    lines = [
        "# HarnessXGate v2 — Unified AI Command Center Snapshot (Read-Only)",
        "",
        f"Generated: {snap.get('generated_at_utc')}",
        f"Read-only boards verified: {snap.get('boards', {}).get('readonly_verified')}",
        f"OpenCode qualified: {snap.get('opencode_qualification', {}).get('qualified')}",
        "",
    ]
    for f in snap.get("findings") or []:
        lines.append(f"> Warning: {f}")
    lines.append("")
    team = snap.get("team") or {}
    lines += [
        "## Autonomous Team",
        f"- Projects: {team.get('project_count', 0)} · Missions: {team.get('mission_count', 0)} · Open Eli Escalations: {team.get('open_escalation_count', 0)}",
        "",
    ]
    sk = snap.get("skills") or {}
    lines += [
        "## ECC & Skills Pack",
        f"- Mounted: {sk.get('ecc_mounted')} · ECC Agents: {sk.get('agent_count', 0)} · Discovered Skills: {sk.get('skill_count', 0)}",
        "",
    ]
    for proj in (snap.get("boards") or {}).get("projects", []):
        lines += [f"## Board Project: {proj.get('name')}", f"- dir: `{proj.get('board_dir')}`"]
        git = proj.get("git") or {}
        if git:
            lines.append(f"- git: branch={git.get('branch')} dirty={git.get('dirty_count')} head={git.get('head')}")
        for bf in proj.get("board_files", []):
            if bf.get("error"):
                lines.append(f"- `{bf.get('name')}` — ERROR {bf['error']}")
            else:
                lines.append(
                    f"- `{bf.get('name')}` sha256={str(bf.get('sha256', ''))[:12]} lines={bf.get('lines')} "
                    f"heuristic_first_fraction={bf.get('heuristic_first_fraction')}"
                )
        lines.append("")
    return "\n".join(lines)
