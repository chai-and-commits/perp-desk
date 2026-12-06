"""Resolve an LLM for an agent role from config/models.yaml (spec C2: models are config, not code).

    from desk.llm.client import for_role
    llm = for_role("bull")                 # active profile (operator setting / DESK_MODEL_PROFILE)
    llm = for_role("copilot", "paid")      # explicit profile

Role entry keys: provider (groq | openrouter | anthropic | openai_compat | fake), model, and optionally
base_url + api_key_env (openai_compat), effort (anthropic). A role without an override uses `default`.
DESK_LLM_FAKE=1 forces FakeLLM everywhere (tests / CI / evals without keys).
"""
from __future__ import annotations

import os
from typing import Any

from desk.llm.base import LLM, BudgetExceeded, LLMResult, ToolCall, ToolSpec
from desk.llm.budget import Budget, budget_for_profile
from desk.llm.providers import (
    AnthropicLLM,
    FakeLLM,
    GroqLLM,
    LLMUnavailable,
    OpenAICompatLLM,
    StructuredOutputError,
    cost_usd,
)

__all__ = [
    "LLM",
    "Budget",
    "BudgetExceeded",
    "FakeLLM",
    "LLMResult",
    "LLMUnavailable",
    "StructuredOutputError",
    "ToolCall",
    "ToolSpec",
    "budget_for_profile",
    "cost_usd",
    "for_role",
    "role_config",
]

PROVIDERS = ("groq", "openrouter", "anthropic", "openai_compat", "fake")
OPENROUTER_URL = "https://openrouter.ai/api/v1"


def fake_forced() -> bool:
    return os.environ.get("DESK_LLM_FAKE", "").strip().lower() in ("1", "true", "yes")


def _models(models: dict | None) -> dict:
    if models is not None:
        return models
    from desk import settings
    return settings.models_yaml()


def role_config(role: str, profile: str | None = None, models: dict | None = None) -> dict[str, Any]:
    """The resolved {provider, model, ...} entry for a role (role override, else profile default)."""
    cfg = _models(models)
    if profile is None:
        from desk.settings import active_model_profile
        profile = active_model_profile()
    profiles = cfg.get("profiles", {})
    if profile not in profiles:
        raise KeyError(f"unknown model profile {profile!r}; known: {sorted(profiles)}")
    p = profiles[profile]
    entry = dict((p.get("roles") or {}).get(role) or p["default"])
    entry["profile"] = profile
    if entry.get("provider") not in PROVIDERS:
        raise ValueError(f"profile {profile!r} role {role!r}: unsupported provider {entry.get('provider')!r}")
    return entry


def _secret(name: str) -> str | None:
    from desk.settings import env
    val = getattr(env(), name, None)
    return val.get_secret_value() if val is not None else None


def for_role(role: str, profile: str | None = None, models: dict | None = None) -> LLM:
    cfg = _models(models)
    entry = role_config(role, profile, cfg)
    pricing = cfg.get("pricing") or {}
    provider, model = entry["provider"], entry["model"]
    if fake_forced() or provider == "fake":
        return FakeLLM(model=model, pricing=pricing)
    if provider == "groq":
        return GroqLLM(model, api_key=_secret("groq_api_key"), pricing=pricing)
    if provider == "openrouter":
        return OpenAICompatLLM(model, base_url=entry.get("base_url") or OPENROUTER_URL,
                               api_key=_secret("openrouter_api_key"), pricing=pricing, provider="openrouter",
                               extra_body=entry.get("extra_body"), min_max_tokens=entry.get("min_max_tokens"))
    if provider == "anthropic":
        return AnthropicLLM(model, api_key=_secret("anthropic_api_key"), pricing=pricing,
                            effort=entry.get("effort"))
    # openai_compat: Ollama / OpenRouter / vLLM ... local servers usually ignore the key
    base_url = entry.get("base_url")
    if not base_url:
        raise ValueError(f"role {role!r}: openai_compat needs base_url in models.yaml")
    key_env = entry.get("api_key_env")
    api_key = (os.environ.get(key_env) if key_env else None) or "not-needed"
    return OpenAICompatLLM(model, base_url=base_url, api_key=api_key, pricing=pricing)
