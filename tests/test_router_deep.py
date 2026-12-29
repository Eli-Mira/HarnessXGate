"""Deep unit tests for classifier, catalog, drivers, and router (zero real network/CLI calls)."""

from __future__ import annotations

import io
import json
import os
import pathlib
import sqlite3
import subprocess
import time
import urllib.error
from typing import Any
from unittest import mock

import pytest

from harnessxgate import catalog, classifier, drivers, router
from harnessxgate.store import FleetStore


@pytest.fixture(autouse=True)
def isolated_router_home(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    """Isolate router paths, SQLite store cache, and env vars per test."""
    home = tmp_path / "hxg_home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(router, "HOME_DIR", home)
    monkeypatch.setattr(router, "STATE_PATH", home / "fleet_state.json")
    monkeypatch.setattr(router, "EVENTS_LOG_PATH", home / "fleet_events.log")
    monkeypatch.setattr(router, "CONFIG_PATH", home / "config.json")
    router._STORES.clear()

    for var in (
        "HARNESSXGATE_BRAIN_PRIMARY",
        "HARNESSXGATE_BRAIN_ADVISOR",
        "HARNESSXGATE_ADAPTIVE_ROUTING",
        "HARNESSXGATE_PERSIST_PREVIEW",
        "FLEET_PERSIST_PREVIEW",
        "HARNESSXGATE_ASK_BUDGET_S",
        "FLEET_ASK_BUDGET_S",
        "HARNESSXGATE_STALE_TTL_S",
        "FLEET_STALE_TTL_S",
        "FREELLMAPI_URL",
        "FREELLMAPI_API_KEY",
        "HARNESSXGATE_API_KEY",
        "HERMES_CUSTOM_1_API_KEY",
        "OLLAMA_HOST",
        "OPENCODE_URL",
        "OPENCODE_BIN",
        "OPENCODE_SERVICE_JSON",
        "DEEPAI_MODELS_JSON",
        "DEEPAI_BEARER_TOKEN",
        "T3CODE_PORT",
        "FLEET_HERMES_ENV",
        "HARNESSXGATE_WSL_DISTRO",
        "FLEET_WSL_DISTRO",
        "HARNESSXGATE_WSL_HOME",
        "FLEET_WSL_HOME",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("FLEET_HERMES_ENV", str(tmp_path / "nonexistent_hermes.env"))
    return home


class _FakeHTTPResponse:
    """Minimal file-like HTTP response supporting read(), iteration, status, and close()."""

    def __init__(self, body: bytes | list[bytes], status: int = 200) -> None:
        self.status = status
        if isinstance(body, bytes):
            self._lines = body.splitlines(keepends=True)
            self._raw = body
        else:
            self._lines = list(body)
            self._raw = b"".join(body)
        self.closed = False

    def read(self, _n: int = -1) -> bytes:
        return self._raw

    def __iter__(self):
        return iter(self._lines)

    def close(self) -> None:
        self.closed = True


class _FakeOpener:
    def __init__(self, responder: Any) -> None:
        self._responder = responder
        self.requests: list[Any] = []

    def open(self, req: Any, timeout: float = 10.0) -> Any:
        self.requests.append((req, timeout))
        if callable(self._responder):
            return self._responder(req, timeout)
        return self._responder


def _http_error(url: str, code: int, body: str = "") -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, code, f"HTTP {code}", hdrs={}, fp=io.BytesIO(body.encode("utf-8")))  # type: ignore[arg-type]


# ===========================================================================
# 1. classifier.py
# ===========================================================================


class TestClassifier:
    @pytest.mark.parametrize(
        ("prompt", "agentic", "expected"),
        [
            ("Please perform a security audit on this PR", False, "review"),
            ("Can you do a diff review and find bugs?", False, "review"),
            ("Design the system architecture and trade-offs for billing", False, "deep"),
            ("Write a migration plan with invariants", False, "deep"),
            ("x" * 1450, False, "deep"),
            ("Fix the exception in worker.py", False, "code"),
            ("Refactor this function\n```python\npass\n```", False, "code"),
            ("Hello there", True, "code"),
            ("Reply with only pong", False, "quick"),
            ("What is DNS?", False, "quick"),
            ("tl;dr " + ("word " * 80), False, "quick"),
            ("This is a medium prose paragraph without technical keywords. " * 6, False, "code"),
        ],
    )
    def test_classify_task_all_classes(self, prompt: str, agentic: bool, expected: str) -> None:
        assert classifier.classify_task(prompt, agentic=agentic) == expected

    def test_build_opencode_ladder_known_and_unknown_task(self) -> None:
        quick = classifier.build_opencode_ladder("quick")
        assert quick[: len(classifier.OPENCODE_TASK_CURATED_LADDERS["quick"])] == (
            classifier.OPENCODE_TASK_CURATED_LADDERS["quick"]
        )
        assert len(quick) == len(set(quick))
        for model in classifier.OPENCODE_STRONG_MODELS + classifier.OPENCODE_FREE_MODELS:
            assert model in quick

        unknown = classifier.build_opencode_ladder("nonexistent-task")
        assert unknown == classifier.build_opencode_ladder("code")

    @pytest.mark.parametrize(
        ("msg", "expected"),
        [
            ("HTTP 429 Too Many Requests", True),
            ("Provider RATE LIMIT exceeded", True),
            ("Quota exhausted for account", True),
            ("Model at capacity right now", True),
            ("too many requests from IP", True),
            ("Connection refused on port 8080", False),
            ("SyntaxError in payload", False),
        ],
    )
    def test_is_rate_limit_error(self, msg: str, expected: bool) -> None:
        assert classifier.is_rate_limit_error(msg) is expected

    def test_env_number_valid_invalid_missing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        assert classifier.env_number("TEST_HXG_NUM", 12.5) == 12.5
        monkeypatch.setenv("TEST_HXG_NUM", "  42.25 ")
        assert classifier.env_number("TEST_HXG_NUM", 12.5) == 42.25
        monkeypatch.setenv("TEST_HXG_NUM", "not-a-number")
        assert classifier.env_number("TEST_HXG_NUM", 12.5) == 12.5
        monkeypatch.setenv("TEST_HXG_NUM", "   ")
        assert classifier.env_number("TEST_HXG_NUM", 12.5) == 12.5

    def test_get_task_routing_profiles(self) -> None:
        profiles = classifier.get_task_routing_profiles()
        assert isinstance(profiles, dict)
        assert profiles["strategy"] == "best_of_the_best_free_only"
        assert set(profiles.keys()) >= {"strategy", "default_task", "aliases", "preferred_profiles", "builtin_free_profiles"}
        assert {"quick", "coding", "code-review"} <= set(profiles["preferred_profiles"].keys())


# ===========================================================================
# 2. catalog.py
# ===========================================================================


class TestCatalog:
    def test_models_for_engine_failover_false_and_unknown_engine(self) -> None:
        store = router.get_store()
        assert catalog.models_for_engine("opencode", "my-model", False, store=store) == ["my-model"]
        assert catalog.models_for_engine("ollama", "qwen2.5", True, store=store) == ["qwen2.5"]
        assert catalog.models_for_engine("ollama", None, True, store=store) == [None]

    def test_models_for_engine_merges_live_catalog_and_filters_cooldowns(self) -> None:
        store = router.get_store()
        store.upsert_catalog_models(
            "opencode",
            [
                {"model_id": "opencode/new-live-free", "live": True},
                {"model_id": "freellmapi/should-ignore", "live": True},
                {"model_id": "freemodel/should-ignore", "live": True},
                {"model_id": "opencode/offline-model", "live": False},
            ],
        )
        models = catalog.models_for_engine("opencode", "opencode/custom-first", True, task="code", store=store)
        assert models[0] == "opencode/custom-first"
        assert "opencode/new-live-free" in models
        assert "freellmapi/should-ignore" not in models
        assert "freemodel/should-ignore" not in models
        assert "opencode/offline-model" not in models

        # Cooldown filtering skips cooled models
        cooled = models[1]
        assert cooled is not None
        store.set_model_cooldown("opencode", cooled, 120.0, "HTTP 429")
        filtered = catalog.models_for_engine("opencode", "opencode/custom-first", True, task="code", store=store)
        assert cooled not in filtered

        # respect_cooldowns=False keeps cooled models
        unfiltered = catalog.models_for_engine(
            "opencode", "opencode/custom-first", True, task="code", store=store, respect_cooldowns=False
        )
        assert cooled in unfiltered

    def test_models_for_engine_all_on_cooldown_falls_back_and_db_error_safe(self) -> None:
        store = router.get_store()
        # Copilot includes None in its fallback ladder so test deepai where all are strings
        deepai_models = catalog.models_for_engine("deepai", None, True, task="quick", store=store)
        for m in deepai_models:
            assert m is not None
            store.set_model_cooldown("deepai", m, 120.0, "429")
        # When every candidate is on cooldown, returns full list instead of empty
        fallback = catalog.models_for_engine("deepai", None, True, task="quick", store=store)
        assert fallback == deepai_models

        # Copilot branch + SQLite read error handled gracefully
        with mock.patch.object(store, "list_catalog", side_effect=sqlite3.OperationalError("locked")):
            cp = catalog.models_for_engine("copilot", None, True, task="code", store=store)
        assert None in cp

    def test_compute_engine_telemetry_and_error_fallback(self) -> None:
        store = router.get_store()
        for idx, elapsed in enumerate((1.0, 2.0, 3.0)):
            store.finish_run(f"r-ok-{idx}", {"ok": True, "engine": "opencode", "model": "m", "elapsed_s": elapsed})
        store.finish_run("r-fail", {"ok": False, "engine": "opencode", "model": "m", "elapsed_s": 5.0})

        tel = catalog.compute_engine_telemetry(store)
        assert tel["opencode"]["total"] == 4
        assert tel["opencode"]["ok"] == 3
        assert tel["opencode"]["success_rate"] == 0.75
        assert tel["opencode"]["p50_elapsed_s"] == 2.0

        with mock.patch.object(store, "get_engine_telemetry", side_effect=sqlite3.OperationalError("io")):
            assert catalog.compute_engine_telemetry(store) == {}

    def test_rank_engines_adaptive_behaviors(self, monkeypatch: pytest.MonkeyPatch) -> None:
        store = router.get_store()
        base = ["opencode", "copilot", "freellmapi", "deepai", "ollama"]

        # Below min_samples -> exact base order preserved
        store.finish_run("low-1", {"ok": False, "engine": "opencode", "model": "m", "elapsed_s": 20.0})
        store.finish_run("low-2", {"ok": False, "engine": "opencode", "model": "m", "elapsed_s": 20.0})
        assert catalog.rank_engines_adaptive(base, store, min_samples=3) == base

        # Failing engine (<50% success) drops behind untested and healthy engines
        store.finish_run("low-3", {"ok": False, "engine": "opencode", "model": "m", "elapsed_s": 20.0})
        store.finish_run("low-4", {"ok": True, "engine": "opencode", "model": "m", "elapsed_s": 10.0})
        # Fast healthy engine vs slower healthy engine
        for i in range(3):
            store.finish_run(f"fl-{i}", {"ok": True, "engine": "freellmapi", "model": "m", "elapsed_s": 1.0})
            store.finish_run(f"cp-{i}", {"ok": True, "engine": "copilot", "model": "m", "elapsed_s": 25.0})

        ranked = catalog.rank_engines_adaptive(base, store, min_samples=3)
        assert ranked[0] == "freellmapi"
        assert ranked.index("freellmapi") < ranked.index("copilot")
        assert ranked.index("copilot") < ranked.index("deepai")  # healthy > untested neutral
        assert ranked.index("deepai") < ranked.index("opencode")  # untested neutral > failing (<50%)
        assert ranked[-1] == "opencode"

        # Disabled via env var preserves base order
        monkeypatch.setenv("HARNESSXGATE_ADAPTIVE_ROUTING", "0")
        assert catalog.rank_engines_adaptive(base, store, min_samples=3) == base

    def test_refresh_model_catalog_all_engines_and_error_paths(self) -> None:
        store = router.get_store()
        health = {
            "freellmapi": {"status": "healthy", "models": ["auto:smartnfast", "deepseek-v4-flash"]},
            "ollama": {"status": "healthy", "models": ["qwen2.5-coder:7b"]},
            "deepai": {
                "status": "healthy",
                "models": ["glm-5.3-flash", "paid-model"],
                "paid_theos_models": {"paid-model": 5},
            },
            "copilot": {"status": "healthy", "observed_models": ["gpt-5", "claude-sonnet-4.5"]},
            "opencode": {"status": "healthy"},
        }
        proc_ok = subprocess.CompletedProcess(
            args=["opencode", "models"],
            returncode=0,
            stdout="opencode/big-pickle free\nignore-line\nopencode/hy4-flash-free free\n",
            stderr="",
        )
        with mock.patch("harnessxgate.catalog.subprocess.run", return_value=proc_ok) as run_mock:
            res = catalog.refresh_model_catalog(
                store=store,
                health=health,
                check_all_health_fn=lambda: health,
                resolve_opencode_runtime_fn=lambda: {"mode": "native", "bin": "/usr/bin/opencode"},
                brain_profiles_fn=router.get_brain_profiles,
            )

        assert res["ok"] is True
        assert res["discovered_counts"] == {
            "freellmapi": 2,
            "ollama": 1,
            "deepai": 2,
            "copilot": 2,
            "opencode": 2,
        }
        run_mock.assert_called_once()
        deepai_rows = {r["model_id"]: r for r in store.list_catalog(engine="deepai")}
        assert deepai_rows["paid-model"]["meta"]["theos"] == 5
        assert deepai_rows["glm-5.3-flash"]["meta"]["theos"] == 0

        # WSL mode + subprocess error path + health=None calls check_all_health_fn
        called_health = {"n": 0}

        def _fake_health() -> dict[str, Any]:
            called_health["n"] += 1
            return {
                "freellmapi": {"status": "down", "models": []},
                "ollama": {"status": "down", "models": []},
                "deepai": {"status": "down", "models": ["glm-5.3-flash"]},
                "copilot": {"status": "not_installed"},
                "opencode": {"status": "healthy"},
            }

        with mock.patch("harnessxgate.catalog.subprocess.run", side_effect=OSError("wsl missing")) as wsl_mock:
            res2 = catalog.refresh_model_catalog(
                store=store,
                health=None,
                check_all_health_fn=_fake_health,
                resolve_opencode_runtime_fn=lambda: {"mode": "wsl", "distro": "Debian", "bin": "/usr/bin/opencode"},
                brain_profiles_fn=router.get_brain_profiles,
            )
        assert called_health["n"] == 1
        assert wsl_mock.call_args[0][0][:4] == ["wsl", "-d", "Debian", "--"]
        assert "opencode" not in res2["discovered_counts"]
        assert res2["discovered_counts"] == {"deepai": 1}


# ===========================================================================
# 3. router.py
# ===========================================================================


class TestRouter:
    def test_config_persistence_and_error_recovery(self) -> None:
        assert router.load_user_config() == {}
        path = router.save_user_config({"freellmapi_url": "http://127.0.0.1:9999"})
        assert path == router.CONFIG_PATH
        assert router.load_user_config() == {"freellmapi_url": "http://127.0.0.1:9999"}

        router.CONFIG_PATH.write_text('["not", "a", "dict"]', encoding="utf-8")
        assert router.load_user_config() == {}

        router.CONFIG_PATH.write_text("{corrupt json", encoding="utf-8")
        assert router.load_user_config() == {}

    def test_get_brain_profiles_defaults_config_and_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        defaults = router.get_brain_profiles()
        assert defaults["neon"]["family"] == "gemini"
        assert defaults["sonnet_med"]["engine"] == "copilot"

        router.save_user_config(
            {
                "brain_profiles": {
                    "neon": {"engine": "opencode", "model": "opencode/big-pickle"},
                    "custom_brain": {"family": "llama", "engine": "ollama", "model": "llama3", "task": "code"},
                    "bad_entry": "ignored",
                }
            }
        )
        merged = router.get_brain_profiles()
        assert merged["neon"]["engine"] == "opencode"
        assert merged["neon"]["model"] == "opencode/big-pickle"
        assert merged["custom_brain"]["family"] == "llama"
        assert "bad_entry" not in merged

        monkeypatch.setenv("HARNESSXGATE_BRAIN_PRIMARY", "freellmapi:nemotron-3-ultra-550b")
        monkeypatch.setenv("HARNESSXGATE_BRAIN_ADVISOR", "claude-opus-4")
        overridden = router.get_brain_profiles()
        assert overridden["neon"]["engine"] == "freellmapi"
        assert overridden["neon"]["model"] == "nemotron-3-ultra-550b"
        assert overridden["sonnet_med"]["model"] == "claude-opus-4"

        monkeypatch.setenv("HARNESSXGATE_BRAIN_PRIMARY", "ollama:")
        assert router.get_brain_profiles()["neon"]["engine"] == "ollama"
        assert router.get_brain_profiles()["neon"]["model"] is None

    def test_preview_redaction_vs_persist_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        red = router._preview("secret prompt   with   spaces")
        assert red.startswith("[redacted:")
        assert "secret prompt" not in red
        assert "25 chars]" in red

        monkeypatch.setenv("HARNESSXGATE_PERSIST_PREVIEW", "1")
        assert router._preview("hello   world", limit=8) == "hello wo"

        monkeypatch.delenv("HARNESSXGATE_PERSIST_PREVIEW")
        monkeypatch.setenv("FLEET_PERSIST_PREVIEW", "1")
        assert router._preview("fallback env") == "fallback env"

    def test_dispatch_ask_cross_engine_vs_pinned_and_agentic_deepai(self) -> None:
        # Pinned engine without allow_cross_engine_failover does NOT cross-failover to freellmapi/ollama
        with (
            mock.patch.object(router, "ask_deepai_agentic", side_effect=RuntimeError("deepai unreachable")) as da_ag,
            mock.patch.object(router, "ask_freellmapi", return_value={"ok": True, "text": "fl"}) as fl,
            mock.patch.object(router, "ask_ollama", return_value={"ok": True, "text": "ol"}) as ol,
        ):
            res = router.dispatch_ask(
                prompt="edit app.py",
                engine="deepai",
                agentic=True,
                allow_cross_engine_failover=False,
            )
        assert res["ok"] is False
        da_ag.assert_called_once()
        fl.assert_not_called()
        ol.assert_not_called()

        # Pinned engine WITH allow_cross_engine_failover fails over to freellmapi -> ollama
        with (
            mock.patch.object(router, "ask_deepai_http", side_effect=RuntimeError("deepai unreachable")),
            mock.patch.object(router, "ask_freellmapi", side_effect=RuntimeError("missing apiKey")),
            mock.patch.object(
                router, "ask_ollama", return_value={"ok": True, "engine": "ollama", "model": "qwen2.5", "text": "LOCAL"}
            ),
        ):
            res2 = router.dispatch_ask(
                prompt="what is 2+2",
                engine="deepai",
                agentic=False,
                allow_cross_engine_failover=True,
            )
        assert res2["ok"] is True
        assert res2["engine"] == "ollama"
        assert res2["text"] == "LOCAL"
        assert len(res2["failover_from"]) == 2

    def test_dispatch_ask_rate_limit_cooldown_written_to_sqlite(self) -> None:
        calls: list[str | None] = []

        def _fake_fl(prompt: str, model: str | None, timeout: float = 90.0, task: str = "code") -> dict[str, Any]:
            calls.append(model)
            if len(calls) == 1:
                raise RuntimeError("HTTP 429 rate limit exceeded")
            return {"ok": True, "engine": "freellmapi", "model": model, "text": "SECOND_OK"}

        with mock.patch.object(router, "ask_freellmapi", side_effect=_fake_fl):
            res = router.dispatch_ask(prompt="quick ping", engine="freellmapi", task="quick")

        assert res["ok"] is True
        assert res["text"] == "SECOND_OK"
        first_model = calls[0]
        assert first_model is not None
        assert router.get_store().is_model_on_cooldown("freellmapi", first_model) is True

        # Non-freellmapi rate limit also persists cooldown in SQLite
        oc_calls: list[str | None] = []

        def _fake_oc(prompt: str, model: str | None, workdir: str, timeout: float = 120.0, agentic: bool = False):
            oc_calls.append(model)
            if len(oc_calls) == 1:
                raise RuntimeError("429 quota exceeded")
            return {"ok": True, "engine": "opencode", "model": model, "text": "OC_OK"}

        with mock.patch.object(router, "ask_opencode", side_effect=_fake_oc):
            res_oc = router.dispatch_ask(prompt="fix api.py", engine="opencode", task="code")
        assert res_oc["ok"] is True
        assert oc_calls[0] is not None
        assert router.get_store().is_model_on_cooldown("opencode", oc_calls[0]) is True

    def test_dispatch_ask_attempt_cap_deadline_and_unsupported_engine(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Attempt cap stops after N attempts
        monkeypatch.setattr(router, "FAST_FALLBACK_MAX_ATTEMPTS", 2)
        with mock.patch.object(router, "ask_opencode", side_effect=RuntimeError("boom")) as oc:
            res = router.dispatch_ask(prompt="fix bug", engine="opencode", task="code")
        assert res["ok"] is False
        assert oc.call_count == 2
        assert any("ATTEMPT_CAP" in e for e in router.get_fleet_status()["recent_events"])

        # Deadline budget hit immediately when budget_s < 0
        monkeypatch.setattr(router, "FAST_FALLBACK_MAX_ATTEMPTS", 0)
        with mock.patch.object(router, "ask_opencode", return_value={"ok": True, "text": "nope"}) as oc2:
            res_dl = router.dispatch_ask(prompt="fix bug", engine="opencode", budget_s=-1.0)
        assert res_dl["ok"] is False
        assert "deadline exceeded" in res_dl["error"]
        oc2.assert_not_called()

        # Unsupported engine fails closed cleanly
        monkeypatch.setenv("HARNESSXGATE_ASK_BUDGET_S", "invalid-float")
        res_bad = router.dispatch_ask(prompt="hi", engine="unknown_engine", failover=False)
        assert res_bad["ok"] is False
        assert "Unsupported engine" in res_bad["error"]

    def test_dispatch_ask_uses_adaptive_ordering_and_exposes_telemetry(self) -> None:
        store = router.get_store()
        for i in range(3):
            store.finish_run(f"oc-bad-{i}", {"ok": False, "engine": "opencode", "model": "m", "elapsed_s": 15.0})
            store.finish_run(f"cp-good-{i}", {"ok": True, "engine": "copilot", "model": "m", "elapsed_s": 1.0})

        with (
            mock.patch.object(router, "ask_opencode", return_value={"ok": True, "engine": "opencode", "text": "OC"}) as oc,
            mock.patch.object(router, "ask_copilot", return_value={"ok": True, "engine": "copilot", "model": "gpt-5", "text": "CP"}) as cp,
        ):
            res = router.dispatch_ask(prompt="write unit test", engine="auto", task="code")
        assert res["ok"] is True
        assert res["engine"] == "copilot"
        cp.assert_called_once()
        oc.assert_not_called()

        tel = router.get_engine_telemetry()
        assert tel["copilot"]["ok"] == 4
        assert tel["opencode"]["ok"] == 0

    def test_stream_ask_sse_and_fallback_paths(self) -> None:
        # 1. FreeLLMAPI SSE streaming path
        fake_events = [
            {"type": "delta", "engine": "freellmapi", "model": "m1", "delta": "Hel"},
            {"type": "delta", "engine": "freellmapi", "model": "m1", "delta": "lo"},
            {"type": "done", "ok": True, "engine": "freellmapi", "model": "m1", "text": "Hello"},
        ]
        with (
            mock.patch.object(drivers, "_get_freellmapi_key", return_value="k-test"),
            mock.patch.object(router, "stream_freellmapi", return_value=iter(fake_events)),
        ):
            out = list(router.stream_ask(prompt="ping", engine="auto"))
        assert out == fake_events

        # 2. Automatic fallback to dispatch_ask when stream_freellmapi raises
        with (
            mock.patch.object(drivers, "_get_freellmapi_key", return_value="k-test"),
            mock.patch.object(router, "stream_freellmapi", side_effect=RuntimeError("sse broken")),
            mock.patch.object(
                router,
                "dispatch_ask",
                return_value={"ok": True, "engine": "copilot", "model": "gpt-5", "text": "FALLBACK"},
            ),
        ):
            out2 = list(router.stream_ask(prompt="ping", engine="freellmapi"))
        assert out2[0] == {"type": "delta", "engine": "copilot", "model": "gpt-5", "delta": "FALLBACK"}
        assert out2[1]["type"] == "done" and out2[1]["ok"] is True

        # 3. Non-freellmapi engine failure yields done without delta
        with mock.patch.object(router, "dispatch_ask", return_value={"ok": False, "error": "down"}):
            out3 = list(router.stream_ask(prompt="ping", engine="ollama"))
        assert len(out3) == 1
        assert out3[0]["type"] == "done" and out3[0]["ok"] is False

    def test_dispatch_brain_and_status_clear_events_helpers(self, monkeypatch: pytest.MonkeyPatch) -> None:
        with mock.patch.object(
            router, "dispatch_ask", return_value={"ok": True, "engine": "copilot", "model": "claude-sonnet-4.5", "text": "LGTM"}
        ) as disp:
            res = router.dispatch_brain("sonnet_med", "review diff")
        assert res["brain_profile"] == "sonnet_med"
        assert res["brain_family"] == "claude"
        assert disp.call_args.kwargs["engine"] == "copilot"
        assert disp.call_args.kwargs["task"] == "review"

        # Unknown profile falls back to neon
        with mock.patch.object(router, "dispatch_ask", return_value={"ok": True, "text": "PLAN"}):
            res2 = router.dispatch_brain("does_not_exist", "plan system")
        assert res2["brain_profile"] == "does_not_exist"
        assert res2["brain_family"] == "gemini"

        # Events log fallback when SQLite events cleared + clear_events wipes both
        router._emit_event("HELLO_EVENT")
        assert any("HELLO_EVENT" in e for e in router.get_fleet_status()["recent_events"])
        router.get_store().clear_events()
        # Fallback reads from EVENTS_LOG_PATH
        assert any("HELLO_EVENT" in e for e in router.get_fleet_status()["recent_events"])
        router.clear_events()
        assert router.get_fleet_status()["recent_events"] == []
        assert router.EVENTS_LOG_PATH.read_text(encoding="utf-8") == ""

        # Log rotation when file exceeds EVENTS_MAX_BYTES + nested lock + helpers
        monkeypatch.setattr(router, "EVENTS_MAX_BYTES", 5)
        router._emit_event("first-big-line")
        router._emit_event("second-line-triggers-rotate")
        assert router.EVENTS_LOG_PATH.with_suffix(".log.1").exists()

        with router._state_file_lock():
            with router._state_file_lock():
                assert router._LOCK_LOCAL.depth == 2
        assert router._LOCK_LOCAL.depth == 0

        assert router._safe_ts("123.5", 0.0) == 123.5
        assert router._safe_ts("bad", 9.0) == 9.0
        monkeypatch.setenv("HARNESSXGATE_STALE_TTL_S", "10")
        assert router._stale_ttl_s() == 60.0
        monkeypatch.setenv("HARNESSXGATE_STALE_TTL_S", "oops")
        assert router._stale_ttl_s() == 900.0

        # Wrapper helpers refresh_model_catalog & get_live_models
        health_stub = {"freellmapi": {"models": ["m-live"]}, "ollama": {}, "deepai": {}, "copilot": {}, "opencode": {"status": "down"}}
        cat = router.refresh_model_catalog(health=health_stub)
        assert cat["ok"] is True
        live = router.get_live_models("freellmapi")
        assert any(r["model_id"] == "m-live" for r in live)


# ===========================================================================
# 4. drivers.py
# ===========================================================================


class TestDrivers:
    def test_http_json_and_tcp_alive(self) -> None:
        opener = _FakeOpener(_FakeHTTPResponse(b'{"hello": "world"}', status=200))
        with mock.patch.object(drivers, "_http_opener", return_value=opener):
            st, data = drivers._http_json(
                "http://127.0.0.1:9000/test",
                method="POST",
                headers={"X-Test": "1"},
                payload={"a": 1},
            )
        assert st == 200
        assert data == {"hello": "world"}
        req, _ = opener.requests[0]
        assert req.get_method() == "POST"
        assert req.get_header("X-test") == "1"

        opener_empty = _FakeOpener(_FakeHTTPResponse(b"   ", status=204))
        with mock.patch.object(drivers, "_http_opener", return_value=opener_empty):
            st2, data2 = drivers._http_json("http://127.0.0.1:9000/empty")
        assert st2 == 204 and data2 == {}

        fake_sock = mock.MagicMock()
        fake_sock.__enter__.return_value = fake_sock
        with mock.patch("harnessxgate.drivers.socket.create_connection", return_value=fake_sock):
            assert drivers._tcp_alive("127.0.0.1", 8080) is True
        with mock.patch("harnessxgate.drivers.socket.create_connection", side_effect=OSError("refused")):
            assert drivers._tcp_alive("127.0.0.1", 8080) is False

    def test_read_env_files_and_config_getters(self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
        env_file = router.HOME_DIR / ".env"
        env_file.write_text(
            "# comment\n"
            "FREELLMAPI_API_KEY='key-from-home'\n"
            "UNRELATED_SECRET=ignored\n"
            "DEEPAI_BEARER_TOKEN=\"da-tok\"\n"
            "BADLINE_WITHOUT_EQUALS\n",
            encoding="utf-8",
        )
        hermes_env = tmp_path / "hermes.env"
        hermes_env.write_text(
            "FREELLMAPI_API_KEY=should-not-override\n"
            "HERMES_CUSTOM_1_API_KEY=hermes-key\n",
            encoding="utf-8",
        )
        monkeypatch.setenv("FLEET_HERMES_ENV", str(hermes_env))

        found = drivers._read_env_files()
        assert found["FREELLMAPI_API_KEY"] == "key-from-home"
        assert found["DEEPAI_BEARER_TOKEN"] == "da-tok"
        assert found["HERMES_CUSTOM_1_API_KEY"] == "hermes-key"
        assert "UNRELATED_SECRET" not in found

        assert drivers._get_freellmapi_key() == "key-from-home"
        router.save_user_config({"freellmapi_api_key": "cfg-key", "freellmapi_url": "http://127.0.0.1:41234/"})
        assert drivers._get_freellmapi_key() == "cfg-key"
        assert drivers._get_freellmapi_url() == "http://127.0.0.1:41234"

        # Env var fallback when config and env files absent
        env_file.unlink()
        hermes_env.unlink()
        router.save_user_config({})
        monkeypatch.setenv("HARNESSXGATE_API_KEY", "env-key-only")
        assert drivers._get_freellmapi_key() == "env-key-only"
        monkeypatch.delenv("HARNESSXGATE_API_KEY")
        assert drivers._get_freellmapi_key() is None

        monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:11435/")
        assert drivers._get_ollama_url() == "http://127.0.0.1:11435"

    def test_ask_and_stream_freellmapi(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Missing key raises
        with pytest.raises(RuntimeError, match="missing apiKey"):
            drivers.ask_freellmapi("hi", None)
        with pytest.raises(RuntimeError, match="missing apiKey"):
            list(drivers.stream_freellmapi("hi", None))

        monkeypatch.setenv("FREELLMAPI_API_KEY", "test-key-123")
        with mock.patch.object(
            drivers,
            "_http_json",
            return_value=(200, {"model": "resolved-m", "choices": [{"message": {"content": "ANS"}}], "usage": {"total": 5}}),
        ):
            res = drivers.ask_freellmapi("hi", "freellmapi/auto:smartnfast")
        assert res["ok"] is True and res["text"] == "ANS" and res["model"] == "resolved-m"

        # Reasoning content fallback & empty error
        with mock.patch.object(
            drivers, "_http_json", return_value=(200, {"choices": [{"message": {"reasoning_content": "THINK"}}]})
        ):
            assert drivers.ask_freellmapi("hi", None)["text"] == "THINK"

        with mock.patch.object(drivers, "_http_json", return_value=(500, {"choices": []})):
            with pytest.raises(RuntimeError, match="empty content"):
                drivers.ask_freellmapi("hi", None)

        # SSE streaming deltas + malformed chunk + [DONE]
        sse_lines = [
            b": keepalive\n",
            b"data: {not-json}\n",
            b'data: {"model": "fast-1", "choices": [{"delta": {"content": "Hi "}}]}\n',
            b'data: {"choices": [{"delta": {"reasoning_content": "there"}}]}\n',
            b"data: [DONE]\n",
        ]
        fake_resp = _FakeHTTPResponse(sse_lines)
        with mock.patch.object(drivers, "_http_opener", return_value=_FakeOpener(fake_resp)):
            events = list(drivers.stream_freellmapi("hello", "freellmapi/auto:smartnfast"))
        assert events[0] == {"type": "delta", "engine": "freellmapi", "model": "fast-1", "delta": "Hi "}
        assert events[1] == {"type": "delta", "engine": "freellmapi", "model": "fast-1", "delta": "there"}
        assert events[2] == {"type": "done", "ok": True, "engine": "freellmapi", "model": "fast-1", "text": "Hi there"}
        assert fake_resp.closed is True

        # Timeout during SSE stream
        fake_resp_slow = _FakeHTTPResponse([b'data: {"choices": [{"delta": {"content": "x"}}]}\n'])
        with (
            mock.patch.object(drivers, "_http_opener", return_value=_FakeOpener(fake_resp_slow)),
            mock.patch("harnessxgate.drivers.time.time", side_effect=[100.0, 200.0]),
        ):
            with pytest.raises(TimeoutError, match="exceeded deadline"):
                list(drivers.stream_freellmapi("hello", timeout=5.0))
        assert fake_resp_slow.closed is True

    def test_ask_ollama_healthy_and_errors(self) -> None:
        with mock.patch.object(router, "check_ollama_health", return_value={"status": "down", "models": []}):
            with pytest.raises(RuntimeError, match="ollama unreachable"):
                drivers.ask_ollama("hi", None)

        with (
            mock.patch.object(router, "check_ollama_health", return_value={"status": "healthy", "models": ["qwen2.5:7b"]}),
            mock.patch.object(
                drivers, "_http_json", return_value=(200, {"choices": [{"message": {"content": "LOCAL_OK"}}]})
            ),
        ):
            res = drivers.ask_ollama("hi", None)
        assert res == {"ok": True, "engine": "ollama", "model": "qwen2.5:7b", "text": "LOCAL_OK"}

        with (
            mock.patch.object(router, "check_ollama_health", return_value={"status": "healthy", "models": ["qwen2.5:7b"]}),
            mock.patch.object(drivers, "_http_json", return_value=(500, {})),
        ):
            with pytest.raises(RuntimeError, match="empty content"):
                drivers.ask_ollama("hi", "qwen2.5:7b")

    def test_ask_deepai_http_and_agentic(self) -> None:
        with mock.patch.object(drivers, "_select_live_deepai", return_value=None):
            with pytest.raises(RuntimeError, match="unreachable"):
                drivers.ask_deepai_http("hi", None)

        cfg = {"base_url": "http://127.0.0.1:6299", "_api_key": "da-key", "reachable": True, "path": "/tmp/deepai/models.json"}
        sse = [
            b"data: {bad}\n",
            b'data: {"model": "glm-5.3-flash", "usage": {"tokens": 7}, "choices": [{"delta": {"content": "OK"}}]}\n',
            b"data: [DONE]\n",
        ]
        with (
            mock.patch.object(drivers, "_select_live_deepai", return_value=cfg),
            mock.patch.object(drivers, "_http_opener", return_value=_FakeOpener(_FakeHTTPResponse(sse))),
        ):
            res = drivers.ask_deepai_http("hi", "deepai/glm-5.3-flash")
        assert res["ok"] is True and res["text"] == "OK" and res["usage"] == {"tokens": 7}

        # Reasoning fallback
        sse_reason = [b'data: {"choices": [{"delta": {"reasoning": "REASONED"}}]}\n', b"data: [DONE]\n"]
        with (
            mock.patch.object(drivers, "_select_live_deepai", return_value=cfg),
            mock.patch.object(drivers, "_http_opener", return_value=_FakeOpener(_FakeHTTPResponse(sse_reason))),
        ):
            assert drivers.ask_deepai_http("hi", None)["text"] == "REASONED"

        # Empty stream error
        with (
            mock.patch.object(drivers, "_select_live_deepai", return_value=cfg),
            mock.patch.object(drivers, "_http_opener", return_value=_FakeOpener(_FakeHTTPResponse([b"data: [DONE]\n"]))),
        ):
            with pytest.raises(RuntimeError, match="empty SSE stream"):
                drivers.ask_deepai_http("hi", None)

        # HTTP error
        with (
            mock.patch.object(drivers, "_select_live_deepai", return_value=cfg),
            mock.patch.object(
                drivers, "_http_opener", return_value=_FakeOpener(lambda _r, _t: (_ for _ in ()).throw(_http_error("http://x", 502, "bad gw")))
            ),
        ):
            with pytest.raises(RuntimeError, match="HTTP 502"):
                drivers.ask_deepai_http("hi", None)

        # Agentic pi CLI native + missing binary
        with (
            mock.patch.object(drivers, "_select_live_deepai", return_value=cfg),
            mock.patch("harnessxgate.drivers.shutil.which", side_effect=lambda name: "/usr/bin/pi" if name == "pi" else None),
            mock.patch(
                "harnessxgate.drivers.subprocess.run",
                return_value=subprocess.CompletedProcess(["pi"], 0, stdout="AGENT_DONE\n", stderr=""),
            ),
        ):
            ag = drivers.ask_deepai_agentic("do work", "deepai/glm-5.3-flash", ".")
        assert ag["ok"] is True and ag["mode"] == "pi-cli" and ag["text"] == "AGENT_DONE"

        with (
            mock.patch.object(drivers, "_select_live_deepai", return_value=cfg),
            mock.patch("harnessxgate.drivers.shutil.which", return_value=None),
        ):
            with pytest.raises(RuntimeError, match="pi CLI not found"):
                drivers.ask_deepai_agentic("do work", None, ".")

    def test_ask_copilot_success_fallback_and_errors(self, tmp_path: pathlib.Path) -> None:
        with mock.patch.object(drivers, "_resolve_copilot_cmd", return_value=None):
            with pytest.raises(RuntimeError, match="copilot CLI not found"):
                drivers.ask_copilot("hi", None, ".")

        stdout_lines = "\n".join(
            [
                "not json",
                "{bad json",
                json.dumps({"type": "session.start", "data": {"sessionId": "sess-1"}}),
                json.dumps({"type": "session.auto_mode_resolved", "data": {"chosenModel": "gpt-6-luna", "availableModels": ["gpt-6-luna"]}}),
                json.dumps({"type": "assistant.message", "data": {"content": "draft", "phase": "thinking"}}),
                json.dumps({"type": "assistant.message", "data": {"content": "FINAL_ANS", "phase": "final_answer", "model": "gpt-6-luna"}}),
                json.dumps({"type": "session.usage_record", "data": {"usage": {"cost": 0, "duration": 42}}}),
                json.dumps({"type": "session.shutdown", "data": {"accountingSnapshot": {"totalPremiumRequestCost": 0, "totalApiDurationMs": 55, "tokenDetails": {"in": 10}}}}),
            ]
        )
        with (
            mock.patch.object(drivers, "_resolve_copilot_cmd", return_value=["copilot"]),
            mock.patch(
                "harnessxgate.drivers.subprocess.run",
                return_value=subprocess.CompletedProcess(["copilot"], 0, stdout=stdout_lines, stderr=""),
            ) as run_mock,
        ):
            res = drivers.ask_copilot("fix bug", "gpt-6-luna", str(tmp_path), agentic=True)
        assert res["ok"] is True
        assert res["mode"] == "agentic"
        assert res["text"] == "FINAL_ANS"
        assert res["session_id"] == "sess-1"
        assert res["duration_ms"] == 55
        assert "--allow-all" in run_mock.call_args[0][0]

        # Nonzero exit / error event raises
        err_stdout = json.dumps({"type": "session.error", "data": {"message": "auth expired"}})
        with (
            mock.patch.object(drivers, "_resolve_copilot_cmd", return_value=["copilot"]),
            mock.patch(
                "harnessxgate.drivers.subprocess.run",
                return_value=subprocess.CompletedProcess(["copilot"], 1, stdout=err_stdout, stderr=""),
            ),
        ):
            with pytest.raises(RuntimeError, match="auth expired"):
                drivers.ask_copilot("hi", None, ".")

    def test_ask_opencode_native_wsl_and_errors(self) -> None:
        with mock.patch.object(drivers, "_resolve_opencode_runtime", return_value={"mode": "none", "bin": None, "url": None}):
            with pytest.raises(RuntimeError, match="opencode CLI not found"):
                drivers.ask_opencode("hi", None, ".")

        with mock.patch.object(drivers, "_resolve_opencode_runtime", return_value={"mode": "native", "bin": "/bin/opencode", "url": "http://127.0.0.1:49374"}):
            with pytest.raises(ValueError, match="cross-engine model"):
                drivers.ask_opencode("hi", "freellmapi/auto", ".")

        oc_stdout = "\n".join(
            [
                "noise",
                json.dumps({"sessionID": "oc-1", "type": "text", "part": {"text": "Hello "}}),
                json.dumps({"sessionID": "oc-1", "type": "text", "part": {"text": "World"}}),
                json.dumps({"type": "step_finish", "part": {"tokens": {"total": 20}, "cost": 0}}),
            ]
        )
        with (
            mock.patch.object(drivers, "_resolve_opencode_runtime", return_value={"mode": "native", "bin": "/bin/opencode", "url": "http://127.0.0.1:49374"}),
            mock.patch(
                "harnessxgate.drivers.subprocess.run",
                return_value=subprocess.CompletedProcess(["opencode"], 0, stdout=oc_stdout, stderr=""),
            ) as run_mock,
        ):
            res = drivers.ask_opencode("hi", "big-pickle", ".", agentic=True)
        assert res["ok"] is True
        assert res["model"] == "opencode/big-pickle"
        assert res["text"] == "Hello World"
        assert res["session_id"] == "oc-1"
        assert "--auto" in run_mock.call_args[0][0]

        # WSL mode + error event
        oc_err = json.dumps({"type": "error", "error": {"msg": "model unavailable"}})
        with (
            mock.patch.object(drivers, "_resolve_opencode_runtime", return_value={"mode": "wsl", "distro": "Debian", "bin": "/usr/bin/opencode", "url": "http://127.0.0.1:49374"}),
            mock.patch(
                "harnessxgate.drivers.subprocess.run",
                return_value=subprocess.CompletedProcess(["wsl"], 1, stdout=oc_err, stderr=""),
            ) as wsl_run,
        ):
            with pytest.raises(RuntimeError, match="opencode run failed"):
                drivers.ask_opencode("hi", "opencode/big-pickle", "C:/repo")
        assert wsl_run.call_args[0][0][:3] == ["wsl", "-d", "Debian"]

    def test_health_checks_all_five_engines(self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
        # 1. FreeLLMAPI: healthy, auth_required (401), auth_required (no key), down
        monkeypatch.setenv("FREELLMAPI_API_KEY", "k1")
        with mock.patch.object(
            drivers,
            "_http_json",
            side_effect=[(200, {"status": "ok"}), (200, {"data": [{"id": "m1"}, {"id": "m2"}]})],
        ):
            fl = drivers.check_freellmapi_health()
        assert fl["status"] == "healthy" and fl["model_count"] == 2

        with mock.patch.object(
            drivers, "_http_json", side_effect=[(200, {"status": "ok"}), _http_error("http://x/v1/models", 401)]
        ):
            fl_401 = drivers.check_freellmapi_health()
        assert fl_401["status"] == "auth_required"

        monkeypatch.delenv("FREELLMAPI_API_KEY")
        with mock.patch.object(drivers, "_http_json", return_value=(200, {"status": "ok"})):
            fl_nokey = drivers.check_freellmapi_health()
        assert fl_nokey["status"] == "auth_required"

        with mock.patch.object(drivers, "_http_json", side_effect=OSError("refused")):
            fl_down = drivers.check_freellmapi_health()
        assert fl_down["status"] == "down"

        # 2. Ollama: healthy, 0 models -> down, unreachable -> down
        with mock.patch.object(drivers, "_http_json", return_value=(200, {"models": [{"name": "qwen2.5"}]})):
            ol = drivers.check_ollama_health()
        assert ol["status"] == "healthy" and ol["models"] == ["qwen2.5"]

        with mock.patch.object(drivers, "_http_json", return_value=(200, {"models": []})):
            ol_empty = drivers.check_ollama_health()
        assert ol_empty["status"] == "down" and "no models" in ol_empty["error"]

        with mock.patch.object(drivers, "_http_json", side_effect=OSError("down")):
            assert drivers.check_ollama_health()["status"] == "down"

        # 3. Copilot: not_installed, healthy with config & DB, auth_required
        with mock.patch.object(drivers, "_resolve_copilot_bin", return_value=None):
            assert drivers.check_copilot_health()["status"] == "not_installed"

        fake_home = tmp_path / "fake_home"
        cp_dir = fake_home / ".copilot"
        cp_dir.mkdir(parents=True)
        (cp_dir / "config.json").write_text('// comment\n{"loggedInUsers": [{"login": "alice"}]}\n', encoding="utf-8")
        db_path = cp_dir / "session-store.db"
        con = sqlite3.connect(str(db_path))
        con.execute("CREATE TABLE assistant_usage_events (session_id TEXT, model TEXT)")
        con.execute("INSERT INTO assistant_usage_events VALUES ('s1', 'gpt-5')")
        con.commit()
        con.close()

        with (
            mock.patch("harnessxgate.drivers.pathlib.Path.home", return_value=fake_home),
            mock.patch.object(drivers, "_resolve_copilot_bin", return_value="/bin/copilot"),
            mock.patch(
                "harnessxgate.drivers.subprocess.run",
                return_value=subprocess.CompletedProcess(["copilot"], 0, stdout="1.2.3\n", stderr=""),
            ),
        ):
            cp = drivers.check_copilot_health()
        assert cp["status"] == "healthy" and cp["version"] == "1.2.3" and cp["observed_models"] == ["gpt-5"]

        (cp_dir / "config.json").write_text('{"loggedInUsers": []}', encoding="utf-8")
        with (
            mock.patch("harnessxgate.drivers.pathlib.Path.home", return_value=fake_home),
            mock.patch.object(drivers, "_resolve_copilot_bin", return_value="/bin/copilot"),
            mock.patch(
                "harnessxgate.drivers.subprocess.run",
                return_value=subprocess.CompletedProcess(["copilot"], 0, stdout="1.2.3\n", stderr=""),
            ),
        ):
            cp_unauth = drivers.check_copilot_health()
        assert cp_unauth["status"] == "auth_required"

        # 4. OpenCode: not_installed, healthy with version + models + /api/provider, down
        with mock.patch.object(drivers, "_resolve_opencode_runtime", return_value={"mode": "none", "bin": None, "url": None}):
            assert drivers.check_opencode_health()["status"] == "not_installed"

        with (
            mock.patch.object(drivers, "_resolve_opencode_runtime", return_value={"mode": "native", "bin": "/bin/opencode", "url": "http://127.0.0.1:49374"}),
            mock.patch(
                "harnessxgate.drivers.subprocess.run",
                side_effect=[
                    subprocess.CompletedProcess(["opencode"], 0, stdout="2.1.2\n", stderr=""),
                    subprocess.CompletedProcess(["opencode"], 0, stdout="opencode/big-pickle free\n", stderr=""),
                ],
            ),
            mock.patch.object(drivers, "_get_opencode_service_auth", return_value="Basic abc"),
            mock.patch.object(drivers, "_http_json", return_value=(200, {"data": [{"id": "opencode"}]})),
        ):
            oc = drivers.check_opencode_health()
        assert oc["status"] == "healthy" and oc["version"] == "2.1.2" and oc["providers"] == ["opencode"]

        with (
            mock.patch.object(drivers, "_resolve_opencode_runtime", return_value={"mode": "native", "bin": "/bin/opencode", "url": "http://127.0.0.1:49374"}),
            mock.patch("harnessxgate.drivers.subprocess.run", side_effect=OSError("missing")),
        ):
            assert drivers.check_opencode_health()["status"] == "down"

        # 5. DeepAI: not_installed, healthy with zero & paid theos, auth_required
        models_json = tmp_path / "models.json"
        models_json.write_text(
            json.dumps(
                {
                    "providers": {
                        "deepai": {
                            "baseUrl": "http://127.0.0.1:6299/",
                            "apiKey": "da-secret",
                            "models": [
                                {"id": "glm-5.3-flash", "theosPerRequest": "0"},
                                {"id": "pro-model", "theosPerRequest": "3"},
                            ],
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        with (
            mock.patch.object(drivers, "_deepai_models_candidates", return_value=[models_json]),
            mock.patch.object(drivers, "_probe_deepai_transport", return_value=(True, True, "HTTP 200")),
            mock.patch.object(drivers, "_resolve_deepai_cli", return_value=None),
        ):
            da = drivers.check_deepai_health()
        assert da["status"] == "healthy"
        assert da["zero_theos_models"] == ["glm-5.3-flash"]
        assert da["paid_theos_models"] == {"pro-model": 3}

        with (
            mock.patch.object(drivers, "_deepai_models_candidates", return_value=[models_json]),
            mock.patch.object(drivers, "_probe_deepai_transport", return_value=(True, False, "POST HTTP 401")),
            mock.patch.object(drivers, "_resolve_deepai_cli", return_value=None),
        ):
            assert drivers.check_deepai_health()["status"] == "auth_required"

        with (
            mock.patch.object(drivers, "_deepai_models_candidates", return_value=[]),
            mock.patch.object(drivers, "_resolve_deepai_cli", return_value=None),
        ):
            assert drivers.check_deepai_health()["status"] == "not_installed"

        # 6. check_all_health aggregates all 5 engines
        with (
            mock.patch.object(drivers, "check_opencode_health", return_value={"status": "healthy"}),
            mock.patch.object(drivers, "check_copilot_health", return_value={"status": "healthy"}),
            mock.patch.object(drivers, "check_freellmapi_health", return_value={"status": "healthy"}),
            mock.patch.object(drivers, "check_deepai_health", return_value={"status": "down"}),
            mock.patch.object(drivers, "check_ollama_health", return_value={"status": "down"}),
        ):
            all_h = drivers.check_all_health()
        assert set(all_h.keys()) == {"opencode", "copilot", "freellmapi", "deepai", "ollama"}

    def test_probe_deepai_transport_and_service_auth(self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
        # GET 200 -> reachable & authed
        assert drivers._probe_deepai_transport(_FakeOpener(_FakeHTTPResponse(b"ok", 200)), "http://x", "k") == (
            True,
            True,
            "HTTP 200",
        )
        # GET 404 -> probes POST -> 401 transport auth required
        calls = {"n": 0}

        def _seq(req: Any, _t: float) -> Any:
            calls["n"] += 1
            if calls["n"] == 1:
                raise _http_error("http://x/", 404, "not found")
            raise _http_error("http://x/chat/completions", 401, "transport authentication failed")

        reachable, authed, detail = drivers._probe_deepai_transport(_FakeOpener(_seq), "http://x", "k")
        assert reachable is True and authed is False and "401" in detail

        # GET OSError -> unreachable
        def _err(_req: Any, _t: float) -> Any:
            raise OSError("refused")

        assert drivers._probe_deepai_transport(_FakeOpener(_err), "http://x", "k")[0] is False

        # _get_opencode_service_auth reads OPENCODE_SERVICE_JSON
        svc_json = tmp_path / "service.json"
        svc_json.write_text('{"password": "pw123"}', encoding="utf-8")
        monkeypatch.setenv("OPENCODE_SERVICE_JSON", str(svc_json))
        auth = drivers._get_opencode_service_auth({"mode": "native"})
        assert auth is not None and auth.startswith("Basic ")

    def test_list_sessions_across_engines(self, tmp_path: pathlib.Path) -> None:
        # OpenCode sessions: list + detail + no-auth error
        with (
            mock.patch.object(drivers, "_resolve_opencode_runtime", return_value={"mode": "native", "url": "http://127.0.0.1:49374"}),
            mock.patch.object(drivers, "_get_opencode_service_auth", return_value="Basic abc"),
            mock.patch.object(
                drivers,
                "_http_json",
                return_value=(200, {"data": [{"id": "oc1", "title": "Fix", "model": {"providerID": "opencode", "id": "big-pickle"}}]}),
            ),
        ):
            oc_list = drivers.list_opencode_sessions(limit=5)
        assert oc_list["ok"] is True and oc_list["count"] == 1

        with (
            mock.patch.object(drivers, "_resolve_opencode_runtime", return_value={"mode": "native", "url": "http://127.0.0.1:49374"}),
            mock.patch.object(drivers, "_get_opencode_service_auth", return_value="Basic abc"),
            mock.patch.object(
                drivers,
                "_http_json",
                side_effect=[(200, {"data": {"id": "oc1", "title": "Fix"}}), (200, {"data": [{"role": "user", "text": "hi"}]})],
            ),
        ):
            oc_det = drivers.list_opencode_sessions(limit=5, session_id="oc1")
        assert oc_det["ok"] is True and oc_det["session"]["id"] == "oc1"

        with (
            mock.patch.object(drivers, "_resolve_opencode_runtime", return_value={"mode": "none", "url": None}),
            mock.patch.object(drivers, "_get_opencode_service_auth", return_value=None),
        ):
            assert drivers.list_opencode_sessions()["ok"] is False

        # Copilot sessions: temp SQLite DB list + detail
        fake_home = tmp_path / "sess_home"
        cp_dir = fake_home / ".copilot"
        cp_dir.mkdir(parents=True)
        db_path = cp_dir / "session-store.db"
        con = sqlite3.connect(str(db_path))
        con.execute("CREATE TABLE sessions (id TEXT, cwd TEXT, repository TEXT, branch TEXT, summary TEXT, created_at TEXT, updated_at TEXT)")
        con.execute("CREATE TABLE turns (session_id TEXT, turn_index INT, user_message TEXT, assistant_response TEXT, timestamp TEXT)")
        con.execute("CREATE TABLE assistant_usage_events (session_id TEXT, model TEXT)")
        con.execute("INSERT INTO sessions VALUES ('cp1', '/repo', 'r', 'main', 'Demo', '2026-01-01T00:00:00Z', '2026-01-01T01:00:00Z')")
        con.execute("INSERT INTO turns VALUES ('cp1', 1, 'hello', 'world', '2026-01-01T00:01:00Z')")
        con.execute("INSERT INTO assistant_usage_events VALUES ('cp1', 'gpt-5')")
        con.commit()
        con.close()

        # DeepAI sessions: temp JSONL
        da_root = fake_home / ".deepai-code" / "userdata" / "deepai" / "pi" / "deepai" / "sessions"
        da_root.mkdir(parents=True)
        (da_root / "da1.jsonl").write_text(
            json.dumps({"id": "da1", "cwd": "/repo", "timestamp": "2026-01-01T02:00:00Z"}) + "\n"
            + json.dumps({"type": "message", "message": {"role": "user", "content": "hi"}}) + "\n",
            encoding="utf-8",
        )

        with (
            mock.patch("harnessxgate.drivers.pathlib.Path.home", return_value=fake_home),
            mock.patch.object(drivers, "_wsl_home", return_value=str(fake_home / "wsl_none")),
            mock.patch.object(drivers, "list_opencode_sessions", return_value={"ok": True, "count": 0, "sessions": []}),
        ):
            all_sess = drivers.list_sessions(engine="all", limit=5)
            cp_det = drivers.list_copilot_sessions(limit=5, session_id="cp1")
            da_det = drivers.list_deepai_sessions(limit=5, session_id="da1")

        assert set(all_sess.keys()) == {"opencode", "copilot", "deepai"}
        assert all_sess["copilot"]["count"] == 1
        assert all_sess["deepai"]["count"] == 1
        assert cp_det["ok"] is True and len(cp_det["turns"]) == 1
        assert da_det["ok"] is True and len(da_det["tail_records"]) == 2

        # Store smoke check to ensure FleetStore is used cleanly
        assert isinstance(router.get_store(), FleetStore)
        assert time.time() > 0
        assert os.path.isdir(router.HOME_DIR)
