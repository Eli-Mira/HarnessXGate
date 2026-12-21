# HarnessXGate

Multi-engine model router, local web dashboard, CLI (`hxg`), and stdio MCP server built on the Python standard library with zero external runtime dependencies.

Combine OpenCode, GitHub Copilot CLI, FreeLLMAPI / OpenAI-compatible endpoints, and Ollama behind one dashboard, one CLI, and one MCP server. When an engine hits a rate limit or goes offline, HarnessXGate tracks the cooldown and fails over automatically to the next healthy route.

> **Requirements:** Python 3.10+ (standard library only).

---

## One-Command Install (Opens the Web App Automatically)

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
| `hxg` (or `hxg ui`) | Starts the live web dashboard at `http://127.0.0.1:7878` |
| `hxg ask "your prompt"` | Runs a prompt with automatic model & engine failover (`--task quick\|code\|deep\|review`) |
| `hxg health` | Shows which AI engines are ready right now |
| `hxg status` | Shows active running workers, engine counts, and recent events |
| `hxg watch` | Opens a live auto-refreshing terminal monitor |
| `hxg setup` | 30-second guided setup wizard for API URLs & keys |
| `hxg mcp` | Runs the stdio MCP server (`fleet_health`, `fleet_status`, `fleet_ask`, `fleet_sessions`) |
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
