#!/usr/bin/env python3
"""HarnessXGate v2 Unified Command Center Dashboard & Standalone App Server (stdlib only)."""

from __future__ import annotations

import http.server
import json
import logging
import os
import secrets
import threading
import time
import urllib.parse
from typing import Any

from harnessxgate import __version__, command_center, context_seeder, router, sandbox, skills, team, wsl_bridge

logger = logging.getLogger("harnessxgate.dashboard")

_HEALTH_LOCK = threading.Lock()
_health_cache: dict[str, Any] = {"t": 0.0, "data": None}
_CENTER_LOCK = threading.Lock()
_center_cache: dict[str, Any] = {"t": 0.0, "data": None}
MAX_POST_BYTES = 262_144  # 256 KiB
_RUN_TOKEN: str | None = None
_ACTIVE_SERVER: http.server.ThreadingHTTPServer | None = None


def _dashboard_workdir() -> str:
    override = os.environ.get("HARNESSXGATE_DASHBOARD_WORKDIR", "").strip()
    if override:
        return override
    ws = router.HOME_DIR / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    return str(ws)


def get_health(*, force: bool = False) -> dict[str, Any]:
    with _HEALTH_LOCK:
        if not force and _health_cache["data"] is not None and time.time() - _health_cache["t"] < 20.0:
            return _health_cache["data"]
    try:
        data = router.check_all_health()
    except Exception as exc:
        data = {"error": str(exc)}
    with _HEALTH_LOCK:
        _health_cache["t"] = time.time()
        _health_cache["data"] = data
    return data


def get_center(*, force: bool = False) -> dict[str, Any]:
    """Cached Command Center snapshot (30s TTL for disk/subprocess probes, live SQLite team/catalog)."""
    now = time.time()
    cached: dict[str, Any] | None = None
    with _CENTER_LOCK:
        if not force and _center_cache["data"] is not None and now - _center_cache["t"] < 30.0:
            cached = dict(_center_cache["data"])
    if cached is not None:
        store = router.get_store()
        team_projects = store.list_projects()
        all_missions = store.list_missions()
        open_escs = store.list_escalations("open")
        cat = store.list_catalog()
        cached["team"] = {
            "project_count": len(team_projects),
            "mission_count": len(all_missions),
            "open_escalation_count": len(open_escs),
            "projects": team_projects[:20],
            "escalations": open_escs[:20],
        }
        cached["catalog"] = {
            "total": len(cat),
            "live": sum(1 for c in cat if c.get("live")),
            "on_cooldown": sum(1 for c in cat if c.get("on_cooldown")),
            "brain_profiles": router.get_brain_profiles(),
        }
        return cached
    data = command_center.get_command_center_snapshot(check_readonly=True, include_health=False)
    with _CENTER_LOCK:
        _center_cache["t"] = time.time()
        _center_cache["data"] = dict(data)
    return data


MANIFEST_JSON = json.dumps(
    {
        "name": "HarnessXGate Command Center",
        "short_name": "HarnessXGate",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#0b0b0c",
        "theme_color": "#0f0f11",
        "description": "Unified Autonomous Project Maker, Multi-Engine AI Router & Read-Only AI Command Center",
    },
    indent=2,
)


HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#0f0f11">
<link rel="manifest" href="/manifest.json">
<title>HarnessXGate · Autonomous AI Command Center</title>
<style>
  :root{
    --bg:#0b0b0c;--panel:#141416;--panel2:#1b1b1f;--line:#27272c;--fg:#eceae6;--muted:#94908a;
    --gold:#e0b07a;--gold-soft:rgba(224,176,122,.14);--green:#5ec488;--green-soft:rgba(94,196,136,.14);
    --red:#e06c75;--red-soft:rgba(224,108,117,.14);--amber:#e5b567;--amber-soft:rgba(229,181,103,.14);
    --radius:10px;
  }
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--fg);
       font:14px/1.55 ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif}
  header{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:14px;
         padding:16px 26px;border-bottom:1px solid var(--line);background:#0f0f11;position:sticky;top:0;z-index:5}
  .brand{display:flex;align-items:baseline;gap:12px}
  h1{margin:0;font:600 22px/1.1 Georgia,"Times New Roman",serif;letter-spacing:.3px;color:var(--fg)}
  .ver{font-size:11px;padding:2px 8px;border-radius:99px;background:var(--gold-soft);color:var(--gold);font-weight:600}
  .tag{color:var(--muted);font-size:12px}
  .actions{display:flex;gap:8px;flex-wrap:wrap}
  button{cursor:pointer;border:1px solid var(--line);background:var(--panel2);color:var(--fg);
         padding:7px 13px;border-radius:7px;font:500 12px/1.2 inherit;transition:border-color .15s,color .15s,transform .08s;white-space:nowrap}
  button:hover{border-color:var(--gold);color:var(--gold)}
  button:active{transform:translateY(1px)}
  button:focus-visible,select:focus-visible,input:focus-visible,textarea:focus-visible{outline:2px solid var(--gold);outline-offset:2px}
  button.primary{background:var(--gold);color:#141210;border-color:var(--gold);font-weight:600}
  button.primary:hover{filter:brightness(1.08);color:#141210}
  button.danger{border-color:var(--red);color:var(--red)}
  button.danger:hover{background:var(--red-soft);color:var(--red)}
  button.active{border-color:var(--gold);background:var(--gold-soft);color:var(--gold)}
  button:disabled{opacity:.5;cursor:not-allowed;transform:none}
  .num{font-variant-numeric:tabular-nums}
  .inspector{display:none;margin-top:12px;background:var(--panel);border:1px solid var(--gold);border-radius:var(--radius);padding:14px 16px}
  .inspector.open{display:block}
  .skill-chip{display:inline-block;font-size:11px;padding:1px 7px;border-radius:5px;background:#202026;color:#d6d1c9;margin:2px 4px 2px 0;border:1px solid #2d2d35}
  .doctor-box{display:none;margin-top:10px;background:#101013;border:1px solid var(--line);border-radius:var(--radius);padding:12px 14px;font-size:12px}
  .doctor-box.open{display:block}
  .stream-caret::after{content:"▍";color:var(--gold);margin-left:2px;animation:blink 1s steps(1) infinite}
  @keyframes blink{50%{opacity:0}}
  @media (prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}
  main{padding:20px 26px 64px;max-width:1280px;margin:0 auto}
  .section-head{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin:24px 0 10px}
  h2{font:600 12px/1.2 inherit;letter-spacing:1.5px;text-transform:uppercase;color:var(--gold);margin:0}
  .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:12px}
  .two-col{display:grid;grid-template-columns:1.15fr 1fr;gap:14px}
  @media (max-width:920px){.two-col{grid-template-columns:1fr}}
  .card,.box{background:var(--panel);border:1px solid var(--line);border-radius:var(--radius);padding:14px 16px}
  .card .top{display:flex;align-items:center;justify-content:space-between;gap:8px}
  .card .name{font-size:12px;letter-spacing:1px;text-transform:uppercase;color:var(--muted);font-weight:600}
  .badge{font-size:11px;padding:2px 8px;border-radius:99px;font-weight:600;white-space:nowrap}
  .badge.ok{background:var(--green-soft);color:var(--green)}
  .badge.warn{background:var(--amber-soft);color:var(--amber)}
  .badge.err{background:var(--red-soft);color:var(--red)}
  .badge.muted{background:#222227;color:var(--muted)}
  .badge.gold{background:var(--gold-soft);color:var(--gold)}
  .card .status{margin-top:6px;font-size:18px;font-weight:600;color:var(--fg)}
  .card .meta{margin-top:5px;font-size:12px;color:var(--muted);word-break:break-word}
  .dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--muted);margin-right:7px;vertical-align:middle}
  .dot.on{background:var(--green);box-shadow:0 0 8px var(--green)}
  .dot.warn{background:var(--amber)}
  .dot.off{background:var(--red)}
  .row{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:10px;align-items:center}
  select,input[type=text]{background:var(--panel2);color:var(--fg);border:1px solid var(--line);border-radius:7px;padding:7px 10px;font:13px inherit}
  input[type=text]{flex:1;min-width:170px}
  textarea{width:100%;min-height:76px;resize:vertical;background:#0e0e10;color:var(--fg);
           border:1px solid var(--line);border-radius:8px;padding:10px 12px;font:13px/1.5 inherit}
  textarea:focus,select:focus,input:focus{outline:none;border-color:var(--gold)}
  .reply-box{margin-top:12px;padding:12px 14px;border-radius:8px;background:#0e0e10;border:1px solid var(--line);
             font:13px/1.6 ui-monospace,SFMono-Regular,Consolas,monospace;white-space:pre-wrap;display:none}
  .reply-meta{font-size:12px;color:var(--gold);margin-bottom:6px;font-family:ui-sans-serif,system-ui,sans-serif}
  .convo-list{max-height:230px;overflow:auto;border:1px solid var(--line);border-radius:8px;background:#0e0e10;margin-bottom:10px}
  .convo-item{display:flex;align-items:flex-start;gap:9px;padding:8px 10px;border-bottom:1px solid #1a1a1f;cursor:pointer;font-size:12px}
  .convo-item:last-child{border-bottom:none}
  .convo-item:hover{background:#16161b}
  .convo-item input{margin-top:3px;accent-color:var(--gold)}
  .convo-title{color:var(--fg);font-weight:500;line-height:1.35}
  .convo-sub{color:var(--muted);font-size:11px;margin-top:2px}
  table{width:100%;border-collapse:collapse;font-size:13px;background:var(--panel);border:1px solid var(--line);border-radius:var(--radius);overflow:hidden}
  th{text-align:left;color:var(--muted);font-weight:600;border-bottom:1px solid var(--line);
     padding:10px 12px;text-transform:uppercase;letter-spacing:.7px;font-size:11px;background:#111114}
  td{padding:10px 12px;border-bottom:1px solid #1e1e23;vertical-align:top}
  tr:last-child td{border-bottom:none}
  .mono{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:12px}
  #events{background:var(--panel);border:1px solid var(--line);border-radius:var(--radius);
          padding:12px 14px;font:12px/1.7 ui-monospace,SFMono-Regular,Consolas,monospace;
          color:#c2bdb6;max-height:240px;overflow:auto;white-space:pre-wrap}
  .empty{color:var(--muted);font-style:italic;padding:8px 2px}
  .guide{display:none;margin-top:14px;background:var(--panel);border:1px solid var(--gold);border-radius:var(--radius);padding:16px 18px}
  .guide.open{display:block}
  pre.code{background:#0b0b0c;border:1px solid var(--line);border-radius:7px;padding:10px 12px;overflow:auto;
           font:12px/1.5 ui-monospace,SFMono-Regular,Consolas,monospace;color:#dcd7cf;margin:6px 0 12px}
  footer{padding:14px 26px 32px;color:#6c6862;font-size:12px;text-align:center}
</style>
</head>
<body>
<header>
  <div class="brand">
    <h1>HarnessXGate</h1>
    <span class="ver">v__VERSION__</span>
    <span class="tag">Unified AI Command Center · <span id="clock">—</span></span>
  </div>
  <div class="actions">
    <button id="btn-refresh" onclick="refresh(true)">Refresh All</button>
    <button id="btn-catalog" onclick="refreshCatalog()">Sync Live Models</button>
    <button onclick="toggleGuide()">MCP &amp; Setup</button>
    <button id="btn-quit" onclick="quitApp()" style="border-color:var(--red);color:var(--red)">Quit App</button>
  </div>
</header>

<main>
  <div class="guide" id="guide">
    <div class="section-head" style="margin-top:0">
      <h2>Unified Setup &amp; MCP Connection</h2>
      <button onclick="toggleGuide()">Close</button>
    </div>
    <p class="tag" style="margin-top:0">Double-click <code>HarnessXGate.exe</code> on Desktop anytime. Zero terminal commands required.</p>
    <pre class="code" id="mcp-cmd">agy mcp add harnessxgate hxg mcp</pre>
    <button onclick="copyText('mcp-cmd', this)">Copy Antigravity Command</button>
    <pre class="code" id="mcp-json">{
  "mcpServers": {
    "harnessxgate": {
      "command": "hxg",
      "args": ["mcp"]
    }
  }
}</pre>
    <button onclick="copyText('mcp-json', this)">Copy MCP JSON</button>
  </div>

  <!-- CONTINUE FROM OLD CONVERSATIONS (CROSS-AGENT CONTEXT SEEDER) -->
  <div class="section-head" style="margin-top:6px">
    <h2>Continue From Old Conversations (Cross-Agent Context Seeder)</h2>
    <span class="tag" id="convo-counts">loading conversations…</span>
  </div>
  <div class="box two-col">
    <div>
      <div class="row" id="agent-filters">
        <button class="active" data-agent="all" onclick="setAgentFilter('all', this)">All Agents</button>
        <button data-agent="antigravity" onclick="setAgentFilter('antigravity', this)">Antigravity</button>
        <button data-agent="hermes" onclick="setAgentFilter('hermes', this)">Hermes / Lain</button>
        <button data-agent="copilot" onclick="setAgentFilter('copilot', this)">Copilot</button>
        <button data-agent="deepai" onclick="setAgentFilter('deepai', this)">DeepAI</button>
        <button data-agent="opencode" onclick="setAgentFilter('opencode', this)">OpenCode</button>
        <button data-agent="claude" onclick="setAgentFilter('claude', this)">Claude</button>
        <button onclick="loadConversations()">Reload</button>
      </div>
      <div class="convo-list" id="convo-list"><div class="empty" style="padding:12px">Scanning local AI sessions…</div></div>
      <div class="row" style="margin-bottom:0">
        <input type="text" id="extra-file-source" placeholder="Optional: add local file path (e.g. Obsidian note or chat export .md)">
      </div>
    </div>
    <div>
      <div class="row">
        <input type="text" id="seed-goal" placeholder="What are we continuing? (optional goal)">
        <button class="primary" id="btn-seed" onclick="seedSelectedContext()">Seed &amp; Distill (FreeLLMAPI)</button>
        <button onclick="clearSeededContext()">Clear</button>
      </div>
      <div class="tag" id="seed-status" style="margin-bottom:6px">Select 1+ old conversations on the left → click Seed &amp; Distill. Sensitive secrets are automatically redacted.</div>
      <textarea id="seeded-brief" style="min-height:190px;font-family:ui-monospace,SFMono-Regular,Consolas,monospace" placeholder="Distilled PROJECT_BRIEF.md will appear here — automatically attached to Quick Ask and Autonomous Team projects when non-empty."></textarea>
    </div>
  </div>

  <!-- QUICK ASK PLAYGROUND -->
  <div class="section-head">
    <h2>Quick Ask (Auto-Failover Playground)</h2>
    <span class="tag" id="ask-context-badge">No seeded context attached · Ctrl+Enter to run</span>
  </div>
  <div class="box">
    <div class="row">
      <label class="tag">Task:
        <select id="ask-task">
          <option value="auto" selected>Auto Classify</option>
          <option value="quick">Quick Answer</option>
          <option value="code">Coding &amp; Debugging</option>
          <option value="deep">Deep Architecture</option>
          <option value="review">Security &amp; Code Review</option>
        </select>
      </label>
      <label class="tag">Engine:
        <select id="ask-engine">
          <option value="auto" selected>Auto (Recommended)</option>
          <option value="opencode">OpenCode</option>
          <option value="copilot">GitHub Copilot CLI</option>
          <option value="freellmapi">FreeLLMAPI / OpenAI API</option>
          <option value="deepai">DeepAI Code</option>
          <option value="ollama">Ollama (Offline)</option>
        </select>
      </label>
      <label class="tag" style="display:inline-flex;align-items:center;gap:6px;cursor:pointer">
        <input type="checkbox" id="ask-stream" checked style="accent-color:var(--gold)">
        Stream SSE
      </label>
      <button class="primary" id="btn-run" onclick="runPrompt()">Run Prompt</button>
    </div>
    <textarea id="ask-prompt" placeholder="Continue working from your seeded context or ask any coding task..."></textarea>
    <div class="reply-box" id="reply-box">
      <div class="reply-meta" id="reply-meta"></div>
      <div id="reply-text"></div>
    </div>
  </div>

  <!-- AUTONOMOUS TEAM PROJECTS -->
  <div class="section-head">
    <h2>Autonomous Team Projects (ECC Skills · Parallel Worktrees · Tier-1 Sign-Off)</h2>
    <span class="tag" id="team-msg">Uses active seeded context automatically</span>
  </div>
  <div class="box" style="margin-bottom:12px">
    <div class="row" style="margin-bottom:0">
      <input type="text" id="proj-name" placeholder="Project name (e.g. Auth Refactor)">
      <input type="text" id="proj-repo" placeholder="Local repo folder path (e.g. C:\Projects\MyApp)">
      <input type="text" id="proj-goal" placeholder="High-level project goal">
      <button class="primary" id="btn-create-proj" onclick="createTeamProject()">Create Project</button>
    </div>
  </div>
  <div id="projects-table" class="empty">No autonomous projects yet.</div>
  <div id="mission-inspector" class="inspector">
    <div class="section-head" style="margin-top:0">
      <h2 id="inspector-title">Mission Inspector</h2>
      <div class="actions">
        <button onclick="inspectProject(inspectedProjectId, inspectedProjectName)">Reload Missions</button>
        <button onclick="closeInspector()">Close</button>
      </div>
    </div>
    <div id="inspector-body" class="empty">Pick a project to inspect its missions, ECC skills, diffs, and Tier-1 sign-off.</div>
  </div>

  <!-- NEEDS ELI ONLY INBOX -->
  <div class="section-head">
    <h2>Needs Eli ONLY — Escalation Inbox</h2>
    <span class="tag" id="esc-count">0 open</span>
  </div>
  <div id="escalations-box" class="empty">No escalations awaiting Eli — Tier-1 autonomous gates are green.</div>

  <!-- AI ENGINES & HUD -->
  <div class="section-head">
    <h2>AI Engines (5-Engine Fleet · Adaptive Telemetry)</h2>
    <div class="actions">
      <button onclick="engineAction('/api/engines/opencode/start', this)">Start OpenCode</button>
      <button onclick="engineAction('/api/engines/opencode/qualify', this)">Qualify OpenCode</button>
      <button onclick="engineAction('/api/engines/deepai/start', this)">Start DeepAI</button>
      <button id="btn-bridge" onclick="runBridgeDoctor()">Bridge Doctor</button>
      <span class="tag" id="ready-count">checking…</span>
    </div>
  </div>
  <div class="grid" id="engines"></div>
  <div id="bridge-doctor-box" class="doctor-box"></div>

  <div class="section-head">
    <h2>Command Center HUD</h2>
    <span class="tag" id="center-meta">SQLite WAL · Read-only board verification</span>
  </div>
  <div class="grid" id="center-cards"></div>

  <div class="section-head">
    <h2>Live Activity &amp; Recent Runs</h2>
    <span class="tag">Updates every 2s</span>
  </div>
  <div class="grid" id="activity"></div>
  <div id="active-list" style="margin-top:10px"></div>
  <div style="margin-top:10px">
    <table>
      <thead>
        <tr><th>Run</th><th>Status</th><th>Engine / Model</th><th>Task</th><th>Time</th><th>Prompt &amp; Preview</th></tr>
      </thead>
      <tbody id="runs"></tbody>
    </table>
  </div>

  <div class="section-head">
    <h2>Live Event Log</h2>
    <button onclick="clearLog()">Clear Log</button>
  </div>
  <div id="events" class="empty">loading…</div>
</main>

<footer>HarnessXGate v__VERSION__ · 100% local loopback (127.0.0.1) · SQLite WAL · Zero telemetry · MIT License</footer>

<script>
const DASH_TOKEN = '__DASH_TOKEN__';
const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c =>
  ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

let currentAgentFilter = 'all';
const selectedSpecs = new Set();
let inspectedProjectId = null;
let inspectedProjectName = '';

function statusBadge(st) {
  const s = String(st || '').toLowerCase();
  if (s === 'healthy' || s === 'completed') return ['Ready', 'ok', 'on'];
  if (s === 'auth_required' || s === 'needs_eli' || s === 'running') return [s.replace('_',' '), 'warn', 'warn'];
  if (s === 'not_installed') return ['Not Installed', 'muted', ''];
  return [s || 'Offline', 'err', 'off'];
}

function toggleGuide() { $('guide').classList.toggle('open'); }

function copyText(id, btn) {
  navigator.clipboard.writeText($(id).textContent).then(() => {
    const old = btn.textContent;
    btn.textContent = 'Copied!';
    setTimeout(() => btn.textContent = old, 1400);
  });
}

async function get(path) {
  try { const r = await fetch(path); return await r.json(); }
  catch { return {}; }
}

async function postJson(path, body = {}) {
  const r = await fetch(path, {
    method: 'POST',
    headers: {'Content-Type': 'application/json', 'X-HarnessXGate-Token': DASH_TOKEN},
    body: JSON.stringify(body)
  });
  return await r.json();
}

function updateContextBadge() {
  const txt = ($('seeded-brief').value || '').trim();
  const badge = $('ask-context-badge');
  if (txt) {
    badge.innerHTML = `<span class="badge ok">Seeded Context Attached (${txt.length} chars)</span> · Ctrl+Enter to run`;
  } else {
    badge.textContent = 'No seeded context attached · Ctrl+Enter to run';
  }
}

function setAgentFilter(agent, btn) {
  currentAgentFilter = agent;
  document.querySelectorAll('#agent-filters button[data-agent]').forEach(b => b.classList.remove('active'));
  if (btn) btn.classList.add('active');
  loadConversations();
}

function toggleSpec(spec, checked) {
  if (checked) selectedSpecs.add(spec);
  else selectedSpecs.delete(spec);
}

async function loadConversations() {
  const data = await get(`/api/conversations?agent=${encodeURIComponent(currentAgentFilter)}&limit=30`);
  const counts = data.counts || {};
  const summary = Object.entries(counts).filter(([,v]) => v > 0).map(([k,v]) => `${k}: ${v}`).join(' · ') || 'none found';
  $('convo-counts').textContent = `${data.total || 0} shown (${summary})`;
  const convs = data.conversations || [];
  if (!convs.length) {
    $('convo-list').innerHTML = '<div class="empty" style="padding:12px">No conversations found for this agent filter.</div>';
    return;
  }
  $('convo-list').innerHTML = convs.map(c => {
    const checked = selectedSpecs.has(c.source_spec) ? 'checked' : '';
    const sub = [c.updated_at ? c.updated_at.slice(0,16).replace('T',' ') : '', c.cwd || ''].filter(Boolean).join(' · ');
    return `<label class="convo-item">
      <input type="checkbox" data-spec="${esc(c.source_spec)}" ${checked} onchange="toggleSpec(this.dataset.spec, this.checked)">
      <div style="min-width:0;flex:1">
        <div class="convo-title"><span class="badge gold" style="margin-right:6px">${esc(c.agent)}</span>${esc(c.title)}</div>
        <div class="convo-sub mono">${esc(sub || c.id)}</div>
      </div>
    </label>`;
  }).join('');
}

async function seedSelectedContext() {
  const sources = Array.from(selectedSpecs);
  const extra = $('extra-file-source').value.trim();
  if (extra) sources.push(extra.includes(':') && !extra.match(/^[A-Za-z]:[\\/]/) ? extra : `file:${extra}`);
  if (!sources.length) {
    $('seed-status').textContent = 'Pick at least one conversation checkbox (or enter a file path) first.';
    return;
  }
  const btn = $('btn-seed');
  btn.disabled = true; btn.textContent = 'Distilling…';
  $('seed-status').textContent = `Redacting & distilling ${sources.length} conversation(s) via FreeLLMAPI…`;
  try {
    const res = await postJson('/api/context/seed', {
      sources,
      goal: $('seed-goal').value.trim(),
      use_freellmapi: true
    });
    if (res.ok) {
      $('seeded-brief').value = res.brief || '';
      $('seed-status').textContent = `Distilled via ${res.distiller} (${res.sources_loaded} source(s), ${res.redactions_applied} secret redactions). Ready to continue!`;
      updateContextBadge();
    } else {
      $('seed-status').textContent = `Seeding failed: ${res.error || 'unknown error'}`;
    }
  } catch (err) {
    $('seed-status').textContent = `Seeding error: ${err}`;
  } finally {
    btn.disabled = false; btn.textContent = 'Seed & Distill (FreeLLMAPI)';
  }
}

function clearSeededContext() {
  selectedSpecs.clear();
  $('seeded-brief').value = '';
  $('seed-status').textContent = 'Context cleared.';
  updateContextBadge();
  loadConversations();
}

async function createTeamProject() {
  const name = $('proj-name').value.trim();
  const repo_path = $('proj-repo').value.trim() || '.';
  const goal = $('proj-goal').value.trim();
  if (!name) { $('team-msg').textContent = 'Enter a project name first.'; return; }
  const btn = $('btn-create-proj');
  btn.disabled = true; btn.textContent = 'Creating…';
  try {
    const res = await postJson('/api/team/projects/create', {
      name,
      repo_path,
      goal,
      context_brief: $('seeded-brief').value.trim()
    });
    if (res.ok) {
      $('team-msg').textContent = `Created project ${res.project.id} (branch ${res.project.target_branch})`;
      $('proj-name').value = '';
      refresh(false);
    } else {
      $('team-msg').textContent = `Error: ${res.error || 'failed'}`;
    }
  } finally {
    btn.disabled = false; btn.textContent = 'Create Project';
  }
}

async function planTeamProject(pid, defaultGoal) {
  const goal = $('proj-goal').value.trim() || defaultGoal || 'Plan project milestones';
  $('team-msg').textContent = `Planning DAG for ${pid} via Tier-1 Neon Brain…`;
  const res = await postJson('/api/team/projects/plan', {project_id: pid, goal});
  $('team-msg').textContent = res.ok
    ? `Planned ${(res.missions || []).length} mission(s) for ${pid} (${res.planner_source})`
    : `Plan failed: ${res.error || 'unknown'}`;
  refresh(false);
}

async function runTeamProject(pid) {
  $('team-msg').textContent = `Launching parallel worktree team for ${pid}…`;
  const res = await postJson('/api/team/projects/run', {project_id: pid, max_workers: 3});
  $('team-msg').textContent = res.ok ? `Team running in background for ${pid} — watch Live Activity & Escalations!` : `Run failed: ${res.error}`;
  refresh(false);
}

async function refreshCatalog() {
  const btn = $('btn-catalog');
  btn.disabled = true; btn.textContent = 'Syncing…';
  try {
    await fetch('/api/catalog/refresh', {method: 'POST', headers: {'X-HarnessXGate-Token': DASH_TOKEN}});
  } finally {
    btn.disabled = false; btn.textContent = 'Sync Live Models';
    refresh(false);
  }
}

async function engineAction(url, btn) {
  const old = btn.textContent;
  btn.disabled = true; btn.textContent = 'Working…';
  try {
    await fetch(url, {method: 'POST', headers: {'X-HarnessXGate-Token': DASH_TOKEN}});
  } finally {
    btn.disabled = false; btn.textContent = old;
    refresh(true);
  }
}

async function resolveEscalation(id) {
  await postJson('/api/team/escalations/resolve', {escalation_id: id, resolution: 'approved_by_operator'});
  refresh(false);
}

function closeInspector() {
  inspectedProjectId = null;
  $('mission-inspector').classList.remove('open');
}

async function inspectProject(pid, pname) {
  if (!pid) return;
  inspectedProjectId = pid;
  inspectedProjectName = pname || pid;
  $('inspector-title').textContent = `Mission Inspector · ${inspectedProjectName} (${pid})`;
  $('mission-inspector').classList.add('open');
  $('inspector-body').innerHTML = '<div class="empty">Loading missions…</div>';
  const data = await get(`/api/team/missions?project_id=${encodeURIComponent(pid)}`);
  const missions = data.missions || [];
  if (!missions.length) {
    $('inspector-body').innerHTML = '<div class="empty">No missions planned yet — click Plan DAG on this project.</div>';
    return;
  }
  $('inspector-body').innerHTML =
    `<table><thead><tr><th>Mission</th><th>Role &amp; Skills</th><th>Status &amp; Gate</th><th>Changed Files</th><th>Controls</th></tr></thead><tbody>` +
    missions.map(m => {
      const [lbl, bcls] = statusBadge(m.status);
      const rawSkills = m.assigned_skills || m.skills || [];
      const skList = rawSkills.map(s => `<span class="skill-chip">${esc(s)}</span>`).join('') || '<span class="tag">none</span>';
      const mRes = m.result || {};
      const rawFiles = mRes.changed_files || m.changed_files || [];
      const files = rawFiles.slice(0, 6).map(f => `<div class="mono">${esc(f)}</div>`).join('') || '<span class="tag">—</span>';
      const vObj = mRes.verify || m.verify;
      const verifyOk = vObj && typeof vObj.ok === 'boolean'
        ? (vObj.ok ? '<span class="badge ok">verify ok</span>' : '<span class="badge err">verify fail</span>')
        : '';
      const sObj = m.signoff || {};
      const opSign = mRes.verdict
        || ((sObj.approvals && sObj.approvals.length) ? 'approved' : (sObj.rejections && sObj.rejections.length) ? 'rejected' : '')
        || (m.review && m.review.verdict) || '';
      const rev = opSign ? `<span class="badge gold">${esc(opSign)}</span>` : '';
      const attempts = m.repair_attempts ?? m.attempts ?? 0;
      const mid = esc(m.id);
      return `<tr>
        <td><b>${esc(m.title)}</b><div class="tag mono">${mid} · attempts ${esc(attempts)}</div></td>
        <td><span class="badge muted" style="margin-bottom:4px;display:inline-block">${esc(m.role || 'coder')}</span><div>${skList}</div></td>
        <td><span class="badge ${bcls}">${esc(lbl)}</span> ${verifyOk} ${rev}</td>
        <td>${files}</td>
        <td style="white-space:nowrap">
          <button data-mid="${mid}" onclick="signoffMission(this.dataset.mid, true)">Approve</button>
          <button data-mid="${mid}" onclick="signoffMission(this.dataset.mid, false)">Reject</button>
          <button class="danger" data-mid="${mid}" onclick="cancelMissionUi(this.dataset.mid)">Cancel</button>
        </td>
      </tr>`;
    }).join('') + `</tbody></table>`;
}

async function signoffMission(mid, approved) {
  const res = await postJson('/api/team/missions/signoff', {
    mission_id: mid,
    approved,
    verdict: approved ? 'approved' : 'rejected',
    rationale: approved ? 'Approved via Mission Inspector' : 'Rejected via Mission Inspector'
  });
  $('team-msg').textContent = res.ok ? `Mission ${mid} marked ${approved ? 'completed' : 'rejected'}` : `Sign-off failed: ${res.error}`;
  if (inspectedProjectId) inspectProject(inspectedProjectId, inspectedProjectName);
  refresh(false);
}

async function cancelMissionUi(mid) {
  const res = await postJson('/api/team/missions/cancel', {mission_id: mid, reason: 'cancelled_from_dashboard'});
  $('team-msg').textContent = res.ok ? `Cancelled mission ${mid}` : `Cancel failed: ${res.error}`;
  if (inspectedProjectId) inspectProject(inspectedProjectId, inspectedProjectName);
  refresh(false);
}

async function runBridgeDoctor() {
  const btn = $('btn-bridge');
  const box = $('bridge-doctor-box');
  btn.disabled = true; btn.textContent = 'Checking…';
  box.classList.add('open');
  box.innerHTML = '<span class="tag">Running WSL2 bridge diagnostics…</span>';
  try {
    const res = await get('/api/bridge/doctor');
    const doc = res.doctor || res;
    const checks = (doc.checks || []).map(c => {
      const cls = c.ok ? 'ok' : (c.severity === 'warn' ? 'warn' : 'err');
      return `<div style="margin:4px 0"><span class="badge ${cls}">${c.ok ? 'OK' : 'WARN'}</span> <b>${esc(c.name)}</b> <span class="tag mono">${esc(c.detail || '')}</span></div>`;
    }).join('');
    box.innerHTML = `<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px">
      <b>WSL Bridge Doctor · host=${esc(doc.host_os || '?')} · distro=${esc(doc.distro || 'none')}</b>
      <button onclick="$('bridge-doctor-box').classList.remove('open')">Hide</button>
    </div>${checks || `<pre class="code">${esc(JSON.stringify(doc, null, 2))}</pre>`}`;
  } finally {
    btn.disabled = false; btn.textContent = 'Bridge Doctor';
  }
}

async function refresh(forceHealth = false) {
  const btn = $('btn-refresh');
  if (forceHealth) { btn.disabled = true; btn.textContent = 'Checking…'; }
  const [state, health, center, telRes] = await Promise.all([
    get('/api/status'),
    get(forceHealth ? '/api/health?force=1' : '/api/health'),
    get(forceHealth ? '/api/center?force=1' : '/api/center'),
    get('/api/telemetry')
  ]);
  if (forceHealth) { btn.disabled = false; btn.textContent = 'Refresh All'; }
  $('clock').textContent = new Date().toLocaleTimeString();

  const tel = telRes.telemetry || {};
  const engines = Object.entries(health).filter(([k]) => k !== 'error');
  const readyCount = engines.filter(([, d]) => d.status === 'healthy').length;
  $('ready-count').textContent = `${readyCount} of ${engines.length} engines ready`;
  $('engines').innerHTML = engines.length
    ? engines.map(([name, d]) => {
        const [label, bcls, dot] = statusBadge(d.status);
        const t = tel[name];
        const tLine = t && t.total
          ? `24h: ${Math.round((t.success_rate || 0) * 100)}% ok (${t.ok}/${t.total}) · p50 ${t.p50_elapsed_s}s`
          : '';
        const detail = [
          d.version || '',
          d.model_count ? `${d.model_count} models` : '',
          d.base_url || '',
          d.error || (d.status !== 'healthy' ? d.setup_hint : '')
        ].filter(Boolean).join(' · ');
        return `<div class="card">
          <div class="top">
            <span class="name"><span class="dot ${dot}"></span>${esc(name)}</span>
            <span class="badge ${bcls}">${esc(label)}</span>
          </div>
          <div class="meta">${esc(detail || 'Ready')}</div>
          ${tLine ? `<div class="meta num" style="color:var(--gold)">${esc(tLine)}</div>` : ''}
        </div>`;
      }).join('')
    : `<div class="empty">Health unavailable</div>`;

  const team = center.team || {};
  const sk = center.skills || {};
  const cat = center.catalog || {};
  const ocq = center.opencode_qualification || {};
  const sb = center.container_sandbox || {};
  $('center-cards').innerHTML = `
    <div class="card">
      <div class="name">Autonomous Team</div>
      <div class="status">${esc(team.project_count ?? 0)} projects · ${esc(team.mission_count ?? 0)} missions</div>
      <div class="meta">Tier-1 Brains: Neon + Sonnet Med</div>
    </div>
    <div class="card">
      <div class="name">ECC &amp; Skills Pack</div>
      <div class="status">${esc(sk.agent_count ?? 0)} agents · ${esc(sk.skill_count ?? 0)} skills</div>
      <div class="meta">${sk.ecc_mounted ? 'ECC mounted' : 'Local skills only'}</div>
    </div>
    <div class="card">
      <div class="name">Live Model Catalog</div>
      <div class="status">${esc(cat.live ?? 0)} live · ${esc(cat.on_cooldown ?? 0)} cooldown</div>
      <div class="meta">Auto-discovered in SQLite WAL</div>
    </div>
    <div class="card">
      <div class="name">Security &amp; Sandbox</div>
      <div class="status">${ocq.qualified ? 'OC Qualified' : 'OC Canary Needed'}</div>
      <div class="meta">Sandbox: ${esc(sb.available ? (sb.runtime || 'ready') : 'worktree-only')} · Boards RO: ${esc((center.boards || {}).readonly_verified)}</div>
    </div>`;

  const projs = team.projects || [];
  $('projects-table').innerHTML = projs.length
    ? `<table><thead><tr><th>Project</th><th>Status</th><th>Target Branch</th><th>Context</th><th>Actions</th></tr></thead><tbody>` +
      projs.map(p => `<tr>
        <td><b>${esc(p.name)}</b><div class="tag mono">${esc(p.id)} · ${esc(p.repo_path)}</div></td>
        <td><span class="badge ${p.status === 'completed' ? 'ok' : p.status === 'needs_eli' ? 'warn' : 'gold'}">${esc(p.status)}</span></td>
        <td class="mono">${esc(p.target_branch)}</td>
        <td>${p.context_brief ? `<span class="badge ok">${p.context_brief.length} chars</span>` : '<span class="tag">none</span>'}</td>
        <td style="white-space:nowrap">
          <button data-pid="${esc(p.id)}" data-pname="${esc(p.name)}" onclick="inspectProject(this.dataset.pid, this.dataset.pname)">Inspect</button>
          <button data-pid="${esc(p.id)}" data-pname="${esc(p.name)}" onclick="planTeamProject(this.dataset.pid, this.dataset.pname)">Plan DAG</button>
          <button class="primary" data-pid="${esc(p.id)}" onclick="runTeamProject(this.dataset.pid)">Run Team</button>
        </td>
      </tr>`).join('') + `</tbody></table>`
    : `<div class="empty">No autonomous projects yet — create one above (your seeded context attaches automatically).</div>`;

  const escs = team.escalations || [];
  $('esc-count').textContent = `${escs.length} open`;
  $('escalations-box').innerHTML = escs.length
    ? `<table><thead><tr><th>ID</th><th>Category</th><th>Summary</th><th>Action</th></tr></thead><tbody>` +
      escs.map(e => `<tr>
        <td class="mono">${esc(e.id)}</td>
        <td><span class="badge warn">${esc(e.category)}</span></td>
        <td>${esc(e.summary)}</td>
        <td><button data-resolve-esc="${esc(e.id)}" onclick="resolveEscalation(this.dataset.resolveEsc)">Mark Resolved</button></td>
      </tr>`).join('') + `</tbody></table>`
    : `<div class="empty">No escalations awaiting Eli — Tier-1 autonomous gates are green.</div>`;

  const byEng = Object.entries(state.by_engine || {}).map(([k, v]) => `${k}: ${v}`).join(' · ') || 'idle';
  $('activity').innerHTML = `
    <div class="card">
      <div class="name">Active Workers Now</div>
      <div class="status">${esc(state.active_count ?? 0)}</div>
      <div class="meta">${esc(byEng)}</div>
    </div>
    <div class="card">
      <div class="name">Completed Runs</div>
      <div class="status">${esc((state.recent_runs || []).length)}</div>
      <div class="meta">SQLite WAL (~/.harnessxgate/fleet.db)</div>
    </div>`;

  const active = state.active_runs || [];
  $('active-list').innerHTML = active.length
    ? `<table><thead><tr><th>Run</th><th>Engine / Model</th><th>Task</th><th>Elapsed</th><th>Working On</th></tr></thead><tbody>` +
      active.map(r => `<tr>
        <td class="mono">${esc(r.run_id)}</td>
        <td class="mono">${esc(r.engine)} / ${esc(r.model)}</td>
        <td>${esc(r.task)}</td>
        <td class="mono">${esc(r.elapsed_s)}s</td>
        <td>${esc(r.prompt_preview)}</td>
      </tr>`).join('') + `</tbody></table>`
    : '';

  const runs = state.recent_runs || [];
  $('runs').innerHTML = runs.length
    ? runs.map(r => {
        const b = r.ok ? '<span class="badge ok">OK</span>' : '<span class="badge err">FAIL</span>';
        const fo = r.failovers ? ` <span class="badge warn">${esc(r.failovers)} failover</span>` : '';
        return `<tr>
          <td class="mono">${esc(r.run_id)}</td>
          <td>${b}${fo}</td>
          <td class="mono">${esc(r.engine)}<br><span class="tag">${esc(r.model)}</span></td>
          <td>${esc(r.task)}</td>
          <td class="mono">${esc(r.elapsed_s != null ? r.elapsed_s + 's' : '—')}</td>
          <td><div>${esc(r.prompt_preview)}</div>${r.reply_preview ? `<div class="tag mono" style="margin-top:4px">${esc(r.reply_preview)}</div>` : ''}</td>
        </tr>`;
      }).join('')
    : `<tr><td colspan="6" class="empty">No runs yet — type a prompt above to test!</td></tr>`;

  const evEl = $('events');
  const events = (state.recent_events || []).slice().reverse();
  if (events.length) {
    evEl.classList.remove('empty');
    evEl.textContent = events.join('\n');
  } else {
    evEl.classList.add('empty');
    evEl.textContent = 'No events logged yet.';
  }
}

async function runPrompt() {
  const prompt = $('ask-prompt').value.trim();
  if (!prompt) return;
  const btn = $('btn-run');
  const useStream = $('ask-stream') && $('ask-stream').checked;
  const t0 = performance.now();
  btn.disabled = true; btn.textContent = useStream ? 'Streaming…' : 'Running…';
  $('reply-box').style.display = 'block';
  $('reply-meta').textContent = useStream ? 'Streaming live from HarnessXGate v2…' : 'Routing through HarnessXGate v2…';
  $('reply-text').textContent = '';
  const payload = {
    prompt,
    context_brief: $('seeded-brief').value.trim(),
    task: $('ask-task').value,
    engine: $('ask-engine').value
  };
  try {
    if (useStream) {
      $('reply-text').classList.add('stream-caret');
      const r = await fetch('/api/ask/stream', {
        method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-HarnessXGate-Token': DASH_TOKEN},
        body: JSON.stringify(payload)
      });
      if (!r.ok || !r.body) {
        const err = await r.text();
        $('reply-meta').textContent = `Stream error (${r.status})`;
        $('reply-text').textContent = err;
        return;
      }
      const reader = r.body.getReader();
      const decoder = new TextDecoder();
      let buf = '';
      let lastMeta = {};
      while (true) {
        const {value, done} = await reader.read();
        if (done) break;
        buf += decoder.decode(value, {stream: true});
        const parts = buf.split('\n\n');
        buf = parts.pop() || '';
        for (const frame of parts) {
          const line = frame.split('\n').find(l => l.startsWith('data:'));
          if (!line) continue;
          try {
            const ev = JSON.parse(line.slice(5).trim());
            if (ev.type === 'delta' && ev.delta) {
              $('reply-text').textContent += ev.delta;
              lastMeta = ev;
              $('reply-meta').textContent = `Streaming from ${ev.engine || 'fleet'} / ${ev.model || 'auto'}…`;
            } else if (ev.type === 'done') {
              lastMeta = ev;
              if (!ev.ok && !$('reply-text').textContent) {
                $('reply-text').textContent = JSON.stringify(ev.attempts || ev, null, 2);
              }
            }
          } catch {}
        }
      }
      const dt = ((performance.now() - t0) / 1000).toFixed(2);
      if (lastMeta.ok === false) {
        $('reply-meta').textContent = `All engines failed (${dt}s)`;
      } else {
        $('reply-meta').textContent = `Answered by ${lastMeta.engine || 'fleet'} / ${lastMeta.model || 'auto'} in ${lastMeta.elapsed_s || dt}s (SSE)`;
      }
      return;
    }
    const data = await postJson('/api/ask', payload);
    if (data.ok) {
      const fo = (data.failover_from || []).length ? ` · auto-switched after ${data.failover_from.length} retry` : '';
      $('reply-meta').textContent = `Answered by ${data.engine} / ${data.model} in ${data.elapsed_s}s${fo}`;
      $('reply-text').textContent = data.text || '';
    } else {
      $('reply-meta').textContent = `All engines failed (${data.elapsed_s || 0}s)`;
      $('reply-text').textContent = JSON.stringify(data.attempts || data, null, 2);
    }
  } catch (err) {
    $('reply-meta').textContent = 'Request error';
    $('reply-text').textContent = String(err);
  } finally {
    $('reply-text').classList.remove('stream-caret');
    btn.disabled = false; btn.textContent = 'Run Prompt';
    refresh(false);
  }
}

async function clearLog() {
  await fetch('/api/events/clear', {method: 'POST', headers: {'X-HarnessXGate-Token': DASH_TOKEN}});
  refresh(false);
}

async function quitApp() {
  const btn = $('btn-quit');
  if (btn) { btn.disabled = true; btn.textContent = 'Stopping…'; }
  try {
    await fetch('/api/shutdown', {method: 'POST', headers: {'X-HarnessXGate-Token': DASH_TOKEN}});
  } catch {}
  try { window.close(); } catch {}
  document.body.innerHTML = '<div style="padding:48px;text-align:center;color:#94908a;font:15px system-ui">HarnessXGate stopped cleanly. You can close this window.</div>';
}

$('seeded-brief').addEventListener('input', updateContextBadge);
$('ask-prompt').addEventListener('keydown', e => {
  if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) runPrompt();
});

loadConversations();
refresh(false);
setInterval(() => refresh(false), 2000);
</script>
</body>
</html>
""".replace("__VERSION__", __version__)  # nosec B608


def _bridge_doctor_snapshot() -> dict[str, Any]:
    env = wsl_bridge.detect_env()
    rows = wsl_bridge.run_doctor(env, wsl_bridge.live_probes(env))
    if isinstance(rows, dict):
        return rows
    checks = [
        {
            "name": r.check,
            "status": r.status,
            "ok": r.status in (wsl_bridge.PASS, wsl_bridge.SKIP),
            "severity": "warn" if r.status == wsl_bridge.WARN else r.status.lower(),
            "detail": r.detail,
        }
        for r in rows
    ]
    return {
        "host_os": env.system,
        "in_wsl": env.in_wsl,
        "distro": env.distro,
        "ok": wsl_bridge.doctor_exit_code(rows) == 0,
        "checks": checks,
    }


class DashboardHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args: Any) -> None:
        pass

    def _send(self, body: str | bytes, ctype: str, status: int = 200) -> None:
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(data)
        self.wfile.flush()

    def _drain_small_body(self) -> None:
        """Drain tiny unread POST bodies before 4xx close to avoid Windows TCP RST (WinError 10053)."""
        try:
            length = int(self.headers.get("Content-Length") or "0")
            if 0 < length <= 4096:
                self.rfile.read(length)
        except (ValueError, OSError):
            pass

    def _read_json_body(self) -> dict[str, Any] | None:
        ctype = (self.headers.get("Content-Type") or "").lower()
        if "application/json" not in ctype:
            self._send('{"ok": false, "error": "Content-Type must be application/json"}', "application/json", status=415)
            return None
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            self._send('{"ok": false, "error": "Invalid Content-Length"}', "application/json", status=400)
            return None
        if length <= 0 or length > MAX_POST_BYTES:
            self._send('{"ok": false, "error": "Invalid payload size"}', "application/json", status=400)
            return None
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            self._send('{"ok": false, "error": "Invalid JSON"}', "application/json", status=400)
            return None
        if not isinstance(body, dict):
            self._send('{"ok": false, "error": "Expected JSON object"}', "application/json", status=400)
            return None
        return body

    def _host_is_loopback(self) -> tuple[bool, str]:
        """Validate Host header is strictly loopback (127.0.0.1, localhost, or ::1)."""
        host = (self.headers.get("Host") or "").strip().lower()
        if not host:
            return False, ""
        try:
            hostname = (urllib.parse.urlsplit(f"//{host}").hostname or "").lower()
        except ValueError:
            return False, host
        return hostname in ("127.0.0.1", "localhost", "::1"), host

    def do_GET(self) -> None:  # noqa: N802
        ok_host, _ = self._host_is_loopback()
        if not ok_host:
            self._send('{"ok": false, "error": "Forbidden host"}', "application/json", status=403)
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        if path == "/manifest.json":
            self._send(MANIFEST_JSON, "application/manifest+json")
        elif path in ("/api/status", "/api/state"):
            self._send(json.dumps(router.get_fleet_status(events_limit=60), indent=2, ensure_ascii=False), "application/json")
        elif path == "/api/events":
            st = router.get_fleet_status(events_limit=120)
            self._send(json.dumps(list(reversed(st["recent_events"])), indent=2, ensure_ascii=False), "application/json")
        elif path == "/api/health":
            force = qs.get("force", ["0"])[0] == "1"
            self._send(json.dumps(get_health(force=force), indent=2, ensure_ascii=False), "application/json")
        elif path == "/api/telemetry":
            self._send(
                json.dumps({"ok": True, "telemetry": router.get_engine_telemetry()}, indent=2, ensure_ascii=False),
                "application/json",
            )
        elif path == "/api/bridge/doctor":
            self._send(
                json.dumps({"ok": True, "doctor": _bridge_doctor_snapshot()}, indent=2, ensure_ascii=False),
                "application/json",
            )
        elif path == "/api/catalog":
            self._send(
                json.dumps(
                    {"ok": True, "catalog": router.get_store().list_catalog(), "brain_profiles": router.get_brain_profiles()},
                    indent=2,
                    ensure_ascii=False,
                ),
                "application/json",
            )
        elif path == "/api/skills":
            self._send(json.dumps(skills.SkillPackRegistry().summary(), indent=2, ensure_ascii=False), "application/json")
        elif path == "/api/center":
            force = qs.get("force", ["0"])[0] == "1"
            snap = get_center(force=force)
            self._send(json.dumps(snap, indent=2, ensure_ascii=False), "application/json")
        elif path == "/api/conversations":
            agent = (qs.get("agent", ["all"])[0] or "all").strip().lower()
            try:
                limit = max(1, min(int(qs.get("limit", ["25"])[0]), 60))
            except ValueError:
                limit = 25
            res = context_seeder.list_all_conversations(agent=agent, limit=limit)
            self._send(json.dumps(res, indent=2, ensure_ascii=False), "application/json")
        elif path == "/api/team/projects":
            self._send(json.dumps({"ok": True, "projects": router.get_store().list_projects()}, indent=2, ensure_ascii=False), "application/json")
        elif path == "/api/team/missions":
            pid = (qs.get("project_id", [""])[0] or "").strip() or None
            self._send(json.dumps({"ok": True, "missions": router.get_store().list_missions(project_id=pid)}, indent=2, ensure_ascii=False), "application/json")
        elif path == "/api/team/escalations":
            status_f = qs.get("status", ["open"])[0]
            self._send(
                json.dumps({"ok": True, "escalations": router.get_store().list_escalations(status_f or None)}, indent=2, ensure_ascii=False),
                "application/json",
            )
        elif path.startswith("/api/"):
            self._send('{"error": "Not found"}', "application/json", status=404)
        else:
            html = HTML.replace("__DASH_TOKEN__", _RUN_TOKEN or "")
            self._send(html, "text/html; charset=utf-8")

    def _post_guard_ok(self) -> bool:
        """Host must be loopback (DNS-rebinding), Origin if present must match loopback Host, token if set."""
        ok_host, host = self._host_is_loopback()
        if not ok_host:
            self._drain_small_body()
            self._send('{"ok": false, "error": "Forbidden host"}', "application/json", status=403)
            return False
        origin = (self.headers.get("Origin") or "").strip()
        if origin:
            parsed = urllib.parse.urlparse(origin)
            origin_host = (parsed.hostname or "").lower()
            try:
                req_port = urllib.parse.urlsplit(f"//{host}").port
            except ValueError:
                req_port = None
            port_ok = (parsed.port is None or req_port is None or parsed.port == req_port)
            if origin_host not in ("127.0.0.1", "localhost", "::1") or not port_ok:
                self._drain_small_body()
                self._send('{"ok": false, "error": "Forbidden origin"}', "application/json", status=403)
                return False
        if _RUN_TOKEN and not secrets.compare_digest(self.headers.get("X-HarnessXGate-Token") or "", _RUN_TOKEN):
            self._drain_small_body()
            self._send('{"ok": false, "error": "Bad or missing dashboard token"}', "application/json", status=403)
            return False
        return True

    def do_POST(self) -> None:  # noqa: N802
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/events/clear":
            if not self._post_guard_ok():
                return
            router.clear_events()
            self._send('{"ok": true}', "application/json")
            return
        if path == "/api/shutdown":
            if not self._post_guard_ok():
                return
            self._send('{"ok": true, "message": "Shutting down HarnessXGate"}', "application/json")
            srv = _ACTIVE_SERVER
            if srv is not None:
                threading.Thread(target=srv.shutdown, daemon=True).start()
            return
        if path == "/api/catalog/refresh":
            if not self._post_guard_ok():
                return
            res = router.refresh_model_catalog()
            self._send(json.dumps(res, ensure_ascii=False), "application/json")
            return
        if path == "/api/engines/opencode/start":
            if not self._post_guard_ok():
                return
            res = router.start_opencode_service()
            self._send(json.dumps(res, ensure_ascii=False), "application/json")
            return
        if path == "/api/engines/opencode/qualify":
            if not self._post_guard_ok():
                return
            res = sandbox.run_opencode_canary()
            self._send(json.dumps(res, ensure_ascii=False), "application/json")
            return
        if path == "/api/engines/deepai/start":
            if not self._post_guard_ok():
                return
            res = router.start_deepai_server()
            self._send(json.dumps(res, ensure_ascii=False), "application/json")
            return
        if path == "/api/context/seed":
            if not self._post_guard_ok():
                return
            body = self._read_json_body()
            if body is None:
                return
            raw_sources = body.get("sources")
            if not isinstance(raw_sources, list) or not raw_sources:
                self._send('{"ok": false, "error": "sources list is required"}', "application/json", status=400)
                return
            res = context_seeder.seed_project_context(
                sources=[str(s) for s in raw_sources[:12]],
                goal=str(body.get("goal") or ""),
                project_id=body.get("project_id"),
                use_freellmapi=bool(body.get("use_freellmapi", True)),
            )
            self._send(json.dumps(res, ensure_ascii=False), "application/json")
            return
        if path == "/api/team/projects/create":
            if not self._post_guard_ok():
                return
            body = self._read_json_body()
            if body is None:
                return
            name = str(body.get("name") or "").strip()
            if not name:
                self._send('{"ok": false, "error": "Project name is required"}', "application/json", status=400)
                return
            res = team.create_project(
                name=name,
                repo_path=str(body.get("repo_path") or _dashboard_workdir()),
                target_branch=body.get("target_branch"),
                automerge_main=bool(body.get("automerge_main", False)),
                context_brief=str(body.get("context_brief") or ""),
                context_sources=body.get("context_sources"),
            )
            self._send(json.dumps(res, ensure_ascii=False), "application/json")
            return
        if path == "/api/team/projects/plan":
            if not self._post_guard_ok():
                return
            body = self._read_json_body()
            if body is None:
                return
            pid = str(body.get("project_id") or "").strip()
            if not pid:
                self._send('{"ok": false, "error": "project_id is required"}', "application/json", status=400)
                return
            res = team.plan_project(
                project_id=pid,
                goal=str(body.get("goal") or ""),
                missions_spec=body.get("missions"),
                use_brain=not bool(body.get("missions")),
            )
            self._send(json.dumps(res, ensure_ascii=False), "application/json")
            return
        if path == "/api/team/projects/run":
            if not self._post_guard_ok():
                return
            body = self._read_json_body()
            if body is None:
                return
            pid = str(body.get("project_id") or "").strip()
            if not pid or not router.get_store().get_project(pid):
                self._send('{"ok": false, "error": "Unknown project_id"}', "application/json", status=404)
                return
            try:
                max_w = max(1, min(int(body.get("max_workers", 3)), 6))
            except (ValueError, TypeError):
                self._send('{"ok": false, "error": "max_workers must be an integer"}', "application/json", status=400)
                return
            threading.Thread(
                target=team.run_project,
                kwargs={"project_id": pid, "max_workers": max_w, "headless_review": True},
                daemon=True,
            ).start()
            self._send(json.dumps({"ok": True, "project_id": pid, "status": "started"}), "application/json")
            return
        if path == "/api/team/escalations/resolve":
            if not self._post_guard_ok():
                return
            body = self._read_json_body()
            if body is None:
                return
            eid = str(body.get("escalation_id") or "").strip()
            if not eid:
                self._send('{"ok": false, "error": "escalation_id required"}', "application/json", status=400)
                return
            rec = router.get_store().resolve_escalation(eid, str(body.get("resolution") or "resolved"))
            self._send(json.dumps({"ok": bool(rec), "escalation": rec}, ensure_ascii=False), "application/json")
            return
        if path == "/api/team/missions/signoff":
            if not self._post_guard_ok():
                return
            body = self._read_json_body()
            if body is None:
                return
            mid = str(body.get("mission_id") or "").strip()
            if not mid:
                self._send('{"ok": false, "error": "mission_id required"}', "application/json", status=400)
                return
            store = router.get_store()
            mission = store.get_mission(mid)
            if not mission:
                self._send('{"ok": false, "error": "Unknown mission_id"}', "application/json", status=404)
                return
            approved = bool(body.get("approved", True))
            verdict = str(body.get("verdict") or ("approved" if approved else "rejected"))
            rationale = str(body.get("rationale") or "")[:400]
            team.record_signoff(
                mission_id=mid,
                reviewer="operator",
                family="human",
                approved=approved,
                notes=rationale,
            )
            mission = store.get_mission(mid) or mission
            result = dict(mission.get("result") or {})
            result["verdict"] = verdict
            result["operator_signoff"] = {
                "approved": approved,
                "verdict": verdict,
                "rationale": rationale,
                "at": time.time(),
            }
            mission["result"] = result
            mission["status"] = "completed" if approved else "rejected"
            store.upsert_mission(mission)
            router._emit_event(f"[team] mission={mid} signoff approved={approved}")
            self._send(json.dumps({"ok": True, "mission": mission}, ensure_ascii=False), "application/json")
            return
        if path == "/api/team/missions/cancel":
            if not self._post_guard_ok():
                return
            body = self._read_json_body()
            if body is None:
                return
            mid = str(body.get("mission_id") or "").strip()
            if not mid:
                self._send('{"ok": false, "error": "mission_id required"}', "application/json", status=400)
                return
            res = team.cancel_mission(mid, reason=str(body.get("reason") or "cancelled_by_operator"))
            status_code = 200 if res.get("ok") else 404
            self._send(json.dumps(res, ensure_ascii=False), "application/json", status=status_code)
            return
        if path == "/api/ask/stream":
            if not self._post_guard_ok():
                return
            body = self._read_json_body()
            if body is None:
                return
            prompt = str(body.get("prompt", "")).strip()
            if not prompt:
                self._send('{"ok": false, "error": "Prompt is required"}', "application/json", status=400)
                return
            ctx_brief = str(body.get("context_brief") or "").strip()
            effective_prompt = (
                f"## Seeded Prior Context\n{ctx_brief[:4500]}\n\n## Current Request\n{prompt}" if ctx_brief else prompt
            )
            engine = str(body.get("engine", "auto"))
            task = str(body.get("task", "auto"))
            if engine not in {"auto", "opencode", "copilot", "freellmapi", "deepai", "ollama"}:
                engine = "auto"
            if task not in {"auto", "quick", "code", "deep", "review"}:
                task = "auto"
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
            self.end_headers()
            try:
                for chunk in router.stream_ask(
                    prompt=effective_prompt,
                    engine=engine,
                    task=task,
                    workdir=_dashboard_workdir(),
                    timeout=120.0,
                ):
                    frame = f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode()
                    self.wfile.write(frame)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                logger.debug("SSE client disconnected early")
            except Exception as exc:
                logger.warning("SSE stream failed: %s", exc)
                try:
                    err_frame = f"data: {json.dumps({'type': 'done', 'ok': False, 'error': str(exc)})}\n\n".encode()
                    self.wfile.write(err_frame)
                    self.wfile.flush()
                except OSError:
                    pass
            return
        if path == "/api/ask":
            if not self._post_guard_ok():
                return
            body = self._read_json_body()
            if body is None:
                return
            prompt = str(body.get("prompt", "")).strip()
            if not prompt:
                self._send('{"ok": false, "error": "Prompt is required"}', "application/json", status=400)
                return
            ctx_brief = str(body.get("context_brief") or "").strip()
            effective_prompt = f"## Seeded Prior Context\n{ctx_brief[:4500]}\n\n## Current Request\n{prompt}" if ctx_brief else prompt
            engine = str(body.get("engine", "auto"))
            task = str(body.get("task", "auto"))
            if engine not in {"auto", "opencode", "copilot", "freellmapi", "deepai", "ollama"}:
                engine = "auto"
            if task not in {"auto", "quick", "code", "deep", "review"}:
                task = "auto"
            res = router.dispatch_ask(
                prompt=effective_prompt,
                engine=engine,
                task=task,
                workdir=_dashboard_workdir(),
                failover=True,
                allow_cross_engine_failover=(engine == "auto"),
                timeout=120.0,
            )
            self._send(json.dumps(res, ensure_ascii=False), "application/json")
            return
        self._send('{"error": "Not found"}', "application/json", status=404)


def run_server(
    host: str = "127.0.0.1",
    port: int = 7878,
    *,
    on_ready: Any | None = None,
) -> int:
    global _RUN_TOKEN, _ACTIVE_SERVER
    _RUN_TOKEN = os.environ.get("HARNESSXGATE_DASHBOARD_TOKEN", "").strip() or secrets.token_urlsafe(24)
    server = http.server.ThreadingHTTPServer((host, port), DashboardHandler)
    _ACTIVE_SERVER = server
    actual_port = int(server.server_address[1])
    try:
        print(f"HarnessXGate v{__version__} Command Center running at http://{host}:{actual_port}  (Ctrl+C to stop)")
    except Exception:
        pass
    if callable(on_ready):
        threading.Thread(target=on_ready, args=(actual_port,), daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        _ACTIVE_SERVER = None
        _RUN_TOKEN = None
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(run_server())
