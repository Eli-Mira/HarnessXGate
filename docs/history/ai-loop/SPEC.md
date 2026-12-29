# Grounded Ponytail SPEC — HarnessXGate CI & Reliability Hardening
Scope grounded in real zero-dependency `harnessxgate/` modules:
1. Preserve stdlib-only runtime invariant (zero third-party runtime dependencies).
2. Harden `harnessxgate/mcp_server.py` JSON serialization with `default=str` so non-primitive values never crash stdio MCP responses.
3. Make `tests/test_v2_unification.py` deterministic by isolating `/api/center` route verification from live external WSL/network probes.
4. Add `pytest.ini` and cross-platform `.github/workflows/ci.yml` (Ubuntu + Windows, Python 3.10 + 3.12).
5. Humanize `README.md` (concise, accurate, no hype).
