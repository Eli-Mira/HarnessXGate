# HarnessXGate v2 — Unified Autonomous Project Maker & AI Command Center Architecture

> **Single Source of Truth** unifying **HarnessXGate**, **fleet-router**, **Project X** (S2 Autonomous Engineering + AI Command Center), and **`affaan-m/ecc`** (Everything Claude Code) behind one zero-dependency Python 3.10+ stdlib engine.

---

## 1. Design Principles & Settled Decisions

| Area | Decision |
| --- | --- |
| **Canonical Engine** | `HarnessXGate` (`hxg`) is the single canonical, zero-pip-dependency engine. `fleet-router` delegates to it as a thin compatibility shim. All machine-specific paths and keys are strictly env/config-driven (`~/.harnessxgate/config.json`, `0600`) so the repo stays clean for public MIT distribution. |
| **Multi-Engine Fleet + Live Catalog** | Unifies **5 engines**: OpenCode (native/WSL), GitHub Copilot CLI (with Windows `npm-loader.js` bypass), FreeLLMAPI / OpenAI-compatible routers, DeepAI Code (dynamic port + SSE + `pi` CLI agentic), and Ollama (offline). Models are auto-discovered live with TTL caching and per-(engine, model) rate-limit cooldowns so added/removed models never break routing. |
| **Dual-Mode / Dual-Brain Tier-1 Layer** | Supports both **host-driven mode** (e.g., Antigravity on Gemini 4 Neon or Claude/Copilot on Claude Sonnet Medium steering the team via MCP) and **headless mode** (`hxg team` invoking configured Primary + Advisor Brain routes). **Neon** + **Sonnet Med** collaborate as cross-family Planner / Architect / Advisor / Reviewer. |
| **Old-Session Context Seeding** | `hxg context seed` / `fleet_context_seed` ingests prior OpenCode, Copilot, DeepAI, Antigravity (`transcript.jsonl`), Obsidian/Markdown, and FreeLLMAPI contexts, strips secrets/PII first, and distills a compact token-budgeted `PROJECT_BRIEF` using **FreeLLMAPI** (with deterministic extractive fallback when offline). |
| **Pluggable ECC Pack & Dynamic Skill Routing** | Mounts `affaan-m/ecc` externally via `HARNESSXGATE_ECC_DIR` (or auto-discovered local pack) plus `~/.agents/skills`, with SHA-256 skill pinning and S2 category scoring. Tier-1 Brains dynamically assign only the role/task-relevant `agents/*.md` and `SKILL.md` slices per worker. |
| **Autonomous Tier-1 Sign-Off vs. "Needs Eli ONLY"** | Coding workers execute in parallel isolated **git worktrees** (`hxg/<mission-id>`). When tests pass + Tier-0 static security is clean + **Tier-1 cross-family consensus approves**, the engine auto-merges to the project target/staging branch (and local `main` only if `automerge_main=true` is explicitly armed). Human escalation fires **ONLY** for external pushes/releases, Brain deadlocks, exhausted self-repair loops (default `3`), destructive/credential/shared-config ops, or unresolvable product ambiguity. |
| **Fail-Closed Security & Sandbox** | **Tier-0 (every mission, stdlib Python):** secret leak scan, diff path-scope enforcement, dangerous shell audit, strict engine pinning. **Tier-1 (auth, permissions, audit, money, migrations, posting, hooks, MCP configs):** ECC `security-reviewer` / `harness-audit` + mandatory different-family Brain sign-off (fails closed). Supports Podman-first / Docker `verify-isolation` container sandboxing and honest canary-gated OpenCode version qualification. |
| **Persistence & Concurrency** | Upgraded from flat JSON to **Python stdlib SQLite in WAL mode** (`~/.harnessxgate/fleet.db`) for crash-safe parallel DAG execution, model cooldowns, escalation inbox, and ECC instincts/memory — while keeping JSON snapshots (`fleet_state.json`) and `fleet_events.log` compatible. |
| **App Mode & Low Host Footprint** | Instead of a heavy 300–500 MB Electron binary, HarnessXGate runs as a ~20 MB stdlib loopback daemon + installable PWA (`manifest.json`) launched in a standalone frameless desktop app window via `hxg app` (Chrome/Edge `--app=http://127.0.0.1:7878`), minimizing CPU/RAM load on the host while offloading heavy test/sandbox runs to Podman/Docker containers. |
| **Unified Read-Only AI Command Center** | Integrates Project X's read-only multi-project board aggregator (`registry/*.toml`, SHA-256 read-only invariant checks, git findings, OpenCode qualification status) into the live `:7878` Command Center & `center_snapshot` MCP tool. |

---

## 2. Layered System Architecture

```text
┌─────────────────────────────────────────────────────────────────────────┐
│ Operator Surfaces                                                       │
│  · `hxg app` (standalone desktop app window / PWA) & `:7878` Web HUD   │
│  · `hxg` CLI (`ask`, `team`, `context`, `skills`, `center`, `qualify`) │
│  · MCP stdio server (`fleet_*`, `team_*`, `center_*`)                  │
│  · `fleet-router` thin compatibility shim                              │
├─────────────────────────────────────────────────────────────────────────┤
│ Tier-1 Brain & Autonomous Team Layer (`team.py`, `skills.py`,          │
│                                       `context_seeder.py`)              │
│  · Host-driven OR Headless Dual-Brain (Neon + Sonnet Med)              │
│  · Multi-source Secret-Redacted Context Seeder (FreeLLMAPI-distilled)  │
│  · Pluggable `affaan-m/ecc` + S2 Skill Router (SHA-256 pinned)         │
│  · Persistent DAG Scheduler + Parallel Git Worktrees + Self-Repair     │
│  · Autonomous Tier-1 Consensus Sign-Off + "Needs Eli ONLY" Inbox       │
├─────────────────────────────────────────────────────────────────────────┤
│ Fail-Closed Security & Isolation Layer (`sandbox.py`)                   │
│  · Tier-0: Secret scanner, path-scope enforcement, command audit       │
│  · Tier-1: Protected-path detector + different-family review gate      │
│  · Podman-first / Docker disposable container sandbox (`--network=none`)│
│  · Honest OpenCode version qualification canary guard                  │
├─────────────────────────────────────────────────────────────────────────┤
│ Unified Multi-Engine Router & Live Catalog (`router.py`)                │
│  · OpenCode (native/WSL) · Copilot CLI (`npm-loader.js`) · FreeLLMAPI  │
│  · DeepAI Code (SSE + `pi` CLI) · Ollama (offline)                     │
│  · Live Model Discovery + Task Classifier + Per-Model 429 Cooldowns    │
├─────────────────────────────────────────────────────────────────────────┤
│ Persistence & Read-Only Command Center (`store.py`, `command_center.py`)│
│  · Stdlib SQLite WAL (`~/.harnessxgate/fleet.db`) + JSON HUD snapshots │
│  · Read-only multi-project TOML aggregator with SHA-256 no-write check │
└─────────────────────────────────────────────────────────────────────────┘
```

---

## 3. Module Breakdown (`harnessxgate/`)

| Module | Responsibility |
| --- | --- |
| `store.py` | SQLite WAL database (`runs`, `events`, `model_catalog`, `projects`, `missions`, `escalations`, `instincts`), stale-run reaper, rate-limit cooldown tracking, rolling 24h engine telemetry (`get_engine_telemetry`), legacy JSON state mirror. |
| `classifier.py` | Task classifier (`quick`, `code`, `deep`, `review`), curated/free model ladders, Tier-1 Brain profiles, and rate-limit detection. |
| `catalog.py` | Live multi-engine model discovery, cooldown filtering, and rolling telemetry adaptive engine ranking (`rank_engines_adaptive`). |
| `drivers.py` | Isolated engine drivers (`opencode`, `copilot`, `freellmapi` + SSE `stream_freellmapi`, `deepai` HTTP SSE & `pi` CLI, `ollama`), health checks, service launchers, and session inspectors. |
| `routing_profiles.py` | Provider-aware free-tier & strong-tier routing profiles (`Nara`, `Kitani`, `Inferway`, `Malibu`, `Pollinations`, `OpenRouter :free`). |
| `router.py` | Compact (<600-line) public router facade re-exporting symbols cleanly, orchestrating failover, `stream_ask()` SSE streaming, and `dispatch_brain()`. |
| `wsl_bridge.py` | Deterministic Windows <-> WSL2 path translation, quoting hazard detector, safe argv-only cross-side `exec`, and `bridge doctor` diagnostics. |
| `skills.py` | Pluggable `affaan-m/ecc` loader (`agents/*.md`, `skills/*/SKILL.md`) + local skills discovery, S2 category scoring, SHA-256 pinning/conflict checks, Tier-1 dynamic skill selector, `pack sync`. |
| `context_seeder.py` | Multi-source transcript/session/markdown ingestion (Antigravity, Hermes/Lain, Copilot, DeepAI, OpenCode, Claude, Obsidian/docs), regex secret/PII redactor, FreeLLMAPI-backed brief distillation with offline fallback. |
| `sandbox.py` | Tier-0 diff/secret/scope/command scanner, Tier-1 protected-path detector, Podman-first/Docker container sandbox runner (`--network=none`), ECC `scripts/harness-audit.js` integration, OpenCode qualification canary guard. |
| `team.py` | Autonomous project & DAG mission engine, bounded repo-map & learned instincts read-back injection, parallel git worktree pool, bounded auto-conflict resolver, safe `cancel_mission`, self-repair loop (max 3), Tier-1 cross-family consensus sign-off, Eli-only escalation queue. |
| `command_center.py` | Read-only multi-project TOML registry scanner with SHA-256 immutability verification, git health findings, and unified Command Center HUD snapshot builder. |
| `dashboard.py` | Hardened loopback HTTP server (`:7878`, per-run CSRF token, `Host`/`Origin` checks), live SSE `/api/ask/stream`, Mission Inspector (`signoff`/`cancel`), Bridge Doctor & Adaptive Telemetry HUD, PWA `manifest.json`. |
| `desktop_app.py` | Standalone Windows `.exe` / `hxg app` single-instance launcher opening a frameless browser app window (`Edge`/`Chrome --app=`) without Electron overhead. |
| `mcp_server.py` | Zero-dependency JSON-RPC stdio MCP server (UTF-8 safe on Windows) exposing `fleet_health`, `fleet_status`, `fleet_ask`, `fleet_sessions`, `fleet_catalog`, `fleet_context_seed`, `fleet_skills`, `team_project`, `team_mission`, `center_snapshot`. |
| `cli.py` | Unified `hxg` CLI (`ui`, `app`, `health`, `status`, `catalog`, `ask`, `sessions`, `context`, `skills`, `pack`, `team`, `escalations`, `center`, `qualify`, `bridge`, `watch`, `mcp`, `setup`). |

---

## 4. Security & Operational Invariants

1. **Zero Secret Leakage:** API keys and tokens are read strictly in memory (`0600` config / env). All persisted prompt previews, seeded context briefs, and event logs pass through redaction before touching disk.
2. **Read-Only Board Guarantee:** `command_center.py` hashes every registered project board file before and after aggregation and raises an error if any SHA-256 digest changes.
3. **Fail-Closed Tier-1:** Any mission touching protected paths (`auth`, `permission`, `audit`, `money`, `billing`, `migration`, `posting`, `hook`, `mcp`, `security`) automatically escalates to Tier-1 and requires different-family Brain approval before merge.
4. **No Silent Cross-Engine Leakage:** Explicit `--engine` pinning never silently falls over to an unrequested cloud engine. `--no-freellmapi` hard-blocks FreeLLMAPI and `freellmapi/*` routes.
5. **No Unapproved External Side Effects:** Autonomous Tier-1 sign-off covers local worktree verification and target/staging branch merges only; `git push`, tags, public releases, credential edits, and shared global config mutations always route to the Eli-only escalation inbox.
