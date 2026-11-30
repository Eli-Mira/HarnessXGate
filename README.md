# HarnessXGate

**Zero-dependency multi-engine free AI router** — Auto-failover across 16+ providers, live web dashboard, MCP server, one-command installer.

---

## What this actually does

You have free AI engines scattered everywhere: OpenCode (local, no API key), GitHub Copilot (if you have a subscription), FreeLLMAPI/OpenRouter (340+ models), Ollama (100% offline). HarnessXGate puts them behind one CLI (`hxg`), one web dashboard (`http://127.0.0.1:7878`), and one MCP server. When one engine hits a rate limit or goes down, it automatically fails over to the next. You keep working.

No `pip install` required beyond Python 3.10+. The engines run as subprocesses — zero extra dependencies.

---

## Architecture

![HarnessXGate Architecture](docs/architecture.html)

<details>
<summary>Open architecture diagram (opens in browser)</summary>

[View full interactive diagram →](docs/architecture.html)

</details>

---

## One-Command Install (Opens Dashboard Automatically)

### Windows — Command Prompt (`cmd`)
```cmd
curl -fsSL https://raw.githubusercontent.com/Eli-Mira/HarnessXGate/main/install.cmd -o "%TEMP%\hxg.cmd" && "%TEMP%\hxg.cmd"
```

### Windows — PowerShell
```powershell
irm https://raw.githubusercontent.com/Eli-Mira/HarnessXGate/main/install.ps1 | iex
```

### macOS / Linux / WSL
```bash
curl -fsSL https://raw.githubusercontent.com/Eli-Mira/HarnessXGate/main/install.sh | bash
```

### Or via `pip`
```bash
pip install git+https://github.com/Eli-Mira/HarnessXGate.git
hxg
```

> **Requirements:** Only **Python 3.10+** (zero extra `pip` packages needed!).

---

## Quick Start (30 Seconds)

1. **Open the Dashboard:** Type `hxg` in your terminal — opens `http://127.0.0.1:7878` in your browser.
2. **Check Your Engines:** You only need **one** green (`Ready`) engine:
   - **OpenCode (Free):** `curl -fsSL https://opencode.ai/install | bash`
   - **Ollama (100% Offline & Free):** Install from [ollama.com](https://ollama.com) and run `ollama pull qwen2.5-coder`
   - **GitHub Copilot CLI:** `copilot login`
   - **FreeLLMAPI / OpenRouter / Groq:** Run `hxg setup` and paste your URL + API key.
3. **Ask Anything:** Type your question in the **Quick Ask** box on the web dashboard (or run `hxg ask "Explain recursion simply"` in your terminal).

---

## CLI Commands

| Command | What it does |
|---|---|
| `hxg` (or `hxg ui`) | Starts the live web dashboard at `http://127.0.0.1:7878` |
| `hxg ask "your prompt"` | Runs a prompt with automatic model & engine failover (`--task quick\|code\|deep\|review`) |
| `hxg health` | Shows which AI engines are ready right now |
| `hxg status` | Shows active running workers, engine counts, and recent events |
| `hxg watch` | Opens a live auto-refreshing terminal monitor |
| `hxg setup` | 30-second guided setup wizard for API URLs & keys |
| `hxg mcp` | Runs the stdio MCP server (`fleet_health`, `fleet_ask`, `fleet_sessions`) |

---

## MCP Server (Connect to Your AI Tools)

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

**Exposed tools:**
- `fleet_health` — engine status + latency
- `fleet_ask` — route prompt with auto-failover
- `fleet_sessions` — active workers + events

---

## Engine Fallback Chain (In Order)

| Engine | Type | Cost | Notes |
|---|---|---|---|
| **OpenCode** | Local subprocess | Free | Preferred — no API key, runs on your machine |
| **GitHub Copilot CLI** | `gh copilot` | Free* | Requires `copilot login` (*free for subscribers) |
| **FreeLLMAPI / OpenRouter** | OpenAI-compatible HTTP | Free tier | 340+ models via smartnfast router (Gemini/DeepSeek) |
| **Ollama** | Local LLM | Free | 100% offline — `ollama pull qwen2.5-coder` |

DeepAI is **blocked by design** — API key is literal `$T3_DEEPAI_TOKEN`, GUI-only per Eli's decision.

---

## Privacy & Safety

- Runs **100% locally on `127.0.0.1`** — zero cloud telemetry, zero tracking.
- API keys read from environment variables or `~/.harnessxgate/.env` in memory only, never logged.
- One-command installers are just `curl | bash` / `irm | iex` — inspect them first if you're paranoid (they're short).

---

## Project Structure

```
harnessxgate/
├── harnessxgate/
│   ├── __init__.py
│   ├── __main__.py          # Typer CLI entry
│   ├── cli.py               # Commands: ask, health, status, watch, setup, mcp
│   ├── router.py            # Task classification → engine selection + failover
│   ├── watch.py             # Health checks every 30s
│   ├── dashboard.py         # FastAPI + Jinja2 + htmx (no React build)
│   └── mcp_server.py        # FastMCP stdio server
├── install.sh               # macOS/Linux/WSL
├── install.ps1              # Windows PowerShell
├── install.cmd              # Windows Command Prompt
├── pyproject.toml
├── tests/test_harnessxgate.py
├── LICENSE
└── README.md
```

---

## Verification

```bash
# Run tests
python -m pytest tests/ -v

# Health check
hxg health
# Should show at least one engine as "Ready"

# Quick ask
hxg ask "What is 2+2?" --task quick
```

---

## License

MIT — built by **EliLain**.

---

*Egypt (UTC+3) • Python 3.14 • FastAPI • FastMCP • Zero deps*