#!/usr/bin/env python3
"""HarnessXGate Pluggable ECC Pack & Dynamic Skill Router (stdlib only).

Unifies:
  - `affaan-m/ecc` (Everything Claude Code) pluggable pack mount (`agents/*.md`, `skills/*/SKILL.md`)
  - Project X / S2 `SkillRouter` category scoring + SHA-256 body pinning + conflict detection
  - Tier-1 dynamic skill selection with strict token-budgeted worker prompt injection
"""

from __future__ import annotations

import dataclasses
import enum
import hashlib
import json
import os
import pathlib
import re
import subprocess
from typing import Any

from harnessxgate import router


class SkillCategory(str, enum.Enum):
    BACKEND = "backend"
    FRONTEND = "frontend"
    DATABASE = "database"
    SECURITY = "security"
    TESTING = "testing"
    DEVOPS = "devops"
    ARCHITECTURE = "architecture"
    DATA = "data"
    PRODUCTIVITY = "productivity"
    UNKNOWN = "unknown"


TASK_PATTERNS: list[tuple[str, SkillCategory]] = [
    (r"\b(api|backend|server|endpoint|rest|graphql|fastapi|flask|django|worker|service)\b", SkillCategory.BACKEND),
    (r"\b(ui|frontend|react|vue|component|layout|css|tailwind|design|html|dashboard)\b", SkillCategory.FRONTEND),
    (r"\b(database|sql|sqlite|postgres|prisma|migration|schema|query|wal)\b", SkillCategory.DATABASE),
    (r"\b(security|auth|permission|rbac|audit|vulnerability|encrypt|secret|sandbox|shield)\b", SkillCategory.SECURITY),
    (r"\b(test|testing|unittest|pytest|tdd|spec|verification|e2e|canary)\b", SkillCategory.TESTING),
    (r"\b(docker|podman|deploy|ci|cd|pipeline|container|worktree|git|hook)\b", SkillCategory.DEVOPS),
    (r"\b(architect|architecture|plan|design|refactor|orchestrat|dag|system)\b", SkillCategory.ARCHITECTURE),
    (r"\b(model|ml|ai|inference|training|data|rag|eval)\b", SkillCategory.DATA),
    (r"\b(note|document|write|report|readme|docs)\b", SkillCategory.PRODUCTIVITY),
]

ROLE_TO_ECC_AGENT: dict[str, list[str]] = {
    "planner": ["planner", "gan-planner", "architect"],
    "architect": ["architect", "code-architect", "planner"],
    "advisor": ["architect", "code-reviewer", "security-reviewer"],
    "coder": ["code-architect", "tdd-guide", "refactor-cleaner"],
    "reviewer": ["code-reviewer", "silent-failure-hunter", "pr-test-analyzer"],
    "security": ["security-reviewer", "code-reviewer"],
    "security-reviewer": ["security-reviewer", "code-reviewer"],
    "resolver": ["build-error-resolver", "code-reviewer"],
    "build-error-resolver": ["build-error-resolver"],
    "tester": ["tdd-guide", "e2e-runner"],
    "optimizer": ["performance-optimizer", "harness-optimizer", "code-simplifier"],
}


@dataclasses.dataclass
class SkillDescriptor:
    name: str
    category: SkillCategory
    description: str
    path: str
    source: str = "local"
    sha256: str = ""
    enabled: bool = True


@dataclasses.dataclass
class AgentDescriptor:
    name: str
    description: str
    path: str
    source: str = "ecc"
    sha256: str = ""


def classify_skill_category(text: str) -> SkillCategory:
    low = text.lower()
    scores: dict[SkillCategory, int] = {}
    for pattern, cat in TASK_PATTERNS:
        hits = len(re.findall(pattern, low))
        if hits:
            scores[cat] = scores.get(cat, 0) + hits
    return max(scores, key=lambda c: scores[c]) if scores else SkillCategory.UNKNOWN


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def _extract_frontmatter_field(content: str, field: str, fallback: str = "") -> str:
    m = re.search(rf"^{re.escape(field)}:\s*(.+)$", content[:1500], re.MULTILINE)
    if not m:
        return fallback
    return m.group(1).strip().strip('"').strip("'")


def _strip_frontmatter(content: str) -> str:
    if content.startswith("---"):
        parts = content.split("---", 2)
        if len(parts) == 3:
            return parts[2].strip()
    return content.strip()


def resolve_ecc_dir() -> pathlib.Path | None:
    """Resolve pluggable `affaan-m/ecc` pack directory from env, config, or standard local paths."""
    cfg = router.load_user_config()
    candidates: list[pathlib.Path] = []
    for raw in (
        os.environ.get("HARNESSXGATE_ECC_DIR", "").strip(),
        str(cfg.get("ecc_dir") or "").strip(),
    ):
        if raw:
            candidates.append(pathlib.Path(raw))

    candidates.append(router.HOME_DIR / "packs" / "ecc")
    hub_root = os.environ.get("HARNESSXGATE_HUB_ROOT", "").strip()
    if hub_root:
        candidates.append(pathlib.Path(hub_root) / "02_SKILLS_AND_CONFIGS" / "everything-claude-code")
    candidates.append(pathlib.Path.home() / ".agents" / "packs" / "everything-claude-code")
    for cand in candidates:
        try:
            if cand.is_dir() and ((cand / "skills").is_dir() or (cand / "agents").is_dir()):
                return cand
        except OSError:
            continue
    return None


def resolve_skill_roots(ecc_dir: pathlib.Path | None = None) -> list[tuple[str, pathlib.Path]]:
    """Return ordered `(source_label, directory)` roots for skill discovery."""
    roots: list[tuple[str, pathlib.Path]] = []
    seen: set[str] = set()

    def _add(label: str, path: pathlib.Path | None) -> None:
        if path is None:
            return
        try:
            if not path.is_dir():
                return
            key = str(path.resolve()).lower()
        except OSError:
            return
        if key not in seen:
            seen.add(key)
            roots.append((label, path))

    ecc = ecc_dir if ecc_dir is not None else resolve_ecc_dir()
    if ecc is not None:
        _add("ecc", ecc / "skills")

    for env_name in ("HARNESSXGATE_SKILLS_ROOT", "S2_SKILLS_ROOT"):
        val = os.environ.get(env_name, "").strip()
        if val:
            _add("env", pathlib.Path(val))

    _add("local", pathlib.Path.home() / ".agents" / "skills")

    extra = os.environ.get("HARNESSXGATE_EXTRA_SKILLS_DIRS", "").strip()
    if extra:
        for chunk in extra.split(os.pathsep):
            if chunk.strip():
                _add("extra", pathlib.Path(chunk.strip()))
    return roots


class SkillPackRegistry:
    """Discovers, scores, pins, and compiles ECC agents + skills for missions."""

    def __init__(
        self,
        *,
        ecc_dir: pathlib.Path | str | None = None,
        skill_roots: list[tuple[str, pathlib.Path]] | None = None,
    ) -> None:
        self.ecc_dir = pathlib.Path(ecc_dir) if ecc_dir is not None else resolve_ecc_dir()
        self.skill_roots = skill_roots if skill_roots is not None else resolve_skill_roots(self.ecc_dir)
        self.skills: dict[str, SkillDescriptor] = {}
        self.agents: dict[str, AgentDescriptor] = {}
        self._pinned: dict[str, str] = {}
        self.discover()

    def discover(self) -> None:
        self.skills.clear()
        self.agents.clear()
        # 1. Discover ECC agent role definitions
        if self.ecc_dir and (self.ecc_dir / "agents").is_dir():
            for fp in sorted((self.ecc_dir / "agents").glob("*.md")):
                try:
                    text = fp.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                name = _extract_frontmatter_field(text, "name", fp.stem)
                desc = _extract_frontmatter_field(text, "description", "")
                self.agents[name] = AgentDescriptor(
                    name=name,
                    description=desc,
                    path=str(fp),
                    source="ecc",
                    sha256=_sha256_text(text),
                )

        # 2. Discover skills across ECC and local roots (earlier roots win on collision)
        for source_label, root in self.skill_roots:
            if not root.is_dir():
                continue
            try:
                entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                continue
            for item in entries:
                if not item.is_dir():
                    continue
                sk = item / "SKILL.md"
                if not sk.is_file():
                    continue
                try:
                    content = sk.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                name = _extract_frontmatter_field(content, "name", item.name)
                if name in self.skills:
                    continue
                desc = _extract_frontmatter_field(content, "description", "")
                cat = classify_skill_category(f"{name} {desc}")
                self.skills[name] = SkillDescriptor(
                    name=name,
                    category=cat,
                    description=desc,
                    path=str(sk),
                    source=source_label,
                    sha256=_sha256_text(content),
                )

    def pin(self, skill_name: str) -> str | None:
        desc = self.skills.get(skill_name)
        if not desc:
            return None
        try:
            body = pathlib.Path(desc.path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        digest = _sha256_text(body)
        self._pinned[skill_name] = digest
        desc.sha256 = digest
        return digest

    def verify_pinned(self, skill_name: str) -> bool:
        expected = self._pinned.get(skill_name)
        desc = self.skills.get(skill_name)
        if not expected or not desc:
            return False
        try:
            body = pathlib.Path(desc.path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        return _sha256_text(body) == expected

    def detect_conflicts(self, skill_names: list[str]) -> list[str]:
        issues: list[str] = []
        for name in skill_names:
            if name not in self.skills:
                issues.append(f"MISSING: {name}")
            elif name in self._pinned and not self.verify_pinned(name):
                issues.append(f"STALE: {name}")
        return issues

    def resolve_agent(self, role: str) -> AgentDescriptor | None:
        key = role.strip().lower()
        if key in self.agents:
            return self.agents[key]
        for alias in ROLE_TO_ECC_AGENT.get(key, []):
            if alias in self.agents:
                return self.agents[alias]
        return None

    def score_skills(self, task_text: str, *, limit: int = 5) -> list[SkillDescriptor]:
        cat = classify_skill_category(task_text)
        tokens = {t for t in re.findall(r"[a-z0-9_-]{3,}", task_text.lower())}
        scored: list[tuple[int, SkillDescriptor]] = []
        for sk in self.skills.values():
            if not sk.enabled:
                continue
            score = 0
            if sk.category == cat and cat != SkillCategory.UNKNOWN:
                score += 6
            if sk.source == "ecc":
                score += 2
            hay = f"{sk.name} {sk.description}".lower()
            for tok in tokens:
                if tok in hay:
                    score += 2 if tok in sk.name.lower() else 1
            if score > 0:
                scored.append((score, sk))
        scored.sort(key=lambda pair: (-pair[0], pair[1].name))
        return [sk for _, sk in scored[:limit]]

    def select_bundle_for_mission(
        self,
        *,
        title: str,
        prompt: str,
        role: str = "coder",
        explicit_skills: list[str] | None = None,
        max_skills: int = 3,
        max_chars: int = 6000,
        use_brain: bool = False,
    ) -> dict[str, Any]:
        """Select ECC agent prompt + top relevant skills and compile a token-budgeted worker header."""
        task_text = f"{title}\n{prompt}"
        agent = self.resolve_agent(role)
        chosen: list[SkillDescriptor] = []
        seen: set[str] = set()

        for name in explicit_skills or []:
            sk = self.skills.get(name)
            if sk and sk.name not in seen:
                chosen.append(sk)
                seen.add(sk.name)

        shortlist = self.score_skills(task_text, limit=max(8, max_skills * 3))
        if use_brain and len(shortlist) > max_skills and len(chosen) < max_skills:
            brain_picks = self._rank_with_brain(task_text, role, shortlist, max_skills - len(chosen))
            for name in brain_picks:
                sk = self.skills.get(name)
                if sk and sk.name not in seen:
                    chosen.append(sk)
                    seen.add(sk.name)

        for sk in shortlist:
            if len(chosen) >= max_skills:
                break
            if sk.name not in seen:
                chosen.append(sk)
                seen.add(sk.name)

        pinned_hashes: dict[str, str] = {}
        for sk in chosen:
            h = self.pin(sk.name)
            if h:
                pinned_hashes[sk.name] = h

        # Compile compact budget-capped injection block
        sections: list[str] = []
        budget = max(800, max_chars)
        if agent:
            try:
                body = _strip_frontmatter(pathlib.Path(agent.path).read_text(encoding="utf-8", errors="replace"))
            except OSError:
                body = ""
            if body:
                cap = min(budget // 2, 2200)
                sections.append(f"### ECC Role: {agent.name}\n{body[:cap]}")
                budget -= len(sections[-1])

        per_skill_cap = max(400, budget // max(1, len(chosen)))
        for sk in chosen:
            try:
                body = _strip_frontmatter(pathlib.Path(sk.path).read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
            if body:
                snippet = f"### Skill: {sk.name} ({sk.source})\n{body[:per_skill_cap]}"
                sections.append(snippet)

        return {
            "ok": True,
            "role": role,
            "category": classify_skill_category(task_text).value,
            "ecc_mounted": self.ecc_dir is not None,
            "ecc_dir": str(self.ecc_dir) if self.ecc_dir else None,
            "agent": dataclasses.asdict(agent) if agent else None,
            "skills": [
                {
                    "name": s.name,
                    "category": s.category.value,
                    "source": s.source,
                    "path": s.path,
                    "sha256": pinned_hashes.get(s.name, s.sha256),
                }
                for s in chosen
            ],
            "prompt_header": "\n\n".join(sections),
        }

    def _rank_with_brain(
        self, task_text: str, role: str, shortlist: list[SkillDescriptor], count: int
    ) -> list[str]:
        menu = "\n".join(f"- {s.name}: {s.description[:140]}" for s in shortlist)
        ask_prompt = (
            f"Choose up to {count} skill names from the list below for a `{role}` mission.\n"
            f"Return ONLY a JSON array of exact skill names.\n\n"
            f"Mission:\n{task_text[:800]}\n\nAvailable skills:\n{menu}"
        )
        try:
            res = router.dispatch_brain("neon", ask_prompt, timeout=30.0)
            if not res.get("ok"):
                return []
            text = str(res.get("text") or "")
            m = re.search(r"\[[\s\S]*?\]", text)
            if not m:
                return []
            arr = json.loads(m.group(0))
            if isinstance(arr, list):
                valid = {s.name for s in shortlist}
                return [str(x) for x in arr if str(x) in valid][:count]
        except Exception:
            return []
        return []

    def summary(self) -> dict[str, Any]:
        return {
            "ok": True,
            "ecc_mounted": self.ecc_dir is not None,
            "ecc_dir": str(self.ecc_dir) if self.ecc_dir else None,
            "agent_count": len(self.agents),
            "skill_count": len(self.skills),
            "sample_agents": sorted(self.agents.keys())[:20],
            "roots": [{"source": src, "path": str(p)} for src, p in self.skill_roots],
        }


def sync_ecc_pack(ecc_dir: pathlib.Path | str | None = None) -> dict[str, Any]:
    """Pull latest upstream `affaan-m/ecc` fast-forward only when mounted as a clean git repo."""
    target = pathlib.Path(ecc_dir) if ecc_dir is not None else resolve_ecc_dir()
    if not target or not (target / ".git").exists():
        return {"ok": False, "error": "ECC pack directory is not a mounted git repository", "ecc_dir": str(target) if target else None}
    st = subprocess.run(["git", "-C", str(target), "status", "--porcelain"], capture_output=True, text=True, timeout=10)
    if st.returncode != 0:
        return {"ok": False, "error": st.stderr.strip()[:200]}
    if st.stdout.strip():
        return {"ok": False, "error": "ECC pack working tree is dirty; refusing pull to protect local edits"}
    pull = subprocess.run(["git", "-C", str(target), "pull", "--ff-only"], capture_output=True, text=True, timeout=60)
    head = subprocess.run(["git", "-C", str(target), "log", "-1", "--oneline"], capture_output=True, text=True, timeout=10)
    return {
        "ok": pull.returncode == 0,
        "ecc_dir": str(target),
        "head": head.stdout.strip(),
        "output": (pull.stdout or pull.stderr).strip()[:400],
    }
