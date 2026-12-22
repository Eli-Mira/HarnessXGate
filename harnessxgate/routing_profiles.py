"""Data-driven, free-only task routing profiles for HarnessXGate.

Two ordered preference profiles are defined:

1. ``TASK_ROUTING_PROFILES`` (preferred) - strongest free routes from the
   operator's OpenCode provider catalog: Inferway, Malibu, Kitani, Pollinations,
   OpenRouter ``:free`` models, AI Horde and APIsFreeLLM.
2. ``BUILTIN_FREE_ROUTING_PROFILES`` (built-in free tail) - FreeLLMAPI's free
   auto pool, OpenCode's built-in ``opencode/*-free`` models, and the keyless
   free providers (AI Horde, APIsFreeLLM, OpenRouter ``:free``).

Every route is ``"<engine>:<model>"`` where ``engine`` is a HarnessXGate engine
(``opencode``, ``copilot``, ``freellmapi``, ``deepai``, ``ollama``) and ``model``
is the engine-native model id. Nothing here is hardwired into router logic:
``router._models_for_engine`` only asks :func:`routes_for_engine` for this
engine's ordered models and prepends them to the engine's existing ladder.

Free-only policy
----------------
- AI Horde and APIsFreeLLM are free.
- OpenRouter entries must end in ``:free``.
- Pollinations entries are free-tier models (no ``paid_only`` marker).
- Kitani, Malibu and Inferway are free-tier providers (Malibu/Inferway are
  bounded by a free daily allowance), so their text models are usable without
  a paid balance.
- Paid-only media models (image/video/audio) are never listed.
- Providers whose free status is not established (e.g. Oathbreaker) and paid
  credit engines (DeepAI ``theos``) are deliberately absent. Ollama is free but
  its installed models are unknown at import time, so it is left to the
  existing engine ladder.

Keeping this as plain data means a new model or provider is a one-line edit,
and an unavailable route simply falls through to the next candidate.
"""

from __future__ import annotations

from typing import Any

ROUTE_SEPARATOR = ":"

# Engines the router dispatches to (see router.dispatch_ask).
KNOWN_ENGINES: tuple[str, ...] = ("opencode", "copilot", "freellmapi", "deepai", "ollama")

# ---------------------------------------------------------------------------
# Profile 1 - preferred free routes from the OpenCode provider catalog
# ---------------------------------------------------------------------------

TASK_ROUTING_PROFILES: dict[str, list[str]] = {
    "quick": [
        # Temporary Nara Router free routes (remove to disconnect)
        "opencode:nara/mistral-medium-free",
        "opencode:nara/glm-5.3-flash-free",
        "opencode:openrouter/nvidia/nemotron-3.5-lightning:free",
        "opencode:pollinations/z-ai/glm-5.3-flash",
        "opencode:inferway/z-ai/glm-5.3-flash",
        "opencode:openrouter/google/gemma-4-26b-a4b-it:free",
        "opencode:kitani/microsoft/phi-4-mini-instruct",
        "opencode:malibu/qwen3-8b",
    ],
    "security": [
        "opencode:inferway/anthropic/claude-opus-5.5",
        "opencode:inferway/openai/gpt-6.2-sol",
        "opencode:malibu/claude-opus-5.5",
        "opencode:pollinations/community/AkshayCoder48/claude-opus-5",
        "opencode:openrouter/z-ai/glm-5.3:free",
        "opencode:kitani/qwen/qwen4-35b-a3b",
        "opencode:aihorde/Qwen/Qwen4-35B-A3B",
    ],
    "coding": [
        # Temporary Nara Router free routes (remove to disconnect)
        "opencode:nara/mistral-medium-free",
        "opencode:nara/glm-5.3-flash-free",
        "opencode:pollinations/openai/gpt-5.3-codex",
        "opencode:inferway/anthropic/claude-opus-5.5",
        "opencode:inferway/openai/gpt-6.2-sol",
        "opencode:malibu/deepseek-v4-pro",
        "opencode:inferway/deepseek/deepseek-v4.1-flash-1214",
        "opencode:pollinations/z-ai/glm-5.3",
        "opencode:openrouter/z-ai/glm-5.3:free",
        "opencode:kitani/qwen/qwen4-35b-a3b",
        "opencode:aihorde/koboldcpp/Qwen3-Coder-Next",
    ],
    "code-review": [
        "opencode:inferway/anthropic/claude-opus-5.5",
        "opencode:malibu/claude-sonnet-5.5",
        "opencode:pollinations/community/AkshayCoder48/claude-opus-5",
        "opencode:inferway/openai/gpt-6.3-astra",
        "opencode:openrouter/z-ai/glm-5.3:free",
        "opencode:kitani/qwen/qwen3.8-27b-antislop",
        "opencode:aihorde/Qwen/Qwen3.8-Flash-Next",
    ],
    "ui-ux": [
        "opencode:inferway/anthropic/claude-opus-5.5",
        "opencode:malibu/claude-fable-5.2",
        "opencode:pollinations/openai/gpt-6.2-astra",
        "opencode:inferway/openai/gpt-6.2-sol",
        "opencode:openrouter/google/gemma-4-31b-it:free",
        "opencode:kitani/TheDrummer/Cydonia-24B-v4.3",
        "opencode:aihorde/Qwen/Qwen4-35B-A3B",
    ],
    "testing": [
        "opencode:inferway/deepseek/deepseek-v4.1-flash-1214",
        "opencode:pollinations/openai/gpt-5.3-codex",
        "opencode:inferway/openai/gpt-6.2-sol",
        "opencode:malibu/claude-sonnet-5.5",
        "opencode:openrouter/recursive/flint-v1.1:free",
        "opencode:kitani/qwen/qwen4-35b-a3b",
        "opencode:aihorde/koboldcpp/Qwen3-Coder-Next",
    ],
    "refactor": [
        "opencode:inferway/anthropic/claude-opus-5.5",
        "opencode:inferway/deepseek/deepseek-v4.1-flash-1214",
        "opencode:malibu/deepseek-v4-pro",
        "opencode:pollinations/openai/gpt-5.3-codex",
        "opencode:openrouter/z-ai/glm-5.3:free",
        "opencode:kitani/qwen/qwen4-35b-a3b",
        "opencode:aihorde/Qwen/Qwen4-35B-A3B",
    ],
    "docs": [
        "opencode:inferway/anthropic/claude-sonnet-5.5",
        "opencode:pollinations/openai/gpt-6.2-sol",
        "opencode:malibu/gemini-4-neon",
        "opencode:openrouter/z-ai/glm-5.3:free",
        "opencode:kitani/kitani/clover-2",
        "opencode:aihorde/Qwen/Qwen3.8-Flash-Next",
    ],
    "research": [
        "opencode:malibu/gemini-4-neon",
        "opencode:inferway/anthropic/claude-opus-5.5",
        "opencode:inferway/qwen/qwen4-35b-a3b",
        "opencode:pollinations/openai/gpt-6.2-sol",
        "opencode:openrouter/nvidia/nemotron-3-ultra-550b-a55b:free",
        "opencode:kitani/qwen/qwen4-35b-a3b",
        "opencode:aihorde/Qwen/Qwen4-35B-A3B",
    ],
    "uncensored-creative": [
        "opencode:inferway/z-ai/glm-5.3-flash-uncensored",
        "opencode:malibu/glm-5.3-uncensored",
        "opencode:kitani/qwen/qwen4-35b-a3b-abliterated",
        "opencode:aihorde/koboldcpp/G4-MeroMero-26B-A4B-it-uncensored-heretic",
        "opencode:malibu/kimi-k3.1-pro-uncensored",
        "opencode:inferway/deepseek/deepseek-v4.1-uncensored",
        "opencode:apisfreellm/free-ai",
    ],
}

# Kitani free-tier routes (non-uncensored only). Appended as fallbacks so the
# curated best models above stay first; uncensored/abliterated models are for
# personal use and deliberately never routed through the fleet.
KITANI_FREE_ROUTES: tuple[str, ...] = (
    "opencode:kitani/qwen/qwen4-35b-a3b",
    "opencode:kitani/qwen/qwen3.8-27b-antislop",
    "opencode:kitani/qwen/qwen3.8-27b-swift",
    "opencode:kitani/google/gemma-4-31b-it",
    "opencode:kitani/google/gemma-4-26b-a4b-it",
    "opencode:kitani/mistralai/mistral-small-3.2-24b-instruct",
    "opencode:kitani/nvidia/nemotron-3-nano-30b-a3b",
    "opencode:kitani/kitani/clover-2",
)


def _with_kitani_fallbacks(routes: list[str]) -> list[str]:
    """Curated routes first, then the Kitani free tail without duplicates."""
    return routes + [route for route in KITANI_FREE_ROUTES if route not in routes]


TASK_ROUTING_PROFILES = {
    task: _with_kitani_fallbacks(routes) for task, routes in TASK_ROUTING_PROFILES.items()
}

# ---------------------------------------------------------------------------
# Profile 2 - built-in free tail (FreeLLMAPI + OpenCode free + keyless providers)
# ---------------------------------------------------------------------------

# Fine-grained task types collapse onto the four legacy buckets for this profile.
BUILTIN_TASK_BUCKETS: dict[str, str] = {
    "quick": "quick",
    "security": "review",
    "coding": "code",
    "code-review": "review",
    "ui-ux": "code",
    "testing": "code",
    "refactor": "deep",
    "docs": "quick",
    "research": "deep",
    "uncensored-creative": "deep",
}

BUILTIN_FREE_ROUTING_PROFILES: dict[str, list[str]] = {
    "quick": [
        "opencode:opencode/nemotron-3.5-lightning-free",
        "freellmapi:auto:best-free-pool",
        "opencode:opencode/mimo-v2.6-flash-free",
        "opencode:opencode/hy4-flash-free",
        "opencode:apisfreellm/free-ai",
    ],
    "code": [
        "freellmapi:auto:best-free-pool",
        "opencode:opencode/deepseek-v4.1-flash-free",
        "opencode:opencode/flint-v1.1-free",
        "opencode:opencode/iceman-free",
        "opencode:opencode/mimo-v2.6-flash-free",
        "opencode:openrouter/z-ai/glm-5.3:free",
    ],
    "deep": [
        "opencode:opencode/deepseek-v4.1-flash-free",
        "freellmapi:auto:best-free-pool",
        "opencode:opencode/nemotron-3.5-super-vl-free",
        "opencode:opencode/subq-savant-1.4-free",
        "opencode:opencode/tidepool-alpha-free",
        "opencode:aihorde/Qwen/Qwen4-35B-A3B",
    ],
    "review": [
        "opencode:opencode/deepseek-v4.1-flash-free",
        "freellmapi:auto:best-free-pool",
        "opencode:opencode/nemotron-3.5-super-vl-free",
        "opencode:opencode/flint-v1.1-free",
        "opencode:openrouter/z-ai/glm-5.3:free",
    ],
}

# ---------------------------------------------------------------------------
# Task vocabulary
# ---------------------------------------------------------------------------

TASK_PROFILE_ALIASES: dict[str, str] = {
    # Legacy classifier labels (router.classify_task)
    "chat": "research",
    "code": "coding",
    "deep": "research",
    "review": "code-review",
    # Common synonyms
    "security-review": "security",
    "frontend": "ui-ux",
    "ui": "ui-ux",
    "ux": "ui-ux",
    "test": "testing",
    "tests": "testing",
    "documentation": "docs",
    "creative": "uncensored-creative",
    "uncensored": "uncensored-creative",
}

DEFAULT_TASK_PROFILE = "coding"


def _clean_task(task: Any) -> str:
    return str(task or "").strip().lower()


def normalize_task_profile(task: Any) -> str:
    """Resolve any task label to a known profile key (never raises)."""
    key = _clean_task(task)
    key = TASK_PROFILE_ALIASES.get(key, key)
    if key in TASK_ROUTING_PROFILES:
        return key
    return DEFAULT_TASK_PROFILE


def get_task_profile(task: Any) -> list[str]:
    """Ordered preferred free routes for a task type (empty-safe, never raises)."""
    key = normalize_task_profile(task)
    return list(TASK_ROUTING_PROFILES.get(key, TASK_ROUTING_PROFILES[DEFAULT_TASK_PROFILE]))


def get_builtin_free_profile(task: Any) -> list[str]:
    """Ordered built-in free fallback routes (FreeLLMAPI, OpenCode free, keyless)."""
    key = normalize_task_profile(task)
    bucket = BUILTIN_TASK_BUCKETS.get(key, "code")
    return list(BUILTIN_FREE_ROUTING_PROFILES.get(bucket, BUILTIN_FREE_ROUTING_PROFILES["code"]))


def get_combined_profile(task: Any) -> list[str]:
    """Preferred routes followed by the built-in free tail, de-duplicated in order."""
    out: list[str] = []
    for route in get_task_profile(task) + get_builtin_free_profile(task):
        if route not in out:
            out.append(route)
    return out


def split_route(route: Any) -> tuple[str, str] | None:
    """Split ``"engine:model"`` into its parts; ``None`` for malformed entries."""
    text = str(route or "").strip()
    engine, sep, model = text.partition(ROUTE_SEPARATOR)
    if not sep or not engine or not model:
        return None
    return engine.strip(), model.strip()


def routes_for_engine(task: Any, engine: str, *, include_builtin: bool = True) -> list[str]:
    """Ordered engine-native model ids for a task, skipping unavailable routes.

    This is the only function the router needs: it never raises, ignores
    malformed entries, and returns an empty list when the profile has nothing
    for the engine - so the existing engine ladder stays authoritative.
    """
    eng = str(engine or "").strip()
    if not eng:
        return []
    routes = get_combined_profile(task) if include_builtin else get_task_profile(task)
    out: list[str] = []
    for route in routes:
        parts = split_route(route)
        if parts is None:
            continue
        route_engine, model = parts
        if route_engine == eng and model not in out:
            out.append(model)
    return out


def describe_profiles() -> dict[str, Any]:
    """Serializable summary for `hxg catalog` / MCP discovery."""
    return {
        "strategy": "best_of_the_best_free_only",
        "default_task": DEFAULT_TASK_PROFILE,
        "aliases": dict(TASK_PROFILE_ALIASES),
        "preferred_profiles": {k: list(v) for k, v in TASK_ROUTING_PROFILES.items()},
        "builtin_free_profiles": {k: list(v) for k, v in BUILTIN_FREE_ROUTING_PROFILES.items()},
        "builtin_buckets": dict(BUILTIN_TASK_BUCKETS),
    }
