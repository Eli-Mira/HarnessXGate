#!/usr/bin/env python3
"""Multi-Source Old-Session & Chatbox Context Seeder with Secret Redaction & FreeLLMAPI Distillation.

Ingests prior project context from:
  - `opencode:<session_id|latest>`
  - `copilot:<session_id|latest>`
  - `deepai:<session_id|latest>`
  - `transcript:<path/to/transcript.jsonl>` (Antigravity / JSONL chat logs)
  - `file:<path>` (Obsidian project docs, SYNC.md, SESSION_LOG.md tail, exported chats)
  - `raw:<text>`

Always strips secrets/PII BEFORE distillation or disk persistence. Uses FreeLLMAPI by default
to compress raw transcripts into a tight, token-efficient PROJECT_BRIEF, with a deterministic
extractive fallback whenever offline.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import re
from typing import Any

from harnessxgate import router

_SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"-----BEGIN [A-Z0-9 ]+ PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]+ PRIVATE KEY-----"), "[REDACTED_PRIVATE_KEY]"),
    (re.compile(r"\b(sk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_\-]{16,})\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\b(gh[pousr]_[A-Za-z0-9_]{20,})\b"), "[REDACTED_GH_TOKEN]"),
    (re.compile(r"\b(AIza[0-9A-Za-z\-_]{25,})\b"), "[REDACTED_GOOGLE_KEY]"),
    (re.compile(r"\b(AKIA[0-9A-Z]{16})\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"(?i)(authorization\s*[:=]\s*(?:bearer|basic)\s+)[^\s\"',;]+"), r"\1[REDACTED_TOKEN]"),
    (re.compile(r"(?i)(\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|secret[_-]?key|password|passwd|bearer[_-]?token)\b\s*[:=]\s*['\"]?)[^\s\"',;}{]+"), r"\1[REDACTED]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"), "[REDACTED_JWT]"),
]


def redact_secrets(text: str) -> tuple[str, int]:
    """Strip credentials, API keys, tokens, and private keys. Returns (redacted_text, replacement_count)."""
    total = 0
    out = str(text)
    for pattern, repl in _SECRET_PATTERNS:
        out, count = pattern.subn(repl, out)
        total += count
    return out, total


_BLOCKED_SECRET_FILENAMES = {
    ".env",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "service.json",
    "credentials.json",
    "secrets.json",
}
_BLOCKED_SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".jks", ".kdbx")


def _is_sensitive_file(path: pathlib.Path) -> bool:
    name = path.name.lower()
    if name in _BLOCKED_SECRET_FILENAMES or name.startswith(".env."):
        return True
    if name.endswith(_BLOCKED_SECRET_SUFFIXES):
        return True
    parts_low = [part.lower() for part in path.parts]
    if ".harnessxgate" in parts_low and name == "config.json":
        return True
    if ".ssh" in parts_low:
        return True
    return False


def _load_transcript_jsonl(path: pathlib.Path, *, max_chars: int = 16000) -> str:
    if not path.is_file():
        return ""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-300:]
    turns: list[str] = []
    for raw in lines:
        raw = raw.strip()
        if not raw.startswith("{"):
            continue
        try:
            rec = json.loads(raw)
        except Exception:
            continue
        role = rec.get("role") or rec.get("type") or rec.get("author") or ""
        content = rec.get("content") or rec.get("text") or rec.get("message") or ""
        if isinstance(content, list):
            parts = []
            for item in content:
                if isinstance(item, dict) and isinstance(item.get("text"), str):
                    parts.append(item["text"])
                elif isinstance(item, str):
                    parts.append(item)
            content = "\n".join(parts)
        elif isinstance(content, dict):
            content = str(content.get("text") or content.get("content") or "")
        if isinstance(content, str) and content.strip():
            turns.append(f"[{role or 'msg'}] {content.strip()[:1200]}")
    joined = "\n".join(turns)
    return joined[-max_chars:]


def _load_text_tail(path: pathlib.Path, *, max_chars: int = 16000) -> str:
    if not path.is_file():
        return ""
    data = path.read_text(encoding="utf-8", errors="replace")
    if len(data) <= max_chars:
        return data
    # Keep head (headers/summary) + tail (newest entries)
    head = data[: max_chars // 3]
    tail = data[-(max_chars - len(head)) :]
    return f"{head}\n\n... [truncated middle] ...\n\n{tail}"


def _load_engine_session(engine: str, ref: str, *, limit: int = 20) -> str:
    sid = None if ref in ("", "latest") else ref
    if sid is None:
        listing = router.list_sessions(engine=engine, limit=5).get(engine) or {}
        sessions = listing.get("sessions") or []
        if not sessions:
            return ""
        sid = sessions[0].get("id")
        if not sid:
            return ""
    detail = router.list_sessions(engine=engine, limit=limit, session_id=str(sid)).get(engine) or {}
    if not detail.get("ok"):
        return ""
    parts: list[str] = []
    if engine == "copilot":
        sess = detail.get("session") or {}
        if sess.get("summary"):
            parts.append(f"Summary: {sess['summary']}")
        for turn in detail.get("turns") or []:
            u = str(turn.get("user_message") or "").strip()
            a = str(turn.get("assistant_response") or "").strip()
            if u:
                parts.append(f"[user] {u[:800]}")
            if a:
                parts.append(f"[assistant] {a[:1200]}")
    elif engine == "opencode":
        sess = detail.get("session") or {}
        if sess.get("title"):
            parts.append(f"Title: {sess['title']}")
        for msg in detail.get("messages") or []:
            role = msg.get("role", "msg")
            text = msg.get("text") or json.dumps(msg.get("parts") or "")[:1000]
            parts.append(f"[{role}] {str(text)[:1000]}")
    elif engine == "deepai":
        for rec in detail.get("tail_records") or []:
            parts.append(json.dumps(rec, ensure_ascii=False)[:1000] if isinstance(rec, dict) else str(rec)[:1000])
    return "\n".join(parts)


def load_source(source_spec: str, *, max_chars: int = 16000) -> dict[str, Any]:
    """Load one context source spec (`opencode:...`, `copilot:...`, `deepai:...`, `transcript:...`, `file:...`, `raw:...`)."""
    spec = source_spec.strip()
    kind = "file"
    ref = spec
    for prefix in ("opencode:", "copilot:", "deepai:", "transcript:", "file:", "raw:"):
        if spec.lower().startswith(prefix):
            kind = prefix[:-1]
            ref = spec[len(prefix) :].strip()
            break

    text = ""
    if kind == "raw":
        text = ref[:max_chars]
    elif kind in ("opencode", "copilot", "deepai"):
        text = _load_engine_session(kind, ref)[:max_chars]
    elif kind == "transcript":
        p = pathlib.Path(ref)
        if _is_sensitive_file(p):
            return {"source": spec, "kind": kind, "chars": 0, "redactions": 0, "text": "", "blocked": "sensitive_file"}
        text = _load_transcript_jsonl(p, max_chars=max_chars)
    else:
        p = pathlib.Path(ref)
        if _is_sensitive_file(p):
            return {"source": spec, "kind": kind, "chars": 0, "redactions": 0, "text": "", "blocked": "sensitive_file"}
        if p.suffix.lower() == ".jsonl":
            text = _load_transcript_jsonl(p, max_chars=max_chars)
        else:
            text = _load_text_tail(p, max_chars=max_chars)

    redacted, redactions = redact_secrets(text)
    return {
        "source": spec if kind != "raw" else f"raw:{len(ref)}chars",
        "kind": kind,
        "chars": len(redacted),
        "redactions": redactions,
        "text": redacted,
    }


def _extractive_brief(goal: str, chunks: list[dict[str, Any]], *, max_chars: int = 4000) -> str:
    """Deterministic offline brief builder when FreeLLMAPI/LLM distillation is unavailable."""
    lines = ["# Seeded Project Brief", ""]
    if goal:
        lines += [f"## Goal\n{goal.strip()}", ""]
    decisions: list[str] = []
    blockers: list[str] = []
    highlights: list[str] = []
    for ch in chunks:
        for raw_ln in ch["text"].splitlines():
            ln = raw_ln.strip()
            if not ln or len(ln) < 12:
                continue
            low = ln.lower()
            if any(k in low for k in ("[decision]", "decided", "agreed", "must ", "rule:", "invariant")):
                if len(decisions) < 12:
                    decisions.append(f"- {ln[:220]}")
            elif any(k in low for k in ("[blocker]", "blocked", "todo", "fixme", "bug", "failing")):
                if len(blockers) < 10:
                    blockers.append(f"- {ln[:220]}")
            elif ln.startswith(("#", "-", "*")) and len(highlights) < 16:
                highlights.append(ln[:220])
    if decisions:
        lines += ["## Key Decisions & Rules", *decisions, ""]
    if blockers:
        lines += ["## Open Blockers & Risks", *blockers, ""]
    if highlights:
        lines += ["## Context Highlights", *highlights, ""]
    else:
        # Fallback excerpt from each source
        for ch in chunks:
            if ch["text"]:
                lines += [f"## Excerpt ({ch['kind']})", ch["text"][:1000], ""]
    return "\n".join(lines)[:max_chars]


def seed_project_context(
    sources: list[str],
    *,
    goal: str = "",
    project_id: str | None = None,
    use_freellmapi: bool = True,
    max_brief_chars: int = 4000,
    timeout: float = 45.0,
) -> dict[str, Any]:
    """Ingest, redact, and distill multiple old sessions/docs into a compact PROJECT_BRIEF."""
    loaded = [load_source(s) for s in sources if s and s.strip()]
    non_empty = [c for c in loaded if c["text"].strip()]
    total_redactions = sum(c["redactions"] for c in loaded)

    if not non_empty:
        return {
            "ok": False,
            "error": "No readable content found in any provided context source",
            "sources": [{"source": c["source"], "kind": c["kind"], "chars": c["chars"]} for c in loaded],
        }

    combined = "\n\n---\n\n".join(
        f"SOURCE ({c['kind']}): {c['source']}\n{c['text']}" for c in non_empty
    )[:24000]
    brief = ""
    distiller = "extractive"

    if use_freellmapi:
        distill_prompt = (
            "Distill the following redacted prior session/project context into a tight engineering PROJECT_BRIEF.md "
            f"(under {max_brief_chars} chars) with exact sections:\n"
            "1. Goal & Scope\n2. Settled Decisions & Constraints\n3. Key Files & Architecture\n4. Open Blockers & Next Steps\n"
            "Preserve exact file paths, constraints, and technical facts. Never invent facts.\n\n"
            + (f"Current Goal: {goal}\n\n" if goal else "")
            + combined
        )
        res = router.dispatch_ask(
            prompt=distill_prompt,
            engine="freellmapi",
            task="quick",
            failover=True,
            allow_cross_engine_failover=False,
            timeout=timeout,
        )
        if res.get("ok") and str(res.get("text") or "").strip():
            # Re-run secret redactor on LLM output defensively
            brief, extra_red = redact_secrets(str(res["text"]).strip()[:max_brief_chars])
            total_redactions += extra_red
            distiller = f"freellmapi:{res.get('model', 'auto')}"

    if not brief:
        brief = _extractive_brief(goal, non_empty, max_chars=max_brief_chars)

    # Persist into SQLite project & instincts if project_id supplied
    store = router.get_store()
    if project_id:
        proj = store.get_project(project_id)
        if proj:
            proj["context_brief"] = brief
            store.upsert_project(proj)
        inst_id = "seed-" + hashlib.sha256(f"{project_id}:{brief[:200]}".encode("utf-8")).hexdigest()[:12]
        store.upsert_instinct(
            instinct_id=inst_id,
            project_key=project_id,
            kind="seeded_brief",
            summary=brief[:500],
            confidence=0.85,
            source=distiller,
        )

    return {
        "ok": True,
        "distiller": distiller,
        "redactions_applied": total_redactions,
        "sources_loaded": len(non_empty),
        "sources": [{"source": c["source"], "kind": c["kind"], "chars": c["chars"], "redactions": c["redactions"]} for c in loaded],
        "brief": brief,
    }
