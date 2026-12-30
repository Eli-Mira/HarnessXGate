<!-- model: qwen3-coder-480b-a35b-instruct:turbo -->
**Plan A: HarnessXGate Hardening & CI Integration**

---

### ✅ Objective  
Tighten **failover logic**, audit **payload limit handling**, and add **GitHub Actions CI** for cross-platform `pytest` execution—**without adding dependencies**.

---

### 🧱 Core Architecture Enhancements  

#### 1. **Audit Failover Mechanism**  
- **File:** `harnessxgate/router.py`
- **Enhancement:**  
   - Add explicit error categorization (`RateLimitError`, `OfflineError`) via lightweight exception wrappers.
   - Update engine health status tracking per request (in-memory dict) with TTL eviction (no external cache).
   - Enforce retry logic fallback chain (OpenCode → GitHub Copilot → FreeLLMAPI → Ollama).

✅ **No new deps**: All logic uses standard lib + existing codebase.

#### 2. **Payload Limit Handling Audit**  
- **Files:** Each engine module under `harnessxgate/engines/*.py` or inline in `router.py`.
- **Action Items:**  
   - Define max token/input size constants for each engine.
   - Implement input truncation hooks before dispatching payloads.
   - Log oversized inputs as warnings (not errors), preserving zero-dependency logging.

🔧 Example:
```python
MAX_TOKENS = {"opencode": 4096, "copilot": 8192}
```

---

### 🔁 Continuous Integration (Zero Dependency)

#### 3. **Add GitHub Actions Workflow**

📁 `.github/workflows/ci.yml`

```yaml
name: CI

on: [push, pull_request]

jobs:
  test:
    strategy:
      matrix:
        os: [ubuntu-latest, windows-latest]
        python-version: ['3.10', '3.11', '3.12']

    runs-on: ${{ matrix.os }}

    steps:
      - uses: actions/checkout@v4
      - name: Set up Python
        uses: actions/setup-python@v4
        with:
          python-version: ${{ matrix.python-version }}
      - name: Install project
        run: pip install -e .
      - name: Run tests
        run: pytest
```

✅ Uses only built-in features from GitHub Actions and Pytest — no extra tools.

---

### ⚙️ File Changes Summary

| File | Change |
|------|--------|
| `.github/workflows/ci.yml` | New workflow for multi-platform testing |
| `harnessxgate/router.py` | Enhanced failover + health checks |
| `harnessxgate/engines/*` | Payload truncation logic per engine |
| `tests/test_harnessxgate.py` | Extend test cases for failover/payload edge conditions |
| `setup.py` | Ensure editable install works cleanly |

---

### 🧪 Verification Commands (Deterministic)

Run locally:

```bash
pip install -e .
pytest
```

Cross-platform check:

```bash
# Linux/macOS
python -m pytest -v

# Windows CMD
py -m pytest -v
```

Ensure no non-stdlib imports:

```bash
grep -r "import" harnessxgate --include="*.py" | grep -E "(requests|aiohttp|tqdm)" || echo "Clean"
```

Validate syntax compatibility:

```bash
python3.10 -m py_compile harnessxgate/*.py
```

---

### 📌 Constraints Respected

| Constraint | Status |
|-----------|--------|
| Zero Dependencies | ✅ No additions; all stdlib |
| Python 3.10+ | ✅ Verified by CI matrix |
| Free Engine Support | ✅ Maintained and audited |
| Automatic Failover | ✅ Strengthened with health tracking |

---

### 🛠 Scope Boundaries

- No async frameworks added.
- No third-party retry libraries used.
- No Docker/containerization introduced.
- No GUI/tooling changes beyond CLI/MCP.

---

### 🚀 Shippable Outcome

Deliverables after implementation:

- ✅ GitHub Actions CI pipeline live
- ✅ Failover logic hardened with clear state tracking
- ✅ Payload limits enforced consistently across engines
- ✅ Tests updated to cover edge cases
- ✅ Zero-dependency invariant preserved

Ready for merge within 1–2 focused PRs.
