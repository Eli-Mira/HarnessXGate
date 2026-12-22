"""Tests for the free-only task routing profiles and the fast fallback cascade."""

from __future__ import annotations

import json
import pathlib
import tempfile
import unittest
from unittest import mock

from harnessxgate import router, routing_profiles

EXPECTED_TASKS = {
    "security",
    "coding",
    "code-review",
    "ui-ux",
    "testing",
    "refactor",
    "docs",
    "research",
    "uncensored-creative",
}

# Providers whose free status is established (free tier / :free / keyless).
FREE_PROVIDERS = {
    "inferway",
    "malibu",
    "aihorde",
    "apisfreellm",
    "kitani",
    "nara",
    "pollinations",
    "openrouter",
    "opencode",
}

# Paid-only media families and non-free providers that must never be routed.
PAID_ONLY_MARKERS = (
    "/gpt-image",
    "/nano-banana",
    "/kling-",
    "/wan-",
    "/seedance-",
    "/minimax-h3",
    "oathbreaker",
)


class TestRoutingProfileData(unittest.TestCase):
    def test_expected_task_types_have_ordered_profiles(self) -> None:
        for task in EXPECTED_TASKS:
            self.assertIn(task, routing_profiles.TASK_ROUTING_PROFILES)
        for task, routes in routing_profiles.TASK_ROUTING_PROFILES.items():
            self.assertTrue(routes, f"{task} profile must not be empty")
            self.assertEqual(len(routes), len(set(routes)), f"{task} profile has duplicate routes")

    def test_alias_and_unknown_task_lookup_never_raises(self) -> None:
        self.assertEqual(
            routing_profiles.get_task_profile("code"),
            routing_profiles.get_task_profile("coding"),
        )
        self.assertEqual(
            routing_profiles.get_task_profile("review"),
            routing_profiles.get_task_profile("code-review"),
        )
        self.assertEqual(
            routing_profiles.get_task_profile("  SECURITY  "),
            routing_profiles.get_task_profile("security"),
        )
        default = routing_profiles.get_task_profile(routing_profiles.DEFAULT_TASK_PROFILE)
        for weird in (None, "", "   ", "no-such-task", 42):
            self.assertEqual(routing_profiles.get_task_profile(weird), default)
            self.assertTrue(routing_profiles.get_builtin_free_profile(weird))

    def test_every_route_is_well_formed(self) -> None:
        for profile in (
            routing_profiles.TASK_ROUTING_PROFILES,
            routing_profiles.BUILTIN_FREE_ROUTING_PROFILES,
        ):
            for task, routes in profile.items():
                for route in routes:
                    parts = routing_profiles.split_route(route)
                    self.assertIsNotNone(parts, f"{task}: malformed route {route!r}")
                    engine, model = parts
                    self.assertIn(engine, routing_profiles.KNOWN_ENGINES)
                    self.assertTrue(model)

    def test_profiles_are_free_only(self) -> None:
        for routes in routing_profiles.TASK_ROUTING_PROFILES.values():
            for route in routes:
                engine, model = routing_profiles.split_route(route)
                self.assertEqual(engine, "opencode")
                provider = model.split("/")[0]
                self.assertIn(provider, FREE_PROVIDERS, route)
                self.assertNotIn("oathbreaker", route)
                for marker in PAID_ONLY_MARKERS:
                    self.assertNotIn(marker, route.lower(), f"paid-only route leaked: {route}")
                if provider == "openrouter":
                    self.assertTrue(model.endswith(":free"), f"non-:free OpenRouter route: {route}")

    def test_builtin_free_profile_covers_freellmapi_and_opencode(self) -> None:
        combined = []
        for routes in routing_profiles.BUILTIN_FREE_ROUTING_PROFILES.values():
            combined.extend(routes)
        self.assertTrue(any(r.startswith("freellmapi:") for r in combined))
        self.assertTrue(any(r.startswith("opencode:opencode/") for r in combined))
        # OpenCode built-ins referenced by the profile are the router's free set.
        for route in combined:
            engine, model = routing_profiles.split_route(route)
            if engine == "opencode" and model.startswith("opencode/"):
                self.assertIn(model, router.OPENCODE_FREE_MODELS)

    def test_routes_for_engine_filters_by_engine_and_dedupes(self) -> None:
        routes = routing_profiles.routes_for_engine("coding", "opencode")
        self.assertTrue(routes)
        self.assertTrue(all(isinstance(r, str) and r for r in routes))
        self.assertEqual(len(routes), len(set(routes)))
        self.assertEqual(routing_profiles.routes_for_engine("coding", "deepai"), [])
        self.assertEqual(routing_profiles.routes_for_engine("coding", ""), [])

    def test_malformed_profile_entries_are_skipped(self) -> None:
        with mock.patch.dict(
            routing_profiles.TASK_ROUTING_PROFILES,
            {"coding": ["no-separator", "opencode:", ":model", 42, "opencode:good-model"]},
        ):
            routes = routing_profiles.routes_for_engine("coding", "opencode", include_builtin=False)
        self.assertEqual(routes, ["good-model"])

    def test_describe_profiles_is_json_serializable(self) -> None:
        payload = routing_profiles.describe_profiles()
        self.assertEqual(payload["strategy"], "best_of_the_best_free_only")
        self.assertIn("preferred_profiles", payload)
        self.assertIn("builtin_free_profiles", payload)
        json.dumps(payload)


class TestRouterProfileWiring(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        tmp_path = pathlib.Path(self._tmp.name)
        self._orig_home = router.HOME_DIR
        self._orig_state = router.STATE_PATH
        self._orig_events = router.EVENTS_LOG_PATH
        self._orig_config = router.CONFIG_PATH
        router.HOME_DIR = tmp_path
        router.STATE_PATH = tmp_path / "fleet_state.json"
        router.EVENTS_LOG_PATH = tmp_path / "fleet_events.log"
        router.CONFIG_PATH = tmp_path / "config.json"

    def tearDown(self) -> None:
        router.HOME_DIR = self._orig_home
        router.STATE_PATH = self._orig_state
        router.EVENTS_LOG_PATH = self._orig_events
        router.CONFIG_PATH = self._orig_config
        self._tmp.cleanup()

    def test_models_for_engine_prepends_profile_and_keeps_existing_ladder(self) -> None:
        expected = routing_profiles.routes_for_engine("security", "opencode")
        models = router._models_for_engine("opencode", None, failover=True, task="security")
        self.assertEqual(models[: len(expected)], expected)
        # Existing curated ladder entries survive after the profile prefix.
        self.assertIn("opencode/big-pickle", models)
        self.assertEqual(len(models), len(set(models)))

    def test_models_for_engine_without_profile_routes_is_unchanged(self) -> None:
        models = router._models_for_engine("freellmapi", None, failover=True, task="quick")
        self.assertIn("auto:smartnfast", models)
        # Baseline ladder order is preserved behind the free-pool profile route.
        self.assertIn("auto:best-free-pool", models)

    def test_unknown_task_is_graceful(self) -> None:
        models = router._models_for_engine("opencode", None, failover=True, task="totally-unknown")
        self.assertTrue(models)
        self.assertEqual(
            models[: len(routing_profiles.routes_for_engine("coding", "opencode"))],
            routing_profiles.routes_for_engine("coding", "opencode"),
        )

    def test_dispatch_falls_back_to_next_candidate_on_rate_limit(self) -> None:
        first, second = routing_profiles.routes_for_engine("security", "opencode")[:2]
        calls = []

        def fake_ask(prompt, model, workdir, timeout=120.0, agentic=False):
            calls.append(model)
            if model == first:
                raise RuntimeError("HTTP 429 rate limit")
            return {"ok": True, "engine": "opencode", "model": model, "text": "SECOND_OK"}

        with mock.patch.object(router, "ask_opencode", side_effect=fake_ask):
            res = router.dispatch_ask(prompt="audit this", engine="opencode", task="security", timeout=99)

        self.assertTrue(res["ok"])
        self.assertEqual(res["model"], second)
        self.assertEqual(calls[:2], [first, second])
        self.assertTrue(router.get_store().is_model_on_cooldown("opencode", first))

    def test_dispatch_timeout_moves_to_next_candidate(self) -> None:
        def fake_ask(prompt, model, workdir, timeout=120.0, agentic=False):
            if model.endswith("big-pickle") or "claude-opus-5.5" in str(model):
                raise RuntimeError("Command timed out after 30 seconds")
            return {"ok": True, "engine": "opencode", "model": model, "text": "OK"}

        with mock.patch.object(router, "ask_opencode", side_effect=fake_ask):
            res = router.dispatch_ask(prompt="audit this", engine="opencode", task="security", timeout=99)

        self.assertTrue(res["ok"], res)
        self.assertGreaterEqual(len(res.get("failover_from", [])), 1)

    def test_fast_fallback_uses_short_timeout_after_first_attempt(self) -> None:
        seen_timeouts = []

        def fake_ask(prompt, model, workdir, timeout=120.0, agentic=False):
            seen_timeouts.append(timeout)
            if len(seen_timeouts) == 1:
                raise RuntimeError("boom")
            return {"ok": True, "engine": "opencode", "model": model, "text": "OK"}

        with (
            mock.patch.object(router, "ask_opencode", side_effect=fake_ask),
            mock.patch.object(router, "FAST_FALLBACK_ATTEMPT_TIMEOUT_S", 7.5),
        ):
            res = router.dispatch_ask(prompt="audit this", engine="opencode", task="security", timeout=99)

        self.assertTrue(res["ok"])
        self.assertEqual(seen_timeouts[0], 99)
        self.assertEqual(seen_timeouts[1], 7.5)

    def test_fast_fallback_attempt_cap(self) -> None:
        with (
            mock.patch.object(router, "ask_opencode", side_effect=RuntimeError("boom")) as ask,
            mock.patch.object(router, "FAST_FALLBACK_MAX_ATTEMPTS", 2),
        ):
            res = router.dispatch_ask(prompt="audit this", engine="opencode", task="security")

        self.assertFalse(res["ok"])
        self.assertEqual(ask.call_count, 2)
        self.assertEqual(len(res["attempts"]), 2)

    def test_dispatch_with_empty_candidates_does_not_crash(self) -> None:
        with mock.patch.object(router, "_models_for_engine", return_value=[]):
            res = router.dispatch_ask(prompt="hello", engine="opencode", task="security")
        self.assertFalse(res["ok"])
        self.assertEqual(res["attempts"], [])

    def test_catalog_surfaces_task_profiles(self) -> None:
        payload = router.get_task_routing_profiles()
        self.assertIn("preferred_profiles", payload)
        self.assertIn("builtin_free_profiles", payload)


if __name__ == "__main__":
    unittest.main()
