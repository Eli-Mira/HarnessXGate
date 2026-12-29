#!/usr/bin/env python3
"""Task classification, model ladders, and Tier-1 Brain profile definitions (stdlib only)."""

from __future__ import annotations

import os
import re
from typing import Any

from harnessxgate.routing_profiles import describe_profiles

OPENCODE_STRONG_MODELS: list[str] = [
    "opencode/big-pickle",
    "opencode/deepseek-v4.1-flash-free",
    "opencode/nemotron-3.5-super-vl-free",
]

OPENCODE_FREE_MODELS: list[str] = [
    "opencode/deepseek-v4.1-flash-free",
    "opencode/flint-v1.1-free",
    "opencode/hy4-flash-free",
    "opencode/iceman-free",
    "opencode/mimo-v2.6-flash-free",
    "opencode/muse-ember-1.1-free",
    "opencode/nemotron-3.5-lightning-free",
    "opencode/nemotron-3.5-super-vl-free",
    "opencode/subq-savant-1.4-free",
    "opencode/tidepool-alpha-free",
]

OPENCODE_TASK_CURATED_LADDERS: dict[str, list[str]] = {
    "quick": [
        "opencode/hy4-flash-free",
        "opencode/nemotron-3.5-lightning-free",
        "opencode/mimo-v2.6-flash-free",
        "opencode/flint-v1.1-free",
        "opencode/tidepool-alpha-free",
    ],
    "code": [
        "opencode/big-pickle",
        "opencode/deepseek-v4.1-flash-free",
        "opencode/hy4-flash-free",
        "opencode/iceman-free",
        "opencode/mimo-v2.6-flash-free",
        "opencode/nemotron-3.5-super-vl-free",
        "opencode/muse-ember-1.1-free",
    ],
    "deep": [
        "opencode/deepseek-v4.1-flash-free",
        "opencode/nemotron-3.5-super-vl-free",
        "opencode/big-pickle",
        "opencode/subq-savant-1.4-free",
        "opencode/seaglass-alpha-free",
        "opencode/iceman-free",
    ],
    "review": [
        "opencode/deepseek-v4.1-flash-free",
        "opencode/big-pickle",
        "opencode/nemotron-3.5-super-vl-free",
        "opencode/subq-savant-1.4-free",
        "opencode/flint-v1.1-free",
    ],
}


def build_opencode_ladder(task: str) -> list[str]:
    """Curated order first, then strong models, then every free model — no free model is ever dropped."""
    ladder = list(OPENCODE_TASK_CURATED_LADDERS.get(task, OPENCODE_TASK_CURATED_LADDERS["code"]))
    seen = set(ladder)
    for model in OPENCODE_STRONG_MODELS + OPENCODE_FREE_MODELS:
        if model not in seen:
            ladder.append(model)
            seen.add(model)
    return ladder


OPENCODE_TASK_LADDERS: dict[str, list[str]] = {
    task: build_opencode_ladder(task) for task in OPENCODE_TASK_CURATED_LADDERS
}

COPILOT_MODEL_FALLBACKS: list[str | None] = [None, "mai-code-2-flash", "gpt-6-luna"]

DEEPAI_TASK_LADDERS: dict[str, list[str]] = {
    "quick": ["glm-5.3-flash", "deepseek-v4.1-flash", "mimo-2.6-flash", "qwen-3.8-flash", "minimax-m3.1-flash", "muse-ember"],
    "code": ["glm-5.3-flash", "deepseek-v4.1-flash", "qwen-3.8-flash", "mimo-2.6-pro", "minimax-m3.1-flash", "gpt-6-luna"],
    "deep": ["deepseek-v4.1-flash", "glm-5.3-flash", "claude-haiku-5-5", "mimo-2.6-pro", "inkling-2-mini", "glyph-cluster"],
    "review": ["deepseek-v4.1-flash", "claude-haiku-5-5", "gpt-6-luna", "mimo-2.6-pro", "glm-5.3-flash"],
}

FREELLMAPI_TASK_LADDERS: dict[str, list[str]] = {
    "quick": [
        "auto:vex-turbo",
        "auto:smartnfast",
        "mistral-code",
        "laguna-xs-2.1",
        "agnes-3.0-flash",
        "auto:best-free-pool",
        "auto",
    ],
    "code": [
        "auto:vex-code-elite",
        "auto:best-free-pool",
        "qwen3.8-flash-next",
        "deepseek-v4-flash",
        "mistral-code",
        "laguna-xs-2.1",
    ],
    "deep": [
        "auto:vex-code-elite",
        "nemotron-3-ultra-550b",
        "qwen3.5-397b",
        "deepseek-v4-flash",
        "nemotron-3.5-super-vl",
        "auto:best-free-pool",
    ],
    "review": [
        "auto:vex-code-elite",
        "nemotron-3-ultra-550b",
        "qwen3.8-flash-next",
        "qwen3.5-397b",
        "deepseek-v4-flash",
        "auto:best-free-pool",
    ],
}

FREELLMAPI_TASK_MODELS: dict[str, str] = {
    "quick": "auto:smartnfast",
    "code": "auto:vex-code-elite",
    "deep": "auto:vex-code-elite",
    "review": "auto:vex-code-elite",
}

DEFAULT_BRAIN_PROFILES: dict[str, dict[str, Any]] = {
    "neon": {
        "family": "gemini",
        "role": "planner_architect",
        "engine": "auto",
        "model": None,
        "task": "deep",
        "description": "Primary Planner / Architect (host Gemini 4 Neon or headless deep ladder)",
    },
    "sonnet_med": {
        "family": "claude",
        "role": "advisor_reviewer",
        "engine": "copilot",
        "model": "claude-sonnet-4.5",
        "task": "review",
        "description": "Cross-family Advisor / Tier-1 Reviewer (Claude Sonnet Medium via host or Copilot/API)",
    },
}

_REVIEW_RE = re.compile(
    r"\b(code review|pr review|review this|review the|audit|security audit|find bugs|vulnerabilit|regression|rls check|critique|diff review)\b",
    re.IGNORECASE,
)
_DEEP_RE = re.compile(
    r"\b(architect|architecture|system design|trade-?off|root cause|rfc|migration plan|refactor plan|deep dive|benchmark analysis|postmortem|invariants|multi-step plan|prove)\b",
    re.IGNORECASE,
)
_CODE_RE = re.compile(
    r"(```|\.(ts|tsx|js|jsx|py|sql|css|html|json|yaml|yml|rs|go|cs|java|cpp|sh|ps1)\b|"
    r"\b(function|class|component|typescript|javascript|python|react|supabase|sql|vitest|pytest|regex|endpoint|handler|hook|refactor|implement|fix|debug|bug|error|exception|traceback|stack trace|unit test|type guard|interface|schema|query|script)\b)",
    re.IGNORECASE,
)
_QUICK_HINT_RE = re.compile(
    r"\b(reply with only|tldr|tl;dr|one line|one-liner|in one sentence|briefly|quick question|what is|define|ping|pong|translate)\b",
    re.IGNORECASE,
)


def classify_task(prompt: str, *, agentic: bool = False) -> str:
    """Automatically choose quick / code / deep / review from prompt complexity & intent."""
    text = prompt.strip()
    if _REVIEW_RE.search(text):
        return "review"
    if _DEEP_RE.search(text) or len(text) >= 1400:
        return "deep"
    if agentic or _CODE_RE.search(text):
        return "code"
    if len(text) <= 280 or _QUICK_HINT_RE.search(text):
        return "quick"
    return "code"


def is_rate_limit_error(err_str: str) -> bool:
    """Return True when an error string indicates provider rate-limiting or quota exhaustion."""
    low = err_str.lower()
    return any(tok in low for tok in ("429", "rate limit", "too many requests", "quota", "capacity"))


def get_task_routing_profiles() -> dict[str, Any]:
    """Return the data-driven, free-only task routing profiles (preferred + built-in free tail)."""
    return describe_profiles()


def env_number(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default
