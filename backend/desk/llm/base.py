"""LLM provider contract (shared by agents pipeline and chat copilot). Implementation: desk/llm/client.py."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]     # JSON schema


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class LLMResult:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    latency_ms: int = 0
    provider: str = ""
    model: str = ""
    attempts: int = 1
    stop_reason: str = ""          # provider's finish/stop reason ("length" / "max_tokens" = cut off)


TRUNCATED_STOP_REASONS = frozenset({"length", "max_tokens"})


class BudgetExceeded(Exception):
    """Raised when a per-run token or USD budget is reached; the run ends cleanly."""


class LLM(Protocol):
    provider: str
    model: str

    def complete(self, messages: list[dict], tools: list[ToolSpec] | None = None,
                 max_tokens: int = 1500, temperature: float = 0.2) -> LLMResult: ...

    def structured(self, messages: list[dict], schema: type[T], max_retries: int = 2) -> tuple[T, LLMResult]:
        """JSON-mode output validated against `schema`; on failure re-prompts with the validation error.
        Works for models with weak tool calling (no tool-calling required)."""
        ...

    def stream(self, messages: list[dict], tools: list[ToolSpec] | None = None): ...  # yields text deltas, then LLMResult
