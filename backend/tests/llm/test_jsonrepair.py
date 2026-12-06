import pytest

from desk.llm.jsonrepair import JSONRepairError, coerce_numbers, loads


def test_plain():
    assert loads('{"a": 1}') == {"a": 1}


def test_fenced():
    assert loads('Here you go:\n```json\n{"a": [1, 2]}\n```\nthanks') == {"a": [1, 2]}


def test_prose_around():
    assert loads('Sure! The answer is {"side": "long", "note": "a {brace} in a string"} hope it helps') == {
        "side": "long", "note": "a {brace} in a string"}


def test_trailing_comma():
    assert loads('{"a": 1, "b": [1, 2,],}') == {"a": 1, "b": [1, 2]}


def test_single_quotes_and_bare_keys():
    assert loads("{'side': 'short', size: 2, 'q': 'he said \"hi\"', ok: True, x: None}") == {
        "side": "short", "size": 2, "q": 'he said "hi"', "ok": True, "x": None}


def test_apostrophe_inside_double_quoted_string():
    assert loads('{"thesis": "BTC\'s funding is hot", "n": 1,}') == {"thesis": "BTC's funding is hot", "n": 1}


def test_nested_bare_keys():
    assert loads("{outer: {inner: 1, other: 'x'}}") == {"outer": {"inner": 1, "other": "x"}}


def test_truncated_closes_brackets():
    assert loads('{"a": {"b": 1}') == {"a": {"b": 1}}


def test_garbage_raises():
    with pytest.raises(JSONRepairError):
        loads("I cannot help with that.")


def test_coerce_numbers():
    schema = {"type": "object", "properties": {
        "price": {"type": "number"}, "qty": {"type": "integer"}, "name": {"type": "string"},
        "opt": {"anyOf": [{"type": "number"}, {"type": "null"}]},
        "items": {"type": "array", "items": {"type": "number"}}}}
    out = coerce_numbers({"price": "$1,234.5", "qty": "3", "name": "42", "opt": "2.5", "items": ["1", 2]}, schema)
    assert out == {"price": 1234.5, "qty": 3, "name": "42", "opt": 2.5, "items": [1.0, 2]}


def test_loads_can_refuse_to_close_truncated_output():
    from desk.llm.jsonrepair import JSONRepairError, loads

    cut = '{"notional_usd": 4'
    assert loads(cut) == {"notional_usd": 4}  # lenient default (chat display)
    with pytest.raises(JSONRepairError):
        loads(cut, close_truncated=False)
    assert loads('Sure: {"a": 1} thanks', close_truncated=False) == {"a": 1}
