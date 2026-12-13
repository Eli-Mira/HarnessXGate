#!/usr/bin/env python3
"""Multi-Source Old-Session & Chatbox Context Seeder with Secret Redaction & FreeLLMAPI Distillation.

Auto-discovers and cleanly extracts human + assistant dialogue (stripping noisy tool blobs) from:
  - `antigravity:<conv_id|latest>` (`~/.gemini/antigravity/brain/*/.system_generated/logs/transcript.jsonl`)
  - `hermes:<session_id|latest>`   (`AppData/Local/hermes/state.db` or `HARNESSXGATE_HERMES_DB`, read-only)
  - `copilot:<session_id|latest>`  (`~/.copilot/session-store.db`, read-only)
  - `deepai:<session_id|latest>`   (DeepAI JSONL sessions, `type == "message"` user/assistant text blocks)
  - `opencode:<session_id|latest>` (OpenCode HTTP daemon or local session storage)
  - `claude:<session_id|latest>`   (`~/.claude/projects/*/*.jsonl`)
  - `transcript:<path>`            (any JSONL transcript file)
  - `file:<path>`                  (Obsidian docs, SYNC.md, SESSION_LOG.md tail, exported chats)
  - `raw:<text>`                   (direct pasted context)

Security:
  - Refuses to read sensitive secret files (`.env`, `*.pem`, `*.key`, `.ssh/*`, `service.json`, `config.json`).
  - Strips credentials, API keys, JWTs, Bearer/Basic tokens, and private keys BEFORE distillation or persistence.
  - Uses FreeLLMAPI by default to distill into a compact `PROJECT_BRIEF`, with deterministic extractive fallback.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import pathlib
import re
import sqlite3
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
_USER_REQ_RE = re.compile(r"<USER_REQUEST>\s*([\s\S]*?)\s*</USER_REQUEST>", re.IGNORECASE)


def redact_secrets(text: str) -> tuple[str, int]:
    """Strip credentials, API keys, tokens, and private keys. Returns (redacted_text, replacement_count)."""
    total = 0
    out = str(text)
    for pattern, repl in _SECRET_PATTERNS:
        out, count = pattern.subn(repl, out)
        total += count
    return out, total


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


def _extract_text_blocks(content: Any) -> str:
    """Extract clean human-readable text from string or structured content block lists (skipping tool/thinking blobs)."""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str) and item.strip():
                parts.append(item.strip())
            elif isinstance(item, dict):
                itype = str(item.get("type") or "text").lower()
                if itype in ("thinking", "tool_use", "tool_result", "toolcall", "toolresult"):
                    continue
                txt = item.get("text") or item.get("content")
                if isinstance(txt, str) and txt.strip():
                    parts.append(txt.strip())
        return "\n".join(parts).strip()
    if isinstance(content, dict):
        txt = content.get("text") or content.get("content")
        return txt.strip() if isinstance(txt, str) else ""
    return ""


def _clean_user_request(text: str) -> str:
    m = _USER_REQ_RE.search(text)
    if m:
        return m.group(1).strip()
    return text.strip()


def _iso_from_ts(ts: Any) -> str:
    if isinstance(ts, str) and ts.strip():
        return ts.strip()
    try:
        val = float(ts)
        if val > 1e12:
            val /= 1000.0
        return _dt.datetime.fromtimestamp(val, tz=_dt.timezone.utc).isoformat()
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# Auto-Discovery Paths for Local AI Agents (Zero Hardcoded Usernames)
# ---------------------------------------------------------------------------

def _antigravity_brain_dir() -> pathlib.Path:
    env = os.environ.get("HARNESSXGATE_ANTIGRAVITY_DIR", "").strip()
    return pathlib.Path(env) if env else (pathlib.Path.home() / ".gemini" / "antigravity" / "brain")


def _hermes_db_path() -> pathlib.Path:
    env = os.environ.get("HARNESSXGATE_HERMES_DB", "").strip()
    if env:
        return pathlib.Path(env)
    home = pathlib.Path.home()
    for cand in (
        home / "AppData" / "Local" / "hermes" / "state.db",
        home / ".local" / "share" / "hermes" / "state.db",
        home / ".hermes" / "state.db",
    ):
        if cand.is_file():
            return cand
    return home / "AppData" / "Local" / "hermes" / "state.db"


def _claude_projects_dir() -> pathlib.Path:
    env = os.environ.get("HARNESSXGATE_CLAUDE_DIR", "").strip()
    return pathlib.Path(env) if env else (pathlib.Path.home() / ".claude" / "projects")


# ---------------------------------------------------------------------------
# Clean Transcript & Agent Session Readers
# ---------------------------------------------------------------------------

def _load_transcript_jsonl(path: pathlib.Path, *, max_chars: int = 16000) -> str:
    """Parse Antigravity, DeepAI, Claude Code, or generic chat JSONL into clean [user]/[assistant] dialogue."""
    if not path.is_file():
        return ""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-400:]
    turns: list[str] = []
    for raw in lines:
        raw = raw.strip()
        if not raw.startswith("{"):
            continue
        try:
            rec = json.loads(raw)
        except Exception:
            continue
        if not isinstance(rec, dict):
            continue

        rec_type = str(rec.get("type") or "")
        # 1. Antigravity transcript.jsonl format (USER_INPUT + PLANNER_RESPONSE; skip GENERIC tool noise)
        if rec_type == "USER_INPUT":
            txt = _clean_user_request(_extract_text_blocks(rec.get("content")))
            if txt:
                turns.append(f"[user] {txt[:1400]}")
            continue
        if rec_type == "PLANNER_RESPONSE":
            txt = _extract_text_blocks(rec.get("content"))
            if txt:
                turns.append(f"[assistant] {txt[:1400]}")
            continue
        if rec_type == "GENERIC":
            continue

        # 2. DeepAI / Claude Code nested `message: {role, content}` format
        if isinstance(rec.get("message"), dict):
            msg = rec["message"]
            role = str(msg.get("role") or rec_type or "").lower()
            if role in ("user", "assistant"):
                txt = _clean_user_request(_extract_text_blocks(msg.get("content")))
                if txt:
                    turns.append(f"[{role}] {txt[:1400]}")
            continue

        # 3. Generic flat `{role, content}` chat log format
        role = str(rec.get("role") or rec.get("author") or "").lower()
        if role in ("user", "assistant", "human", "model"):
            txt = _clean_user_request(_extract_text_blocks(rec.get("content") or rec.get("text")))
            if txt:
                norm_role = "user" if role in ("user", "human") else "assistant"
                turns.append(f"[{norm_role}] {txt[:1400]}")

    joined = "\n".join(turns)
    return joined[-max_chars:]


def _load_text_tail(path: pathlib.Path, *, max_chars: int = 16000) -> str:
    if not path.is_file():
        return ""
    data = path.read_text(encoding="utf-8", errors="replace")
    if len(data) <= max_chars:
        return data
    head = data[: max_chars // 3]
    tail = data[-(max_chars - len(head)) :]
    return f"{head}\n\n... [truncated middle] ...\n\n{tail}"


def _list_antigravity_conversations(limit: int = 15) -> list[dict[str, Any]]:
    brain = _antigravity_brain_dir()
    if not brain.is_dir():
        return []
    files = sorted(
        brain.glob("*/.system_generated/logs/transcript.jsonl"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    out: list[dict[str, Any]] = []
    for fp in files[:limit]:
        conv_id = fp.parent.parent.parent.name
        title = conv_id
        try:
            with fp.open("r", encoding="utf-8", errors="replace") as fh:
                for _ in range(40):
                    ln = fh.readline()
                    if not ln:
                        break
                    if '"USER_INPUT"' not in ln:
                        continue
                    obj = json.loads(ln)
                    if obj.get("type") == "USER_INPUT":
                        txt = _clean_user_request(_extract_text_blocks(obj.get("content")))
                        if txt:
                            title = " ".join(txt.split())[:100]
                            break
        except Exception:
            pass
        st = fp.stat()
        out.append({
            "agent": "antigravity",
            "id": conv_id,
            "source_spec": f"antigravity:{conv_id}",
            "title": title,
            "updated_at": _iso_from_ts(st.st_mtime),
            "sort_ts": st.st_mtime,
            "file": str(fp),
        })
    return out


def _list_hermes_conversations(limit: int = 15) -> list[dict[str, Any]]:
    db = _hermes_db_path()
    if not db.is_file():
        return []
    out: list[dict[str, Any]] = []
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        try:
            rows = con.execute(
                """
                SELECT id, title, display_name, cwd, model, message_count, started_at, last_activity_at
                FROM sessions
                WHERE COALESCE(message_count, 0) > 0
                ORDER BY COALESCE(last_activity_at, started_at) DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            for r in rows:
                sid = str(r["id"])
                title = str(r["title"] or r["display_name"] or sid).strip()
                ts_raw = r["last_activity_at"] or r["started_at"] or 0
                try:
                    sort_ts = float(ts_raw)
                    if sort_ts > 1e12:
                        sort_ts /= 1000.0
                except Exception:
                    sort_ts = 0.0
                out.append({
                    "agent": "hermes",
                    "id": sid,
                    "source_spec": f"hermes:{sid}",
                    "title": title[:100],
                    "cwd": r["cwd"],
                    "model": r["model"],
                    "turn_count": r["message_count"],
                    "updated_at": _iso_from_ts(ts_raw),
                    "sort_ts": sort_ts,
                })
        finally:
            con.close()
    except Exception:
        return []
    return out


def _list_claude_conversations(limit: int = 15) -> list[dict[str, Any]]:
    root = _claude_projects_dir()
    if not root.is_dir():
        return []
    files = sorted(root.rglob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    out: list[dict[str, Any]] = []
    for fp in files[:limit]:
        sid = fp.stem
        st = fp.stat()
        title = sid
        try:
            with fp.open("r", encoding="utf-8", errors="replace") as fh:
                for _ in range(30):
                    ln = fh.readline()
                    if not ln:
                        break
                    obj = json.loads(ln)
                    msg = obj.get("message") if isinstance(obj.get("message"), dict) else obj
                    if str(msg.get("role") or "").lower() == "user":
                        txt = _extract_text_blocks(msg.get("content"))
                        if txt:
                            title = " ".join(txt.split())[:100]
                            break
        except Exception:
            pass
        out.append({
            "agent": "claude",
            "id": sid,
            "source_spec": f"claude:{sid}",
            "title": title,
            "updated_at": _iso_from_ts(st.st_mtime),
            "sort_ts": st.st_mtime,
            "file": str(fp),
        })
    return out


def list_all_conversations(*, agent: str = "all", limit: int = 20) -> dict[str, Any]:
    """List recent conversations across ALL detected local AI agents in one unified catalog."""
    items: list[dict[str, Any]] = []
    per_agent = max(5, min(limit, 25))
    counts: dict[str, int] = {}

    if agent in ("all", "antigravity"):
        agy = _list_antigravity_conversations(limit=per_agent)
        counts["antigravity"] = len(agy)
        items.extend(agy)

    if agent in ("all", "hermes"):
        hm = _list_hermes_conversations(limit=per_agent)
        counts["hermes"] = len(hm)
        items.extend(hm)

    if agent in ("all", "copilot"):
        cp = router.list_copilot_sessions(limit=per_agent)
        cp_rows = cp.get("sessions") or [] if cp.get("ok") else []
        counts["copilot"] = len(cp_rows)
        for s in cp_rows:
            sid = str(s.get("id") or "")
            if not sid:
                continue
            ts = str(s.get("updated_at") or s.get("created_at") or "")
            try:
                sort_ts = _dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp() if ts else 0.0
            except Exception:
                sort_ts = 0.0
            items.append({
                "agent": "copilot",
                "id": sid,
                "source_spec": f"copilot:{sid}",
                "title": str(s.get("summary") or sid).strip()[:100],
                "cwd": s.get("cwd"),
                "turn_count": s.get("turn_count"),
                "updated_at": ts,
                "sort_ts": sort_ts,
            })

    if agent in ("all", "deepai"):
        da = router.list_deepai_sessions(limit=per_agent)
        da_rows = da.get("sessions") or [] if da.get("ok") else []
        counts["deepai"] = len(da_rows)
        for s in da_rows:
            sid = str(s.get("id") or "")
            if not sid:
                continue
            ts = str(s.get("timestamp") or "")
            try:
                sort_ts = _dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp() if ts else 0.0
            except Exception:
                sort_ts = 0.0
            items.append({
                "agent": "deepai",
                "id": sid,
                "source_spec": f"deepai:{sid}",
                "title": f"{s.get('cwd') or sid}"[:100],
                "cwd": s.get("cwd"),
                "updated_at": ts,
                "sort_ts": sort_ts,
                "file": s.get("file"),
            })

    if agent in ("all", "opencode"):
        oc = router.list_opencode_sessions(limit=per_agent)
        oc_rows = oc.get("sessions") or [] if oc.get("ok") else []
        counts["opencode"] = len(oc_rows)
        for s in oc_rows:
            sid = str(s.get("id") or "")
            if not sid:
                continue
            items.append({
                "agent": "opencode",
                "id": sid,
                "source_spec": f"opencode:{sid}",
                "title": str(s.get("title") or sid)[:100],
                "cwd": s.get("directory"),
                "model": s.get("model"),
                "updated_at": "",
                "sort_ts": 0.0,
            })

    if agent in ("all", "claude"):
        cl = _list_claude_conversations(limit=per_agent)
        counts["claude"] = len(cl)
        items.extend(cl)

    items.sort(key=lambda x: float(x.get("sort_ts") or 0.0), reverse=True)
    cleaned: list[dict[str, Any]] = []
    for it in items[:limit]:
        rec = dict(it)
        rec.pop("sort_ts", None)
        rec.pop("file", None)
        # Redact any accidental secret in a conversation title
        rec["title"], _ = redact_secrets(str(rec.get("title") or ""))
        cleaned.append(rec)

    return {"ok": True, "counts": counts, "total": len(cleaned), "conversations": cleaned}


def _load_hermes_session(ref: str, *, max_chars: int = 16000) -> str:
    db = _hermes_db_path()
    if not db.is_file():
        return ""
    sid = None if ref in ("", "latest") else ref
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        try:
            if sid is None:
                row = con.execute(
                    "SELECT id, title FROM sessions WHERE COALESCE(message_count, 0) > 0 ORDER BY COALESCE(last_activity_at, started_at) DESC LIMIT 1"
                ).fetchone()
                if not row:
                    return ""
                sid = str(row["id"])
                title = str(row["title"] or "")
            else:
                row = con.execute("SELECT id, title FROM sessions WHERE id = ?", (sid,)).fetchone()
                title = str(row["title"] or "") if row else ""

            msgs = con.execute(
                """
                SELECT role, content
                FROM messages
                WHERE session_id = ? AND role IN ('user', 'assistant') AND content IS NOT NULL AND TRIM(content) != ''
                ORDER BY id DESC
                LIMIT 40
                """,
                (sid,),
            ).fetchall()
        finally:
            con.close()
    except Exception:
        return ""

    parts: list[str] = []
    if title:
        parts.append(f"Title: {title}")
    for m in reversed(msgs):
        txt = _extract_text_blocks(m["content"])
        if txt:
            parts.append(f"[{m['role']}] {txt[:1400]}")
    return "\n".join(parts)[-max_chars:]


def _load_antigravity_session(ref: str, *, max_chars: int = 16000) -> str:
    brain = _antigravity_brain_dir()
    if not brain.is_dir():
        return ""
    if ref in ("", "latest"):
        convs = _list_antigravity_conversations(limit=1)
        if not convs:
            return ""
        fp = pathlib.Path(convs[0]["file"])
    else:
        safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", ref)
        fp = brain / safe_id / ".system_generated" / "logs" / "transcript.jsonl"
    return _load_transcript_jsonl(fp, max_chars=max_chars)


def _load_claude_session(ref: str, *, max_chars: int = 16000) -> str:
    convs = _list_claude_conversations(limit=50)
    if not convs:
        return ""
    if ref in ("", "latest"):
        return _load_transcript_jsonl(pathlib.Path(convs[0]["file"]), max_chars=max_chars)
    for c in convs:
        if c["id"] == ref or ref in c["id"]:
            return _load_transcript_jsonl(pathlib.Path(c["file"]), max_chars=max_chars)
    return ""


def _load_engine_session(engine: str, ref: str, *, max_chars: int = 16000) -> str:
    if engine == "antigravity":
        return _load_antigravity_session(ref, max_chars=max_chars)
    if engine == "hermes":
        return _load_hermes_session(ref, max_chars=max_chars)
    if engine == "claude":
        return _load_claude_session(ref, max_chars=max_chars)

    sid = None if ref in ("", "latest") else ref
    if sid is None:
        listing = router.list_sessions(engine=engine, limit=5).get(engine) or {}
        sessions = listing.get("sessions") or []
        if not sessions:
            return ""
        if engine == "deepai" and sessions[0].get("file"):
            return _load_transcript_jsonl(pathlib.Path(sessions[0]["file"]), max_chars=max_chars)
        sid = sessions[0].get("id")
        if not sid:
            return ""

    if engine == "deepai":
        da = router.list_deepai_sessions(limit=50, session_id=str(sid))
        sessions = da.get("sessions") or []
        if sessions and sessions[0].get("file"):
            return _load_transcript_jsonl(pathlib.Path(sessions[0]["file"]), max_chars=max_chars)
        return ""

    detail = router.list_sessions(engine=engine, limit=30, session_id=str(sid)).get(engine) or {}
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
                parts.append(f"[user] {u[:1200]}")
            if a:
                parts.append(f"[assistant] {a[:1400]}")
    elif engine == "opencode":
        sess = detail.get("session") or {}
        if sess.get("title"):
            parts.append(f"Title: {sess['title']}")
        for msg in detail.get("messages") or []:
            role = msg.get("role", "msg")
            text = _extract_text_blocks(msg.get("text") or msg.get("parts"))
            if text:
                parts.append(f"[{role}] {text[:1200]}")
    return "\n".join(parts)[-max_chars:]


def load_source(source_spec: str, *, max_chars: int = 16000) -> dict[str, Any]:
    """Load one context source spec (`antigravity:...`, `hermes:...`, `copilot:...`, `deepai:...`, `opencode:...`, `claude:...`, `transcript:...`, `file:...`, `raw:...`)."""
    spec = source_spec.strip()
    kind = "file"
    ref = spec
    for prefix in ("antigravity:", "hermes:", "opencode:", "copilot:", "deepai:", "claude:", "transcript:", "file:", "raw:"):
        if spec.lower().startswith(prefix):
            kind = prefix[:-1]
            ref = spec[len(prefix) :].strip()
            break

    text = ""
    if kind == "raw":
        text = ref[:max_chars]
    elif kind in ("antigravity", "hermes", "opencode", "copilot", "deepai", "claude"):
        text = _load_engine_session(kind, ref, max_chars=max_chars)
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
            elif ln.startswith(("#", "-", "*", "[user]", "[assistant]")) and len(highlights) < 16:
                highlights.append(ln[:220])
    if decisions:
        lines += ["## Key Decisions & Rules", *decisions, ""]
    if blockers:
        lines += ["## Open Blockers & Risks", *blockers, ""]
    if highlights:
        lines += ["## Context Highlights", *highlights, ""]
    else:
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
            "Distill the following redacted prior AI-agent conversation context into a tight engineering PROJECT_BRIEF.md "
            f"(under {max_brief_chars} chars) so another AI agent can continue immediately without losing progress.\n"
            "Use exact sections:\n"
            "1. Goal & Scope\n2. Settled Decisions & Constraints\n3. Key Files & Architecture\n4. Open Blockers & Exact Next Steps\n"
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
            brief, extra_red = redact_secrets(str(res["text"]).strip()[:max_brief_chars])
            total_redactions += extra_red
            distiller = f"freellmapi:{res.get('model', 'auto')}"

    if not brief:
        brief = _extractive_brief(goal, non_empty, max_chars=max_brief_chars)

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
