"""LLM providers implementing desk.llm.base.LLM: Groq, Anthropic, any OpenAI-compatible endpoint, Fake.

Messages are always OpenAI-format dicts:
    {"role": "system"|"user"|"assistant", "content": str}
    {"role": "assistant", "content": str|None, "tool_calls": [{"id", "type": "function",
        "function": {"name", "arguments": json-str}}]}
    {"role": "tool", "tool_call_id": str, "content": str}
Providers translate as needed. API keys are passed straight into the SDK client and never stored on
the provider object, logged, or shown in repr.
"""
from __future__ import annotations

import json
import random
import time
from collections.abc import Callable, Iterator
from typing import Any

from pydantic import BaseModel, ValidationError

from desk.llm import jsonrepair
from desk.llm.base import TRUNCATED_STOP_REASONS, LLMResult, T, ToolCall, ToolSpec

TIMEOUT_S = 60.0
MAX_CALL_RETRIES = 3          # transport-level retries on 429 / 5xx / connection errors
MAX_BACKOFF_S = 30.0
STRUCTURED_MAX_TOKENS = 2000
STRUCTURED_MAX_TOKENS_RETRY = 4000  # after a reply was cut off at the limit


class LLMUnavailable(Exception):
    """Provider unreachable, rate-limited past retries, misconfigured (no key) or auth rejected."""


class StructuredOutputError(Exception):
    """Model output never validated against the schema after all re-prompts."""

    def __init__(self, message: str, raw: str, errors: str = "", result: LLMResult | None = None):
        super().__init__(message)
        self.raw = raw
        self.errors = errors
        self.result = result


Pricing = dict[str, dict[str, float]]


def cost_usd(provider: str, model: str, tokens_in: int, tokens_out: int, pricing: Pricing | None) -> float:
    """USD cost from models.yaml pricing (USD per 1M tokens). Unknown model -> 0."""
    p = (pricing or {}).get(f"{provider}/{model}")
    if not p:
        return 0.0
    return (tokens_in * float(p.get("input", 0.0)) + tokens_out * float(p.get("output", 0.0))) / 1_000_000


def _status_of(exc: Exception) -> int | None:
    code = getattr(exc, "status_code", None)
    return code if isinstance(code, int) else None


def _is_connection_error(exc: Exception) -> bool:
    import anthropic
    import openai
    return isinstance(exc, (openai.APIConnectionError, anthropic.APIConnectionError, TimeoutError,
                            ConnectionError))


def _retry_after(exc: Exception) -> float | None:
    resp = getattr(exc, "response", None)
    headers = getattr(resp, "headers", None)
    if not headers:
        return None
    val = headers.get("retry-after")
    try:
        return float(val) if val is not None else None
    except ValueError:
        return None


def _log():
    from desk.log import get_logger
    return get_logger("desk.llm")


def _approx_tokens(text: str) -> int:
    return max(1, len(text) // 4) if text else 0


def schema_prompt(schema: type[BaseModel]) -> str:
    return (
        "Respond with a single JSON object only: no prose, no markdown, no code fences. "
        "It must validate against this JSON schema:\n"
        + json.dumps(schema.model_json_schema(), separators=(",", ":"))
    )


def _with_system(messages: list[dict], extra: str) -> list[dict]:
    msgs = [dict(m) for m in messages]
    if msgs and msgs[0].get("role") == "system":
        msgs[0]["content"] = f"{msgs[0].get('content') or ''}\n\n{extra}".strip()
    else:
        msgs.insert(0, {"role": "system", "content": extra})
    return msgs


class BaseLLM:
    """Shared retry, structured-output and repr logic. Subclasses implement _call and _stream."""

    provider: str = ""
    model: str = ""

    def __init__(self, model: str, pricing: Pricing | None = None, max_call_retries: int = MAX_CALL_RETRIES,
                 sleep: Callable[[float], None] = time.sleep):
        self.model = model
        self.pricing = pricing or {}
        self.max_call_retries = max_call_retries
        self._sleep = sleep

    def __repr__(self) -> str:
        return f"{type(self).__name__}(provider={self.provider!r}, model={self.model!r})"

    __str__ = __repr__

    # -- subclass hooks -------------------------------------------------------------------------
    def _call(self, messages: list[dict], tools: list[ToolSpec] | None, max_tokens: int,
              temperature: float, json_mode: bool) -> LLMResult:
        raise NotImplementedError

    def _stream(self, messages: list[dict], tools: list[ToolSpec] | None, max_tokens: int,
                temperature: float) -> Iterator[str | LLMResult]:
        raise NotImplementedError

    # -- helpers --------------------------------------------------------------------------------
    def _finish(self, text: str, tool_calls: list[ToolCall], tin: int, tout: int, started: float,
                stop_reason: str | None = None) -> LLMResult:
        return LLMResult(
            text=text or "", tool_calls=tool_calls, tokens_in=tin, tokens_out=tout,
            cost_usd=cost_usd(self.provider, self.model, tin, tout, self.pricing),
            latency_ms=int((time.monotonic() - started) * 1000), provider=self.provider, model=self.model,
            stop_reason=stop_reason or "")

    def _with_retries(self, fn: Callable[[], Any]) -> Any:
        last: Exception | None = None
        for attempt in range(self.max_call_retries + 1):
            try:
                return fn()
            except LLMUnavailable:
                raise
            except Exception as exc:
                status = _status_of(exc)
                if status in (401, 403):
                    raise LLMUnavailable(f"{self.provider}: authentication rejected ({status})") from exc
                retryable = status == 429 or (status is not None and status >= 500) or _is_connection_error(exc)
                if not retryable:
                    raise
                last = exc
                if attempt >= self.max_call_retries:
                    break
                delay = _retry_after(exc)
                if delay is None:
                    delay = min(MAX_BACKOFF_S, 2 ** attempt) + random.uniform(0, 0.25)
                delay = min(delay, MAX_BACKOFF_S)
                try:
                    _log().warning("llm.retry", provider=self.provider, model=self.model, status=status,
                                   attempt=attempt + 1, delay_s=round(delay, 2), error=type(exc).__name__)
                except Exception:  # noqa: BLE001, S110 - logging must never break a call
                    pass
                self._sleep(delay)
        raise LLMUnavailable(
            f"{self.provider}/{self.model} unavailable after {self.max_call_retries + 1} attempts: "
            f"{type(last).__name__} (status={_status_of(last) if last else None})") from last

    # -- LLM protocol ---------------------------------------------------------------------------
    def complete(self, messages: list[dict], tools: list[ToolSpec] | None = None,
                 max_tokens: int = 1500, temperature: float = 0.2) -> LLMResult:
        return self._with_retries(lambda: self._call(messages, tools, max_tokens, temperature, False))

    def structured(self, messages: list[dict], schema: type[T], max_retries: int = 2) -> tuple[T, LLMResult]:
        msgs = _with_system(messages, schema_prompt(schema))
        json_schema = schema.model_json_schema()
        total = LLMResult(text="", provider=self.provider, model=self.model, attempts=0)
        raw, errors = "", ""
        max_tokens = STRUCTURED_MAX_TOKENS
        for _ in range(max_retries + 1):
            res = self._with_retries(lambda m=msgs, mt=max_tokens: self._call(m, None, mt, 0.0, True))
            total.attempts += 1
            total.tokens_in += res.tokens_in
            total.tokens_out += res.tokens_out
            total.cost_usd += res.cost_usd
            total.latency_ms += res.latency_ms
            total.text = raw = res.text
            total.stop_reason = res.stop_reason
            if res.stop_reason in TRUNCATED_STOP_REASONS:
                # cut off at the token limit: never parse a half-written object (a value like 40 may read as 4)
                max_tokens = STRUCTURED_MAX_TOKENS_RETRY
                errors = ("Your reply was cut off at the length limit. Reply again with only the complete JSON "
                          "object, and keep string fields short.")
                msgs = msgs + [{"role": "assistant", "content": raw}, {"role": "user", "content": errors}]
                continue
            try:
                data = jsonrepair.loads(raw, close_truncated=False)
                if isinstance(data, dict):
                    data = jsonrepair.coerce_numbers(data, json_schema)
                obj = schema.model_validate(data)
                return obj, total
            except jsonrepair.JSONRepairError as e:
                errors = f"Your reply was not valid JSON ({e}). Reply with only the JSON object."
            except ValidationError as e:
                details = "; ".join(
                    f"{'.'.join(str(p) for p in err['loc']) or '<root>'}: {err['msg']}" for err in e.errors())
                errors = f"Your JSON failed validation: {details}. Fix these fields and reply with only the JSON."
            msgs = msgs + [{"role": "assistant", "content": raw}, {"role": "user", "content": errors}]
        raise StructuredOutputError(
            f"{self.provider}/{self.model}: no valid {schema.__name__} after {total.attempts} attempts",
            raw=raw, errors=errors, result=total)

    def stream(self, messages: list[dict], tools: list[ToolSpec] | None = None,
               max_tokens: int = 1500, temperature: float = 0.2) -> Iterator[str | LLMResult]:
        """Yields text deltas, then one final LLMResult. Retries only before the first delta."""
        gen = self._with_retries(lambda: _primed(self._stream(messages, tools, max_tokens, temperature)))
        yield from gen


def _primed(gen: Iterator[str | LLMResult]) -> Iterator[str | LLMResult]:
    """Pull the first item eagerly so connection errors surface inside the retry wrapper."""
    try:
        first = next(gen)
    except StopIteration:
        return iter(())

    def chain():
        yield first
        yield from gen
    return chain()


# ---------------------------------------------------------------------------------------------
# OpenAI-compatible (Groq, Ollama, OpenRouter, ...)
# ---------------------------------------------------------------------------------------------
def _openai_tools(tools: list[ToolSpec] | None) -> list[dict] | None:
    if not tools:
        return None
    return [{"type": "function", "function": {"name": t.name, "description": t.description,
                                              "parameters": t.parameters}} for t in tools]


def _parse_args(raw: str | dict | None) -> dict:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        val = jsonrepair.loads(raw)
        return val if isinstance(val, dict) else {"value": val}
    except jsonrepair.JSONRepairError:
        return {"_raw": raw}


class OpenAICompatLLM(BaseLLM):
    provider = "openai_compat"
    supports_json_mode = True

    def __init__(self, model: str, base_url: str, api_key: str | None = None, pricing: Pricing | None = None,
                 client: Any = None, provider: str | None = None, extra_body: dict | None = None,
                 min_max_tokens: int | None = None, **kw):
        super().__init__(model, pricing, **kw)
        if provider:
            self.provider = provider
        # extra_body: provider-specific request fields from models.yaml, e.g. OpenRouter's
        # {"reasoning": {"effort": "low"}}. min_max_tokens: floor for max_tokens, for models whose hidden
        # reasoning counts against the output limit.
        self.extra_body = extra_body or None
        self.min_max_tokens = min_max_tokens
        self.base_url = base_url
        self._missing_key = client is None and not api_key
        if client is None and api_key:
            import openai
            client = openai.OpenAI(base_url=base_url, api_key=api_key, timeout=TIMEOUT_S, max_retries=0)
        self._client = client

    def _require_client(self):
        if self._client is None:
            raise LLMUnavailable(f"{self.provider}: no API key configured")
        return self._client

    def _kwargs(self, messages, tools, max_tokens, temperature) -> dict:
        if self.min_max_tokens:
            max_tokens = max(max_tokens, self.min_max_tokens)
        kw: dict[str, Any] = {"model": self.model, "messages": messages, "max_tokens": max_tokens,
                              "temperature": temperature}
        if self.extra_body:
            kw["extra_body"] = self.extra_body
        if tools:
            kw["tools"] = _openai_tools(tools)
        return kw

    def _call(self, messages, tools, max_tokens, temperature, json_mode) -> LLMResult:
        client = self._require_client()
        started = time.monotonic()
        kw = self._kwargs(messages, tools, max_tokens, temperature)
        if json_mode and self.supports_json_mode:
            try:
                resp = client.chat.completions.create(**kw, response_format={"type": "json_object"})
            except Exception as exc:
                if _status_of(exc) != 400:
                    raise
                # model/endpoint without JSON mode (or json_validate_failed): fall back to plain text
                resp = client.chat.completions.create(**kw)
        else:
            resp = client.chat.completions.create(**kw)
        choice = resp.choices[0].message
        finish = getattr(resp.choices[0], "finish_reason", None)
        calls = [ToolCall(id=tc.id, name=tc.function.name, arguments=_parse_args(tc.function.arguments))
                 for tc in (choice.tool_calls or [])]
        usage = getattr(resp, "usage", None)
        text = choice.content or ""
        tin = getattr(usage, "prompt_tokens", None) or _approx_tokens(json.dumps(messages))
        tout = getattr(usage, "completion_tokens", None) or _approx_tokens(text)
        return self._finish(text, calls, tin, tout, started, finish if isinstance(finish, str) else None)

    def _stream(self, messages, tools, max_tokens, temperature):
        client = self._require_client()
        started = time.monotonic()
        kw = self._kwargs(messages, tools, max_tokens, temperature)
        stream = client.chat.completions.create(**kw, stream=True, stream_options={"include_usage": True})
        parts: list[str] = []
        acc: dict[int, dict[str, str]] = {}
        tin = tout = 0
        for chunk in stream:
            usage = getattr(chunk, "usage", None) or getattr(getattr(chunk, "x_groq", None), "usage", None)
            if usage:
                tin = getattr(usage, "prompt_tokens", 0) or tin
                tout = getattr(usage, "completion_tokens", 0) or tout
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if getattr(delta, "content", None):
                parts.append(delta.content)
                yield delta.content
            for tc in getattr(delta, "tool_calls", None) or []:
                slot = acc.setdefault(tc.index, {"id": "", "name": "", "args": ""})
                if tc.id:
                    slot["id"] = tc.id
                if tc.function and tc.function.name:
                    slot["name"] = tc.function.name
                if tc.function and tc.function.arguments:
                    slot["args"] += tc.function.arguments
        text = "".join(parts)
        calls = [ToolCall(id=s["id"], name=s["name"], arguments=_parse_args(s["args"]))
                 for _, s in sorted(acc.items())]
        yield self._finish(text, calls, tin or _approx_tokens(json.dumps(messages)),
                           tout or _approx_tokens(text), started)


class GroqLLM(OpenAICompatLLM):
    provider = "groq"
    BASE_URL = "https://api.groq.com/openai/v1"

    def __init__(self, model: str, api_key: str | None = None, pricing: Pricing | None = None,
                 client: Any = None, **kw):
        super().__init__(model, self.BASE_URL, api_key=api_key, pricing=pricing, client=client, **kw)


# ---------------------------------------------------------------------------------------------
# Anthropic (Messages API)
# ---------------------------------------------------------------------------------------------
def to_anthropic(messages: list[dict]) -> tuple[str, list[dict]]:
    """OpenAI-format messages -> (system, anthropic messages). Merges consecutive same-role turns."""
    system_parts: list[str] = []
    out: list[dict] = []

    def push(role: str, blocks: list[dict]):
        if out and out[-1]["role"] == role:
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": role, "content": list(blocks)})

    for m in messages:
        role = m.get("role")
        content = m.get("content")
        if role == "system":
            if content:
                system_parts.append(str(content))
            continue
        if role == "tool":
            push("user", [{"type": "tool_result", "tool_use_id": m.get("tool_call_id", ""),
                           "content": content if isinstance(content, str) else json.dumps(content)}])
            continue
        blocks: list[dict] = []
        if isinstance(content, list):
            blocks.extend(content)
        elif content:
            blocks.append({"type": "text", "text": str(content)})
        if role == "assistant":
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function", {})
                blocks.append({"type": "tool_use", "id": tc.get("id", ""), "name": fn.get("name", ""),
                               "input": _parse_args(fn.get("arguments"))})
        if blocks:
            push("assistant" if role == "assistant" else "user", blocks)
    return "\n\n".join(system_parts), out


class AnthropicLLM(BaseLLM):
    """Claude via the Messages API.

    No `temperature` is sent: current Claude models (Sonnet 5.5, Opus 5.5) reject non-default sampling
    params. Thinking is left at the model default (adaptive); `effort` can be set per role in models.yaml.
    """

    provider = "anthropic"

    def __init__(self, model: str, api_key: str | None = None, pricing: Pricing | None = None,
                 client: Any = None, effort: str | None = None, **kw):
        super().__init__(model, pricing, **kw)
        self.effort = effort
        if client is None and api_key:
            import anthropic
            client = anthropic.Anthropic(api_key=api_key, timeout=TIMEOUT_S, max_retries=0)
        self._client = client

    def _require_client(self):
        if self._client is None:
            raise LLMUnavailable("anthropic: no API key configured")
        return self._client

    def _kwargs(self, messages, tools, max_tokens) -> dict:
        system, msgs = to_anthropic(messages)
        kw: dict[str, Any] = {"model": self.model, "max_tokens": max_tokens, "messages": msgs}
        if system:
            kw["system"] = system
        if tools:
            kw["tools"] = [{"name": t.name, "description": t.description, "input_schema": t.parameters}
                           for t in tools]
        if self.effort:
            kw["output_config"] = {"effort": self.effort}
        return kw

    def _from_message(self, msg, started: float) -> LLMResult:
        texts, calls = [], []
        for block in msg.content:
            btype = getattr(block, "type", None)
            if btype == "text":
                texts.append(block.text)
            elif btype == "tool_use":
                calls.append(ToolCall(id=block.id, name=block.name, arguments=dict(block.input or {})))
        u = msg.usage
        tin = (u.input_tokens or 0) + (getattr(u, "cache_creation_input_tokens", 0) or 0) + (
            getattr(u, "cache_read_input_tokens", 0) or 0)
        stop = getattr(msg, "stop_reason", None)
        return self._finish("".join(texts), calls, tin, u.output_tokens or 0, started,
                            stop if isinstance(stop, str) else None)

    def _call(self, messages, tools, max_tokens, temperature, json_mode) -> LLMResult:
        client = self._require_client()
        started = time.monotonic()
        # json_mode: the schema instruction is already in the system prompt (no prefill on current models)
        msg = client.messages.create(**self._kwargs(messages, tools, max_tokens))
        return self._from_message(msg, started)

    def _stream(self, messages, tools, max_tokens, temperature):
        client = self._require_client()
        started = time.monotonic()
        with client.messages.stream(**self._kwargs(messages, tools, max_tokens)) as s:
            yield from s.text_stream
            final = s.get_final_message()
        yield self._from_message(final, started)


# ---------------------------------------------------------------------------------------------
# Fake (tests, evals, CI)
# ---------------------------------------------------------------------------------------------
Script = list[str | LLMResult] | Callable[[list[dict], int], str | LLMResult]


def example_from_schema(schema: dict, root: dict | None = None) -> Any:
    """Minimal instance of a JSON schema (defaults, first enum value, zeros). Used by FakeLLM."""
    root = root or schema
    if "$ref" in schema:
        return example_from_schema(root.get("$defs", {}).get(schema["$ref"].split("/")[-1], {}), root)
    if "default" in schema:
        return schema["default"]
    if "const" in schema:
        return schema["const"]
    if schema.get("enum"):
        return schema["enum"][0]
    for key in ("anyOf", "oneOf", "allOf"):
        if schema.get(key):
            return example_from_schema(schema[key][0], root)
    t = schema.get("type")
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), "null")
    if t == "object" or "properties" in schema:
        req = set(schema.get("required", schema.get("properties", {}).keys()))
        return {k: example_from_schema(v, root) for k, v in schema.get("properties", {}).items() if k in req}
    if t == "array":
        n = schema.get("minItems", 0)
        return [example_from_schema(schema.get("items", {}), root) for _ in range(n)]
    if t in ("number", "integer"):
        lo = schema.get("minimum", schema.get("exclusiveMinimum", 0))
        return lo if t == "number" else int(lo)
    if t == "boolean":
        return False
    if t == "string":
        return "x" * schema.get("minLength", 0)
    return None


class FakeLLM(BaseLLM):
    """Deterministic scripted LLM. No network, no key.

    FakeLLM(["first reply", LLMResult(text="", tool_calls=[...]), ...])   # consumed in order
    FakeLLM(lambda messages, i: "...")                                     # computed per call
    With no script: complete() echoes, structured() returns a minimal valid instance of the schema.
    Every call's messages are recorded in `.calls`.
    """

    provider = "fake"

    def __init__(self, script: Script | None = None, model: str = "fake", pricing: Pricing | None = None,
                 provider: str = "fake", **kw):
        kw.setdefault("sleep", lambda _s: None)
        super().__init__(model, pricing, **kw)
        self.provider = provider
        self.script = script
        self.calls: list[list[dict]] = []
        self._schema: dict | None = None

    def _next(self, messages: list[dict]) -> str | LLMResult:
        i = len(self.calls)
        self.calls.append(messages)
        if callable(self.script):
            return self.script(messages, i)
        if self.script:
            return self.script[min(i, len(self.script) - 1)]
        if self._schema is not None:
            return json.dumps(example_from_schema(self._schema))
        last = next((m.get("content") for m in reversed(messages) if m.get("role") == "user"), "")
        return f"[fake] {last}"[:500]

    def _result(self, item: str | LLMResult, messages: list[dict], started: float) -> LLMResult:
        if isinstance(item, LLMResult):
            r = LLMResult(**item.__dict__)
            r.provider, r.model = self.provider, self.model
            if not r.tokens_in and not r.tokens_out:
                r.tokens_in, r.tokens_out = _approx_tokens(json.dumps(messages)), _approx_tokens(r.text)
            r.cost_usd = r.cost_usd or cost_usd(self.provider, self.model, r.tokens_in, r.tokens_out,
                                                self.pricing)
            return r
        return self._finish(str(item), [], _approx_tokens(json.dumps(messages)), _approx_tokens(str(item)),
                            started)

    def _call(self, messages, tools, max_tokens, temperature, json_mode) -> LLMResult:
        started = time.monotonic()
        item = self._next(messages)
        if isinstance(item, Exception):
            raise item
        return self._result(item, messages, started)

    def structured(self, messages, schema, max_retries=2):
        self._schema = schema.model_json_schema()
        try:
            return super().structured(messages, schema, max_retries)
        finally:
            self._schema = None

    def _stream(self, messages, tools, max_tokens, temperature):
        res = self._call(messages, tools, max_tokens, temperature, False)
        words = res.text.split(" ")
        for i, w in enumerate(words):
            yield w if i == len(words) - 1 else w + " "
        yield res
