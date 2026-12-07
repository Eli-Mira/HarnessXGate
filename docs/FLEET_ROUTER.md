# fleet-router (standalone sibling repo)

`fleet-router` (at `D:\Projects\fleet-router`, its own git repo since 2026-12-07)
is the original single-machine Vex fleet dispatcher: DeepAI Code (HTTP-SSE +
WSL `pi` agentic), OpenCode daemon, Copilot CLI, FreeLLMAPI — with task
ladders/classifier and detailed session inspection.

HarnessXGate is its generalised, packaged descendant (portable paths, Ollama,
pip install, tests). fleet-router is **kept standalone** (not vendored here)
because it is Windows/DeepAI-specific and reads local engine auth files;
its unique features to port into `harnessxgate/router.py` over time:

- DeepAI engine (dynamic port discovery, SSE ask, agentic `pi`)
- `classify_task` auto-routing and per-task FreeLLMAPI ladders
- Copilot `npm-loader.js` bypass + usage/session-state fallbacks
- Detailed session/turn inspection
- `--no-freellmapi` hard-block

Do not run both dashboards at once — both default to port 7878.
Shared fixes (stale-run reaper, cross-process state lock, overall ask
deadline, redacted prompt previews, dashboard POST guards) were applied
to both codebases in the 2026-12-07 dev loop; keep them in sync or port
fleet features here and retire the duplicate.
