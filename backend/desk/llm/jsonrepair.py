"""Best-effort JSON repair for LLM output (free models often wrap or mangle JSON).

Pipeline (each step only runs if the previous text still does not parse):
  1. strip ``` / ```json code fences
  2. extract the first balanced {...} (or [...]) block, string-aware, ignoring prose around it
  3. convert single-quoted strings to double-quoted, quote bare keys, drop trailing commas,
     map Python literals (True/False/None) to JSON
Numeric strings are coerced against a JSON schema with `coerce_numbers` ("1,234.5" -> 1234.5).
"""
from __future__ import annotations

import json
import re
from typing import Any

_FENCE_RE = re.compile(r"```(?:json|JSON)?\s*\n?(.*?)```", re.DOTALL)
_BARE_KEY_RE = re.compile(r'([{,]\s*)([A-Za-z_][A-Za-z0-9_\-]*)(\s*:)')
_TRAILING_COMMA_RE = re.compile(r",(\s*[}\]])")
_PY_LITERALS = {"True": "true", "False": "false", "None": "null"}
_NUM_RE = re.compile(r"^[+-]?\d+(\.\d+)?([eE][+-]?\d+)?$")


class JSONRepairError(ValueError):
    """No JSON object could be recovered from the text."""


def strip_fences(text: str) -> str:
    m = _FENCE_RE.search(text)
    return m.group(1).strip() if m else text.strip()


def extract_balanced(text: str, close_truncated: bool = True) -> str | None:
    """Return the first balanced {...} or [...] block (whichever opens first), honouring strings.

    With close_truncated=False an unbalanced (cut-off) block returns None instead of being closed: a value
    cut mid-number ("notional_usd": 4 of 40) would otherwise parse as a valid, wrong number."""
    starts = [i for i in (text.find("{"), text.find("[")) if i != -1]
    if not starts:
        return None
    start = min(starts)
    stack: list[str] = []
    quote: str | None = None
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if quote:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == quote:
                quote = None
            continue
        if ch in "\"'":
            # a single quote is only a string delimiter where a value/key can start
            if ch == "'" and not _single_quote_opens(text, i):
                continue
            quote = ch
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]":
            if not stack or stack[-1] != ch:
                return None
            stack.pop()
            if not stack:
                return text[start:i + 1]
    # unbalanced (truncated output): close what is open as a last resort
    if close_truncated and stack and quote is None:
        return text[start:] + "".join(reversed(stack))
    return None


def _looks_truncated(text: str) -> bool:
    return extract_balanced(text, close_truncated=False) is None and extract_balanced(text) is not None


def _single_quote_opens(text: str, i: int) -> bool:
    j = i - 1
    while j >= 0 and text[j].isspace():
        j -= 1
    return j < 0 or text[j] in "{[,:"


def _single_to_double(text: str) -> str:
    out: list[str] = []
    quote: str | None = None
    escape = False
    for i, ch in enumerate(text):
        if quote:
            if escape:
                escape = False
                if quote == "'" and ch == "'":
                    out[-1] = "'"  # \' -> '
                    continue
                out.append(ch)
                continue
            if ch == "\\":
                escape = True
                out.append(ch)
                continue
            if ch == quote:
                quote = None
                out.append('"')
                continue
            if quote == "'" and ch == '"':
                out.append('\\"')
                continue
            out.append(ch)
            continue
        if ch == '"':
            quote = '"'
            out.append(ch)
        elif ch == "'" and _single_quote_opens(text, i):
            quote = "'"
            out.append('"')
        else:
            out.append(ch)
    return "".join(out)


def _fix_outside_strings(text: str, fn) -> str:
    """Apply `fn` to the parts of `text` that are not inside double-quoted strings."""
    parts = re.split(r'("(?:\\.|[^"\\])*")', text)
    return "".join(p if i % 2 else fn(p) for i, p in enumerate(parts))


def _fix_tokens(seg: str) -> str:
    seg = _BARE_KEY_RE.sub(lambda m: f'{m.group(1)}"{m.group(2)}"{m.group(3)}', seg)
    seg = _TRAILING_COMMA_RE.sub(r"\1", seg)
    return re.sub(r"\b(True|False|None)\b", lambda m: _PY_LITERALS[m.group(1)], seg)


def repair_text(text: str, close_truncated: bool = True) -> str:
    candidate = strip_fences(text)
    block = extract_balanced(candidate, close_truncated)
    if block is not None:
        candidate = block
    candidate = _single_to_double(candidate)
    # bare-key regex needs the previous fix to see '{' / ',' boundaries; run twice for nested keys
    for _ in range(2):
        candidate = _fix_outside_strings(candidate, _fix_tokens)
    return candidate


def loads(text: str, close_truncated: bool = True) -> Any:
    """Parse JSON from messy LLM text. Raises JSONRepairError.

    close_truncated=False refuses to close brackets of cut-off output (use it where values drive actions)."""
    if text is None:
        raise JSONRepairError("empty response")
    for attempt in (text.strip(), strip_fences(text)):
        try:
            return json.loads(attempt)
        except (json.JSONDecodeError, TypeError):
            pass
    block = extract_balanced(strip_fences(text), close_truncated)
    if block is not None:
        try:
            return json.loads(block)
        except json.JSONDecodeError:
            pass
    elif not close_truncated and _looks_truncated(strip_fences(text)):
        raise JSONRepairError("output looks cut off (unbalanced brackets)")
    fixed = repair_text(text, close_truncated)
    try:
        return json.loads(fixed)
    except json.JSONDecodeError as e:
        raise JSONRepairError(f"could not parse JSON: {e.msg} at pos {e.pos}") from e


def _to_number(v: str, integer: bool) -> Any:
    s = v.strip().replace(",", "").replace("$", "").replace("_", "")
    s = s.removesuffix("%")
    if not _NUM_RE.match(s):
        return v
    f = float(s)
    if integer:
        return int(f) if f.is_integer() else v
    return f


def coerce_numbers(obj: Any, schema: dict[str, Any], root: dict[str, Any] | None = None) -> Any:
    """Convert numeric strings to numbers where the JSON schema expects number/integer."""
    root = root or schema
    if "$ref" in schema:
        ref = schema["$ref"].split("/")[-1]
        schema = root.get("$defs", {}).get(ref, {})
    types: set[str] = set()
    if isinstance(schema.get("type"), str):
        types.add(schema["type"])
    elif isinstance(schema.get("type"), list):
        types.update(schema["type"])
    for sub in schema.get("anyOf", []) + schema.get("oneOf", []):
        if isinstance(sub, dict):
            if "$ref" in sub and isinstance(obj, dict):
                return coerce_numbers(obj, sub, root)
            t = sub.get("type")
            if isinstance(t, str):
                types.add(t)
    if isinstance(obj, str) and types & {"number", "integer"} and "string" not in types:
        return _to_number(obj, integer="number" not in types)
    if isinstance(obj, dict):
        props = schema.get("properties", {})
        return {k: coerce_numbers(v, props[k], root) if k in props else v for k, v in obj.items()}
    if isinstance(obj, list) and isinstance(schema.get("items"), dict):
        return [coerce_numbers(v, schema["items"], root) for v in obj]
    return obj
