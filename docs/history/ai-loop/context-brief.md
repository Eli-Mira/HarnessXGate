<!-- model: meta-llama-3-3-70b-instruct:turbo -->
# HarnessXGate Context Brief
## Overview

HarnessXGate is a free AI multi-engine router, live web dashboard, and MCP server with zero dependencies, allowing users to combine free AI engines behind one simple web page, one CLI (`hxg`), and one MCP tool. The system automatically switches to the next best free model when one engine hits a rate limit or goes offline.

## Current Architecture

* **Engine Components:**
	+ OpenCode
	+ GitHub Copilot CLI
	+ FreeLLMAPI / OpenAI-compatible APIs
	+ Ollama
* **Key Modules:**
	+ `harnessxgate/cli.py`: Defines the CLI commands and interface
	+ `harnessxgate/command_center.py`: Serves as the command center for the application
	+ `harnessxgate/context_seeder.py`: Initializes the application context
	+ `harnessxgate/dashboard.py`: Handles the live web dashboard
	+ `harnessxgate/desktop_app.py`: Represents the desktop application
	+ `harnessxgate/mcp_server.py`: Implements the MCP server functionality
	+ `harnessxgate/router.py`: Routes requests to the available engines
	+ `harnessxgate/sandbox.py`: Provides a sandbox environment for testing
	+ `harnessxgate/skills.py`: Defines the skills and capabilities of the application
	+ `harnessxgate/store.py`: Manages data storage
	+ `harnessxgate/team.py`: Handles team-related functionality
	+ `harnessxgate/watch.py`: Implements watch functionality
* **Testing:**
	+ Existing tests are located in `tests/test_harnessxgate.py` and `tests/test_v2_unification.py`

## Exact Bottlenecks/Gaps

* **CI/CD Pipeline:** Currently lacks a GitHub Actions CI pipeline for automated testing on Windows and Linux platforms
* **Failover Handling:** Needs auditing to ensure robust failover mechanisms across all free engines
* **Payload Limit Handling:** Requires review to guarantee proper handling of payload limits for each engine
* **Dependencies:** Although the project aims for zero dependencies, it's crucial to verify this constraint and ensure no hidden dependencies exist

## Existing Tests/Gates

* **Test Coverage:** The current test suite covers essential components, but its comprehensiveness and effectiveness should be assessed
* **Test Framework:** Pytest is the chosen testing framework, and its configuration should be reviewed for optimal usage

## Non-Negotiable Invariants

* **Zero Dependencies:** The project must maintain its zero-dependency constraint to ensure simplicity and ease of use
* **Python 3.10+ Compatibility:** The application should remain compatible with Python 3.10 and later versions
* **Free Engine Support:** HarnessXGate must continue to support the listed free AI engines, including OpenCode, GitHub Copilot CLI, FreeLLMAPI / OpenAI-compatible APIs, and Ollama
* **Automatic Failover:** The system should always automatically switch to the next best free model when an engine encounters a rate limit or goes offline

By addressing the identified gaps and bottlenecks, HarnessXGate can enhance its reliability, performance, and user experience while upholding its core invariants.
