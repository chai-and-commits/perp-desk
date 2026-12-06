import pytest

from desk.llm import client
from desk.llm.providers import AnthropicLLM, FakeLLM, GroqLLM, OpenAICompatLLM

MODELS = {
    "profiles": {
        "free": {
            "default": {"provider": "groq", "model": "llama-3.3-70b-versatile"},
            "roles": {"market_analyst": {"provider": "groq", "model": "llama-3.1-8b-instant"},
                      "copilot": {"provider": "openai_compat", "model": "qwen2.5",
                                  "base_url": "http://localhost:11434/v1"}},
            "budget_usd_per_run": 0.0, "budget_tokens_per_run": 120000,
        },
        "paid": {"default": {"provider": "anthropic", "model": "claude-sonnet-5-5"}, "roles": {},
                 "budget_usd_per_run": 0.5, "budget_tokens_per_run": 200000},
        "broken": {"default": {"provider": "nope", "model": "x"}},
    },
    "pricing": {"anthropic/claude-sonnet-5-5": {"input": 3.0, "output": 15.0}},
}


@pytest.fixture(autouse=True)
def _no_fake_env(monkeypatch):
    monkeypatch.delenv("DESK_LLM_FAKE", raising=False)


def test_free_role_override_and_default():
    a = client.for_role("market_analyst", "free", models=MODELS)
    b = client.for_role("bull", "free", models=MODELS)
    assert isinstance(a, GroqLLM) and a.model == "llama-3.1-8b-instant"
    assert isinstance(b, GroqLLM) and b.model == "llama-3.3-70b-versatile"


def test_paid_profile_uses_anthropic_with_pricing():
    llm = client.for_role("trader", "paid", models=MODELS)
    assert isinstance(llm, AnthropicLLM) and llm.model == "claude-sonnet-5-5"
    assert llm.pricing["anthropic/claude-sonnet-5-5"]["output"] == 15.0


def test_openai_compat_from_config():
    llm = client.for_role("copilot", "free", models=MODELS)
    assert isinstance(llm, OpenAICompatLLM) and llm.base_url == "http://localhost:11434/v1"


def test_active_profile_used_when_not_given(monkeypatch):
    import desk.settings
    monkeypatch.setattr(desk.settings, "active_model_profile", lambda: "paid")
    assert client.role_config("bull", models=MODELS)["provider"] == "anthropic"


def test_env_forces_fake(monkeypatch):
    monkeypatch.setenv("DESK_LLM_FAKE", "1")
    llm = client.for_role("trader", "paid", models=MODELS)
    assert isinstance(llm, FakeLLM) and llm.model == "claude-sonnet-5-5"
    assert llm.complete([{"role": "user", "content": "hi"}]).text.startswith("[fake]")


def test_unknown_profile_and_provider():
    with pytest.raises(KeyError):
        client.role_config("bull", "nope", models=MODELS)
    with pytest.raises(ValueError):
        client.role_config("bull", "broken", models=MODELS)


def test_real_models_yaml_resolves():
    for profile in ("free", "paid"):
        for role in ("market_analyst", "bull", "portfolio_manager", "copilot"):
            entry = client.role_config(role, profile)
            assert entry["provider"] in client.PROVIDERS and entry["model"]


def test_keys_not_in_repr(monkeypatch):
    from pydantic import SecretStr

    import desk.settings
    secret = "gsk_abcdefghijklmnop1234567890"
    monkeypatch.setattr(desk.settings, "env", lambda: desk.settings.Env(groq_api_key=SecretStr(secret)))
    llm = client.for_role("bull", "free", models=MODELS)
    assert llm._client is not None
    assert secret not in repr(llm) and secret not in repr(vars(llm))
