<!-- model: zai-glm-4-7:fp4 -->
**Plan B: HarnessXGate Hardening & Integrity Layer**

This plan fortifies the operational integrity of HarnessXGate by establishing a rigorous CI pipeline, auditing failover logic, and hardening security inputs—strictly adhering to the zero-dependency invariant.

### 1. Hardened CI/CD Pipeline (The Reliability Gate)
We will implement a matrix-based GitHub Actions workflow to guarantee stability across Windows and Linux environments without external runner deps.

*   **Workflow Structure (`.github/workflows/ci.yml`):**
    *   **Matrix Strategy:** Test against `python: ['3.10', '3.11', '3.12']` and `os: [ubuntu-latest, windows-latest]`.
    *   **Zero-Dependency Enforcement:** The pipeline will run `pip check` (or standard `pip list`) to ensure no external dependencies like `requests` or `flask` have been introduced by mistake.
    *   **Pytest Configuration:** Use `pytest.ini` to define strict markers. We will add markers for `@pytest.mark.posix` and `@pytest.mark.windows` to skip platform-specific tests gracefully on incompatible OSs.
    *   **Shippable Artifacts:** If tests pass, the workflow logs the core module signatures to verify build consistency.

### 2. Audit: Failover Engine & Payload Sanity
We will audit `harnessxgate/router.py` and `harnessxgate/sandbox.py` to ensure the "next best free model" logic is bulletproof.

*   **Failover Logic Audit (`router.py`):**
    *   **Exception Handling Refactor:** Wrap all engine calls in a standardized `try-catch` block that explicitly catches HTTP errors and Timeouts.
    *   **Circuit Breaker:** Implement a basic in-memory "health score" for each engine. If an engine fails twice, temporarily deprioritize it in the routing list before attempting a third retry.
    *   **Retries:** Ensure that failover occurs *immediately* on the first hard error (rate limit/offline), resuming only if the subsequent engine also fails.

*   **Payload Limit Guardrails (`sandbox.py`):**
    *   **Pre-emptive Truncation:** Implement a context-aware truncator for outbound prompts. Before sending to a free engine, calculate token count (approximated via `len(text) // 4` to keep zero deps) against the engine's known context window.
    *   **Response Handling:** Ensure the parser safely handles incomplete JSON or truncated Markdown responses without crashing the CLI or Dashboard.

### 3. Security & Accessibility (UI/UX Hardening)
Focus on input sanitization and clean output without external security libraries.

*   **Input Sanitization (`command_center.py`):**
    *   Strip ANSI codes and escape sequences from user inputs to prevent log injection or terminal formatting bugs.
    *   Validate file paths to prevent directory traversal attacks in local context operations.
*   **Accessibility (`dashboard.py`):**
    *   Ensure HTML output in the dashboard is semantic (using standard tags) and outputs plain text versions of data tables for screen readers.
    *   Enhance error contrast ratios in the web UI (CSS) for readability.

### 4. Clean Code & Structure
*   **Consolidated Error Reporting:** Create a single `H HarnessError` class hierarchy to normalize error messaging across the CLI, Dashboard, and MCP server.
*   **Type Hinting:** Ensure strict `typing` usage (e.g., `List[str]`, `Optional[Dict]`) across all modules to aid static analysis and catch bugs at runtime on older Python versions.

**Outcome:** A production-grade, dependency-free router that self-heals on failure and passes rigorous automated tests on both Windows and Linux.
