# HarnessXGate

Free AI multi-engine router, live web dashboard, and MCP server — zero dependencies, one command to install.

HarnessXGate unifies OpenCode, GitHub Copilot CLI, FreeLLMAPI (or any OpenAI-compatible endpoint), and Ollama behind a single CLI (`hxg`), a live web dashboard, and an MCP server. When one engine hits a rate limit or goes offline, it automatically fails over to the next available engine without stopping your work.

---

## Install

Requires **Python 3.10+**. No extra `pip` packages needed.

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

---

## Quick Start

1. **Open the dashboard**: Run `hxg` (opens `http://127.0.0.1:7878` in your browser).
2. **Ensure at least one engine is ready**:
   - **OpenCode** (free): `curl -fsSL https://opencode.ai/install | bash`
   - **Ollama** (100% offline): Install from [ollama.com](https://ollama.com) then `ollama pull qwen2.5-coder`
   - **GitHub Copilot CLI**: `copilot login`
   - **FreeLLMAPI / OpenRouter / Groq**: Run `hxg setup` and paste your URL and API key
3. **Ask anything**: Type in the Quick Ask box on the dashboard, or run `hxg ask "Explain recursion simply"` in your terminal.

---

## CLI Commands

| Command | Description |
|---------|-------------|
| `hxg` / `hxg ui` | Start live web dashboard at `http://127.0.0.1:7878` |
| `hxg ask "prompt"` | Run a prompt with automatic model & engine failover (`--task quick\|code\|deep\|review`) |
| `hxg health` | Show live status across all four engines |
| `hxg status` | Show active workers, engine counts, recent events |
| `hxg watch` | Live terminal monitor (auto-refresh) |
| `hxg setup` | 30-second guided setup for API URLs and keys |
| `hxg mcp` | Run stdio MCP server (`fleet_health`, `fleet_status`, `fleet_ask`, `fleet_sessions`) |
| `hxg sessions` | List recent OpenCode and Copilot CLI sessions |

---

## How Model Routing Works

The router resolves engines in this order when `--engine auto` (default):

1. **OpenCode** — native binary first, then WSL daemon on Windows
2. **GitHub Copilot CLI** — if installed and authenticated
3. **FreeLLMAPI / OpenAI-compatible** — if `FREELLMAPI_URL` and `FREELLMAPI_API_KEY` are configured
4. **Ollama** — if running locally with at least one model pulled

Each engine has a task-specific model ladder:

| Task | OpenCode Models (in order) | Copilot Fallbacks | FreeLLMAPI |
|------|----------------------------|-------------------|------------|
| `quick` | hy4-flash-free, nemotron-3.5-lightning-free, mimo-v2.6-flash-free, flint-40b-free, tidepool-alpha-free | auto, mai-code-2-flash, gpt-6-luna | auto:smartnfast |
| `code` | big-pickle, deepseek-v4.1-flash-free, hy4-flash-free, iceman-free, mimo-v2.6-flash-free, nemotron-3.5-super-vl-free | auto, mai-code-2-flash, gpt-6-luna | auto:best-free-pool |
| `deep` | deepseek-v4.1-flash-free, nemotron-3.5-super-vl-free, big-pickle, beam-free, longcat-2.5-free, iceman-free | auto, mai-code-2-flash, gpt-6-luna | auto:best-free-pool |
| `review` | deepseek-v4.1-flash-free, big-pickle, nemotron-3.5-super-vl-free, beam-free, flint-40b-free | auto, mai-code-2-flash, gpt-6-luna | auto:best-free-pool |

On failure (CLI not found, auth error, connection refused, empty response), the router tries the next model in the ladder, then the next engine. Failover history is recorded in the response under `failover_from`.

---

## Configuration

Settings are stored in `~/.harnessxgate/config.json`. You can also set via environment variables:

| Setting | Env Var | Default |
|---------|---------|---------|
| FreeLLMAPI base URL | `FREELLMAPI_URL` | `http://127.0.0.1:3001` |
| FreeLLMAPI API key | `FREELLMAPI_API_KEY` | — |
| Ollama host | `OLLAMA_HOST` | `http://127.0.0.1:11434` |
| OpenCode service URL | `OPENCODE_URL` | `http://127.0.0.1:49374` |
| WSL distro for OpenCode | `HARNESSXGATE_WSL_DISTRO` | `Debian` / `Ubuntu` |
| Custom home directory | `HARNESSXGATE_HOME` | `~/.harnessxgate` |

API keys are read from `config.json`, `~/.harnessxgate/.env`, or environment variables — **never logged or printed**.

---

## Connect to AI Coding Tools (MCP)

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

### MCP Tools Exposed
| Tool | Description |
|------|-------------|
| `fleet_health` | Live health, setup hints, model counts across all engines |
| `fleet_status` | Active workers, count per engine, elapsed time, recent events |
| `fleet_ask` | Run a prompt with automatic failover (params: prompt, engine, task, model, workdir, agentic, timeout) |
| `fleet_sessions` | List recent OpenCode and Copilot CLI sessions |

---

## Architecture

```mermaid
flowchart LR
    subgraph Client[Client Layer]
        CLI[hxg CLI]
        UI[Web Dashboard]
        MCP[MCP Client]
    end

    subgraph Core[HarnessXGate Core]
        Router[Router / Dispatcher]
        State[State Registry\n~/.harnessxgate/fleet_state.json]
        Events[Event Log\n~/.harnessxgate/fleet_events.log]
        Config[Config\n~/.harnessxgate/config.json]
    end

    subgraph Engines[AI Engines]
        OC[OpenCode CLI\nnative / WSL]
        CP[GitHub Copilot CLI]
        FL[FreeLLMAPI / OpenAI API]
        OL[Ollama Local]
    end

    CLI --> Router
    UI --> Router
    MCP --> Router
    Router --> State
    Router --> Events
    Router --> Config
    Router --> OC
    Router --> CP
    Router --> FL
    Router --> OL
```

See [docs/architecture.html](docs/architecture.html) for a detailed dark-themed architecture diagram.

---

## Run Tests

```bash
python -m pip install -e .
python tests/test_harnessxgate.py -v
```

All tests use stdlib only — no external test dependencies.

---

## Privacy & Safety

- Runs **100% locally on `127.0.0.1`** — zero cloud telemetry, zero tracking
- API keys read from environment or `~/.harnessxgate/.env` in memory only; never logged or serialized
- Event log and fleet state stored locally in `~/.harnessxgate/`

---

## License

MIT — built by **EliLain**.