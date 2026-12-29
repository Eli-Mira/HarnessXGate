# HarnessXGate

[![CI](https://github.com/Eli-Mira/HarnessXGate/actions/workflows/ci.yml/badge.svg)](https://github.com/Eli-Mira/HarnessXGate/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![Zero Runtime Deps](https://img.shields.io/badge/dependencies-zero%20stdlib--only-brightgreen.svg)](#)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow.svg)](LICENSE)

Unified autonomous project maker, 5-engine model router with adaptive telemetry failover, cross-agent context seeder, pluggable `affaan-m/ecc` skill orchestrator, local web/app Command Center (`:7878` with live SSE streaming & Mission Inspector), CLI (`hxg`), and stdio MCP server — built strictly on the Python 3.10+ standard library with **zero external runtime dependencies**.

Combine **OpenCode**, **GitHub Copilot CLI**, **FreeLLMAPI / OpenAI-compatible endpoints**, **DeepAI Code**, and **Ollama** behind one dashboard, one CLI, and one MCP server. When an engine hits a rate limit or goes offline, HarnessXGate persists per-model cooldowns in SQLite WAL and fails over automatically using rolling telemetry.

> **Requirements:** Python 3.10+ (standard library only).
> **Desktop App Mode:** `HarnessXGate.exe` (or `hxg app`) runs the lightweight loopback daemon and opens a standalone frameless browser app window (Edge/Chrome `--app=http://127.0.0.1:<port>`), avoiding Electron's RAM overhead while feeling like a native desktop app.

---

## One-Command Install (Pinned Release · Checksum-Verifiable)

Installers pin to a release tag (`HARNESSXGATE_REF`, default `v2.0.0`) rather than floating `main`, and support optional `HARNESSXGATE_ARCHIVE_SHA256` verification.

### Windows — Command Prompt (`cmd`)
```cmd
curl -fsSL https://raw.githubusercontent.com/Eli-Mira/HarnessXGate/v2.0.0/install.cmd -o "%TEMP%\hxg.cmd" && "%TEMP%\hxg.cmd"
```

### Windows — PowerShell
```powershell
irm https://raw.githubusercontent.com/Eli-Mira/HarnessXGate/v2.0.0/install.ps1 | iex
```

### macOS / Linux / WSL
```bash
curl -fsSL https://raw.githubusercontent.com/Eli-Mira/HarnessXGate/v2.0.0/install.sh | bash
```

### Or via `pip`
```bash
pip install git+https://github.com/Eli-Mira/HarnessXGate.git
hxg
```

> **Requirements:** Only **Python 3.10+** (zero extra `pip` packages needed!).

---

## How to Use (For Beginners — 30 Seconds)

1. **Open the Dashboard:** Type `hxg` in your terminal (opens `http://127.0.0.1:7878` in your browser).
2. **Check Your Engines:** You only need **one** green (`Ready`) engine to start:
   - **OpenCode (Free):** `curl -fsSL https://opencode.ai/install | bash`
   - **Ollama (100% Offline & Free):** Install from [ollama.com](https://ollama.com) and run `ollama pull qwen2.5-coder`
   - **GitHub Copilot CLI:** `copilot login`
   - **FreeLLMAPI / OpenRouter / Groq:** Run `hxg setup` and paste your URL + API key.
3. **Ask Anything:** Type your question in the **Quick Ask** box on the web dashboard (or run `hxg ask "Explain recursion simply"` in your terminal).

---

## CLI Commands

| Command | What it does |
|---|---|
| `hxg` (or `hxg ui` / `hxg app`) | Starts the live Command Center at `http://127.0.0.1:7878` (browser or standalone frameless browser app window) |
| `hxg ask "your prompt"` | Runs a prompt with automatic model & adaptive engine failover (`--task quick\|code\|deep\|review`) |
| `hxg health` / `hxg catalog` | Shows live engine health, model discovery catalog, and per-model rate-limit cooldowns |
| `hxg status` | Shows active running workers, rolling telemetry, and recent events |
| `hxg context list\|seed` | Ingests & redacts prior Antigravity, Hermes, Copilot, DeepAI, OpenCode, or Claude sessions into a `PROJECT_BRIEF` |
| `hxg skills` / `hxg team` | Routes pluggable ECC skills and runs autonomous parallel git-worktree missions with Tier-0/1 gates |
| `hxg center` / `hxg qualify` | Read-only multi-project board HUD (`SHA-256` verified) and OpenCode version canary qualification |
| `hxg watch` | Opens a live auto-refreshing terminal monitor |
| `hxg setup` | 30-second guided setup wizard for API URLs & keys (`0600` permissions) |
| `hxg mcp` | Runs the stdio MCP server (`fleet_*`, `team_*`, `center_snapshot` — 10 tools) |
| `hxg bridge doctor` | Diagnoses WSL <-> Windows interop, path translation, binaries, ports and quoting hazards |
| `hxg bridge path <path>` | Converts a path between Windows and Linux forms (`--to windows\|linux`) |
| `hxg bridge exec --side windows\|linux -- <cmd>` | Runs one command on the chosen side (argv only, no shell) |

See [docs/WSL_BRIDGE.md](docs/WSL_BRIDGE.md) for the bridge rules and trust boundary.

---

## Connect to AI Coding Tools (MCP)

### OpenCode
Add this line to `~/.config/opencode/opencode.json`:
```json
{"mcp":{"servers":{"harnessxgate":{"type":"local","command":["hxg","mcp"]}}}}
```

Full setup for every client lives in [docs/MCP.md](docs/MCP.md).

### Antigravity (`agy`)
```bash
agy mcp add harnessxgate hxg mcp
```

### Claude Desktop / Cursor / Hermes
Add to your MCP config:
```json
{
  "mcpServers": {
    "harnessxgate": {
      "command": "hxg",
      "args": ["mcp"]
    }
  }
}
```

---

## Privacy & Safety
- Runs **100% locally on `127.0.0.1`** — zero cloud telemetry, zero tracking.
- API keys are read from environment variables or `~/.harnessxgate/.env`; if you use `hxg setup`, the key is stored in `~/.harnessxgate/config.json` with owner-only (`0600`) permissions and entered via hidden input. Keys are never logged or printed. A generic `OPENAI_API_KEY` is never forwarded to your FreeLLMAPI/OpenAI-compatible endpoint.
- Dashboard `POST` endpoints require a per-run token plus `application/json`, and reject non-loopback `Host` / cross-origin requests.
- Prompt/reply previews in local state & logs are hashed by default; set `HARNESSXGATE_PERSIST_PREVIEW=1` to keep readable excerpts.
- Non-agentic OpenCode calls never pass `--auto`; an explicitly chosen engine no longer silently falls through to a cloud engine.
- See `docs/FLEET_ROUTER.md` for the standalone predecessor repo.

## License
MIT — built by **EliLain**.
