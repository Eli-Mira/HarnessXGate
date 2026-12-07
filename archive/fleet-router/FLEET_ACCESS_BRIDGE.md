# Vex Unified Fleet Access Bridge — OpenCode, DeepAI Code, Copilot CLI & FreeLLMAPI

**Date:** 2026-11-21  
**Location:** `C:/Projects/ERP-Orchestration/swarm-20261118/vex/harness_staging/`  
**Script:** [`vex_fleet_dispatch.py`](vex_fleet_dispatch.py) (pure Python stdlib `urllib.request` + `subprocess` + `sqlite3`, zero extra pip dependencies)  
**Security Rule:** API keys, service passwords, and local auth metadata are read strictly in memory from local files (`<user-home>/AppData/Local/hermes/.env`, `<user-home>/.deepai-code/userdata/deepai/pi/deepai/models.json`, `<wsl-home>/.config/deepai-pi/models.json`, `<wsl-home>/.config/opencode/service.json`, `<user-home>/.copilot/config.json`) and are **never** printed, logged, or hardcoded.

---

## 1. Architecture & Live Engine Findings

| Engine | Transport / Endpoint | Auth Source (Read In-Memory Only) | Live Verified Status | Key Technical Findings |
|---|---|---|---|---|
| **FreeLLMAPI** | `http://127.0.0.1:31415` (default; `FREELLMAPI_URL` overrides) (`/livez`, `/v1/models`, `/v1/chat/completions`) | `FREELLMAPI_API_KEY` (or `HERMES_CUSTOM_1_API_KEY`) in `<user-home>/AppData/Local/hermes/.env` | **HEALTHY (`340` models)** | Reads `hermes/.env` first (avoiding stale `<user-home>/freellmapi-docker/.env` shell overrides). Serves smart profiles (`auto`, `auto:smartnfast`, `auto:best-free-pool`, `fusion`) + 340 free models. |
| **DeepAI Code** | Dynamic desktop proxy `http://127.0.0.1:<port>/chat/completions` + WSL `pi` CLI | `providers.deepai.apiKey` in `<user-home>/.deepai-code/userdata/deepai/pi/deepai/models.json` (fallback: WSL `<wsl-home>/.config/deepai-pi/models.json`) | **DYNAMIC** (`healthy` when desktop app running; `down` when closed) | 1. DeepAI Code Desktop binds a fresh ephemeral localhost port per launch in Windows `models.json` (`62887`; older WSL `64442` was stale).<br>2. Direct HTTP `POST /chat/completions` requires **`stream: true`** (SSE) and session affinity headers (`session_id`, `x-client-request-id`, `x-session-affinity`, `User-Agent: pi (...)`).<br>3. Agentic CLI mode (`--agentic`) invokes WSL `pi --provider deepai --no-session --print` with `stdin=DEVNULL` and `PI_CODING_AGENT_DIR` pointed at the live config dir. |
| **OpenCode v2.3.0** | Persistent daemon `http://127.0.0.1:49374` (`/api/info`, `/api/provider`, `/api/session`) + WSL `<wsl-home>/.opencode/bin/opencode` | Basic Auth `opencode:<password>` from `<wsl-home>/.config/opencode/service.json` | **HEALTHY (`v2.3.0`, pid `459`)** | **Why `opencode run --standalone` hung:** `--standalone` spawns `opencode serve --stdio --port 0` and starts Node filesystem watchers up the tree (`/`, `/etc`, `/mnt`, `/mnt/c`) while waiting on stdio. **Fix:** omit `--standalone` so `opencode run` attaches directly to the warm `127.0.0.1:49374` background service, and always pass `stdin=subprocess.DEVNULL` + `--auto --format json`. |
| **GitHub Copilot CLI** | Windows binary `copilot.EXE` (`1.0.114`) via VS Code `copilot-shim` (`copilot -p ... --output-format json --no-auto-update --no-color --no-ask-user -C <workdir>`) | Local Copilot session/user state in `<user-home>/.copilot/config.json` (JSONC; checks auth boolean/count only) | **HEALTHY (`1.0.114`, `3` logged-in profiles)** | 1. Non-interactive runs pass `stdin=DEVNULL`, `--output-format json` (JSONL events), `--no-auto-update`, `--no-color`, `--no-ask-user`, plus `--disable-builtin-mcps --no-custom-instructions` (or `--allow-all` when `--agentic`).<br>2. Omit `--stream off` so `session.usage_record` & `session.shutdown` emit cleanly (with `session-store.db` / `session-state/<id>/events.jsonl` fallback).<br>3. Auto model routing resolved to `mai-code-2-flash` (`gpt-6-luna` also observed in local `session-store.db`). |

---

## 2. CLI Reference (`vex_fleet_dispatch.py`)

### 2.1 Check Live Health & Models Across All 4 Engines
```powershell
python C:/Projects/ERP-Orchestration/swarm-20261118/vex/harness_staging/vex_fleet_dispatch.py health
```
Returns JSON reporting:
- `freellmapi`: `/livez` status, `key_configured`, `model_count` (`340`), and `sample_models`.
- `deepai`: discovered `models.json` endpoints, `model_count` (`27` when desktop app active), and discovered model IDs (`glm-5.3-flash`, `deepseek-v4.1-flash`, `mimo-2.6-flash`, `qwen-3.8-flash`, `minimax-m3.1-flash`, `claude-sonnet-5-5`, `claude-opus-5-5`, `gemini-4-argon`, `gemini-4-hydrogen`, `gemini-4-carbon`, `gpt-6-luna`, etc.).
- `opencode`: daemon `version` (`2.3.0`), `pid`, registered providers (`opencode`, `mistral`, `openrouter`, `freemodel`, `nvidia`, `freellmapi`), and `--standalone` root-cause note.
- `copilot`: resolved binary path, CLI version (`GitHub Copilot CLI 1.0.114.`), `auth_configured` (`true`, `logged_in_users_count: 3`), `configured_model` (`auto`), and `session-store.db` stats (`session_count`, `observed_models`).

### 2.2 Run Completions or Agentic Tasks (`ask`) with Automatic Failover
```powershell
# 1. Auto routing (DeepAI Code -> OpenCode -> Copilot CLI -> FreeLLMAPI auto:smartnfast)
python C:/Projects/ERP-Orchestration/swarm-20261118/vex/harness_staging/vex_fleet_dispatch.py ask `
  --engine auto --prompt "Summarize this diff in 3 bullets"

# 2. Direct FreeLLMAPI smart router
python C:/Projects/ERP-Orchestration/swarm-20261118/vex/harness_staging/vex_fleet_dispatch.py ask `
  --engine freellmapi --model auto:smartnfast --prompt "Reply with exactly: FLEET_OK"

# 3. Direct DeepAI Code HTTP SSE (fast, zero WSL startup; auto-discovers live port)
python C:/Projects/ERP-Orchestration/swarm-20261118/vex/harness_staging/vex_fleet_dispatch.py ask `
  --engine deepai --model glm-5.3-flash --prompt "Reply with exactly: DEEPAI_OK"

# 4. DeepAI Code agentic tool-loop via WSL Pi CLI
python C:/Projects/ERP-Orchestration/swarm-20261118/vex/harness_staging/vex_fleet_dispatch.py ask `
  --engine deepai --agentic --workdir "C:/Projects/ERPWorktrees/ERP-PROD" `
  --model deepseek-v4.1-flash --prompt "Inspect app/config.py and report defaults"

# 5. OpenCode v2.3.0 via warm daemon (127.0.0.1:49374) with FreeLLMAPI failover
python C:/Projects/ERP-Orchestration/swarm-20261118/vex/harness_staging/vex_fleet_dispatch.py ask `
  --engine opencode --model opencode/hy4-flash-free `
  --workdir "C:/Projects/ERPWorktrees/ERP-PROD" `
  --prompt "Reply with exactly: OPENCODE_OK"

# 6. GitHub Copilot CLI non-interactive (or add --agentic for --allow-all)
python C:/Projects/ERP-Orchestration/swarm-20261118/vex/harness_staging/vex_fleet_dispatch.py ask `
  --engine copilot --prompt "Reply with exactly: COPILOT_OK"
```

Flags:
- `--engine {auto,deepai,opencode,copilot,freellmapi}` (default: `auto`)
- `--model <id>` (optional; defaults to `glm-5.3-flash` for `deepai`, `opencode/hy4-flash-free` for `opencode`, `auto` for `copilot`, `auto:smartnfast` for `freellmapi`)
- `--workdir <path>` (default: `.`, passed to `-C` for `copilot` and converted to `/mnt/<drive>/...` for WSL commands)
- `--agentic` (runs WSL `pi` tool loop for DeepAI, or adds `--allow-all` instead of `--disable-builtin-mcps --no-custom-instructions` for Copilot CLI)
- `--no-failover` (disables automatic fallback to FreeLLMAPI `auto:smartnfast`)
- `--timeout <seconds>` (default: `90.0`)
- `--raw-text` (prints only response text instead of structured JSON)

### 2.3 Inspect Recent Sessions & Reports (`sessions`)
```powershell
# List recent OpenCode + DeepAI Code + Copilot CLI sessions
python C:/Projects/ERP-Orchestration/swarm-20261118/vex/harness_staging/vex_fleet_dispatch.py sessions --limit 10

# Inspect recent GitHub Copilot CLI sessions (read-only SQLite ~/.copilot/session-store.db)
python C:/Projects/ERP-Orchestration/swarm-20261118/vex/harness_staging/vex_fleet_dispatch.py sessions `
  --engine copilot --limit 5

# Inspect messages/turns of a specific Copilot or OpenCode session
python C:/Projects/ERP-Orchestration/swarm-20261118/vex/harness_staging/vex_fleet_dispatch.py sessions `
  --engine copilot --session-id 836c7d9f-4683-4641-9de9-d6f251671fb8 --limit 20
```

---

## 3. Live Verification Summary (2026-11-20 / 2026-11-21)

| Check | Command | Observed Result |
|---|---|---|
| Syntax / Bytecode | `python -m py_compile vex_fleet_dispatch.py` | Exit `0` |
| Fleet Health | `vex_fleet_dispatch.py health` | `freellmapi`: `healthy` (`340` models, `v0.4.1`); `opencode`: `healthy` (`v2.3.0`, `pid 459`); `copilot`: `healthy` (`1.0.114`, `3` logged-in profiles, `session-store.db` live); `deepai`: `healthy` when desktop proxy open (`down` when desktop app closed) |
| Sessions Inspect | `vex_fleet_dispatch.py sessions --engine copilot --limit 2` | Exit `0`, returned Copilot SQLite sessions with `turn_count` and `models` (`mai-code-2-flash`, `gpt-6-luna`) |
| FreeLLMAPI Ask | `ask --engine freellmapi --model auto:smartnfast` | `{"ok": true, "engine": "freellmapi", "text": "FLEET_OK"}` |
| DeepAI Ask (HTTP SSE) | `ask --engine deepai --model glm-5.3-flash` | `{"ok": true, "engine": "deepai", "mode": "http-sse", "text": "DEEPAI_OK"}` |
| OpenCode Ask (Daemon) | `ask --engine opencode --model opencode/hy4-flash-free` | `{"ok": true, "engine": "opencode", "text": "OPENCODE_OK"}` |
| Copilot CLI Ask | `ask --engine copilot --prompt "Reply with exactly: COPILOT_OK" --no-failover` | `{"ok": true, "engine": "copilot", "mode": "non-interactive", "model": "mai-code-2-flash", "cost": 1.0, "duration_ms": 2223, "text": "COPILOT_OK"}` |
