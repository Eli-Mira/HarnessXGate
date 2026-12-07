# fleet-router

Standalone Vex fleet dispatcher (Python stdlib only, zero pip dependencies):
routes prompts across FreeLLMAPI, DeepAI Code (HTTP-SSE + `pi` CLI agentic),
OpenCode, and GitHub Copilot CLI with task ladders, auto failover, a live
dashboard, an MCP stdio server, and a terminal watch monitor.

This is the original single-machine dispatcher. Its generalised, packaged
descendant is **HarnessXGate** (`D:\Projects\HarnessXGate` — see
`docs/FLEET_ROUTER.md` there). Keep shared fixes in sync between the two;
do not run both dashboards at once (both default to port 7878 — fleet-router
accepts `--port`).

## Usage

```bash
python vex_fleet_dispatch.py health
python vex_fleet_dispatch.py status
python vex_fleet_dispatch.py ask --engine auto --prompt "Reply with exactly: FLEET_OK"
python fleet_dashboard.py            # --host/--port supported; --help exits
python fleet_watch.py --once
python vex_fleet_mcp.py              # MCP stdio server
python -m unittest discover -s tests -v
```

## Configuration (env overrides, no hardcoded users)

| Var | Purpose |
|---|---|
| `FREELLMAPI_URL` | FreeLLMAPI base URL (default `http://127.0.0.1:31415`) |
| `OPENCODE_URL` / `OPENCODE_BIN` / `OPENCODE_BIN_WSL` | OpenCode daemon URL / native binary / WSL binary |
| `FLEET_WSL_DISTRO` / `FLEET_WSL_HOME` | WSL distro + home for WSL-side paths (default distro `Debian`) |
| `FLEET_HERMES_ENV` / `DEEPAI_MODELS_JSON` / `OPENCODE_SERVICE_JSON` | Auth-file locations |
| `FLEET_STALE_TTL_S` | Seconds before a dead `active` run is reaped (default 900) |
| `FLEET_ASK_BUDGET_S` | Overall deadline for one `ask` ladder walk |
| `FLEET_PERSIST_PREVIEW=1` | Keep readable prompt previews in state/log (default: hashed) |

Runtime state (`fleet_state.json`, `fleet_events.log`) is local-only and
gitignored — it contains prompt previews and workdir paths; treat it as
sensitive local data. API keys are read in-memory only and never logged.

Operator notes: `FLEET_ACCESS_BRIDGE.md`. Integrity sidecars (`*.sha256`)
use relative paths; verify with `sha256sum -c *.sha256`.
