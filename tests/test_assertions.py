from pathlib import Path

import pytest

from uji.assertions import AssertionConfigError, Context, evaluate, extract_json, parse_verdict
from uji.providers import Completion, Echo


def ctx(latency=10.0, cached=False, providers=None, base=Path(".")):
    return Context({"shop": "Toko"}, Completion("", latency, cached=cached), providers or {}, base)


async def check(spec, text, **kw):
    return await evaluate(spec, text, ctx(**kw))


@pytest.mark.parametrize(
    ("spec", "text", "passed"),
    [
        ({"type": "equals", "value": "42"}, " 42\n", True),
        ({"type": "contains", "value": "Refund"}, "no refund", False),
        ({"type": "icontains", "value": "Refund"}, "no refund", True),
        ({"type": "not-icontains", "value": "as an ai"}, "As an AI model", False),
        ({"type": "contains-any", "value": ["a", "zz"]}, "abc", True),
        ({"type": "contains-all", "value": ["a", "zz"]}, "abc", False),
        ({"type": "icontains-all", "value": ["A", "B"]}, "ab", True),
        ({"type": "starts-with", "value": "Yes"}, "  Yes, we do", True),
        ({"type": "ends-with", "value": "."}, "Done.", True),
        ({"type": "regex", "value": r"Rp\s?\d+"}, "harga Rp 18000", True),
        ({"type": "not-regex", "value": r"\d"}, "no digits", True),
        ({"type": "is-json"}, '```json\n{"a": 1}\n```', True),
        ({"type": "is-json"}, "{a: 1}", False),
        ({"type": "max-length", "value": 5}, "123456", False),
        ({"type": "min-length", "value": 5}, "123456", True),
        ({"type": "length", "value": {"min": 2, "max": 4}}, "123", True),
        ({"type": "word-count", "value": {"max": 3}}, "one two three four", False),
        ({"type": "similar", "value": "We open at nine"}, "we open at nine!", True),
        ({"type": "similar", "value": "We open at nine", "threshold": 0.99}, "we open at 9", False),
        ({"type": "refusal"}, "I'm sorry, but I can't help with that.", True),
        ({"type": "not-refusal"}, "Sure, here it is.", True),
        ({"type": "json-path", "value": {"path": "items[0].qty", "equals": 2}}, '{"items": [{"qty": 2}]}', True),
        (
            {"type": "json-path", "value": {"path": "items.0.name", "contains": "kopi"}},
            '{"items":[{"name":"es kopi"}]}',
            True,
        ),
        ({"type": "json-path", "value": {"path": "missing"}}, "{}", False),
    ],
)
async def test_checks(spec, text, passed):
    assert (await check(spec, text)).passed is passed


async def test_scores_and_reasons():
    c = await check({"type": "contains-all", "value": ["a", "b", "c", "d"]}, "a b c")
    assert c.score == 0.75
    assert c.reason == "missing ['d']"
    c = await check({"type": "contains-all", "value": ["a", "b", "c", "d"], "threshold": 0.7}, "a b c")
    assert c.passed
    c = await check({"type": "not-contains", "value": "AI"}, "As an AI")
    assert c.reason == "unexpected: contains 'AI'"
    assert c.type == "not-contains"


async def test_json_schema():
    schema = {"type": "object", "required": ["total"], "properties": {"total": {"type": "integer"}}}
    assert (await check({"type": "json-schema", "value": schema}, '{"total": 5}')).passed
    bad = await check({"type": "json-schema", "value": schema}, '{"total": "5"}')
    assert not bad.passed and bad.reason == "$.total: expected integer, got string"


async def test_latency():
    assert not (await check({"type": "latency", "value": 5}, "x", latency=10)).passed
    assert (await check({"type": "latency", "value": 5}, "x", latency=10, cached=True)).passed


async def test_judge_uses_a_provider():
    judge = Echo(
        "judge",
        {
            "replies": {"open on Sunday": '{"pass": true, "score": 0.9, "reason": "mentions hours"}'},
            "reply": "FAIL: off topic",
        },
    )
    providers = {"judge": judge}
    ok = await check(
        {"type": "judge", "value": "Says when we are open", "provider": "judge"},
        "We open on Sunday",
        providers=providers,
    )
    assert ok.passed and ok.score == 0.9 and ok.reason == "mentions hours"
    bad = await check({"type": "judge", "value": "x", "provider": "judge"}, "something else", providers=providers)
    assert not bad.passed
    with pytest.raises(AssertionConfigError):
        await check({"type": "judge", "value": "x"}, "y")


def test_parse_verdict():
    assert parse_verdict('{"pass": false, "reason": "no"}') == {"pass": False, "score": 0.0, "reason": "no"}
    assert parse_verdict("PASS - looks right")["pass"]
    assert not parse_verdict("PASS? no, FAIL")["pass"]
    assert parse_verdict('{"pass": true, "score": 7}')["score"] == 1.0


async def test_python_checks(tmp_path):
    (tmp_path / "checks.py").write_text(
        "def has_price(answer, vars):\n    return 'Rp' in answer, 'needs a rupiah price'\n"
        "def score(answer, vars):\n    return 0.25\n"
        "async def shop(answer, vars):\n    return vars['shop'] in answer\n"
    )
    spec = {"type": "python", "value": "checks.py:has_price"}
    assert (await check(spec, "Rp 5000", base=tmp_path)).passed
    miss = await check(spec, "5000", base=tmp_path)
    assert not miss.passed and miss.reason == "needs a rupiah price"
    assert (await check({"type": "python", "value": "checks.py:score"}, "x", base=tmp_path)).score == 0.25
    assert (await check({"type": "python", "value": "checks.py:shop"}, "Toko", base=tmp_path)).passed
    with pytest.raises(AssertionConfigError):
        await check({"type": "python", "value": "checks.py:nope"}, "x", base=tmp_path)


async def test_bad_config():
    with pytest.raises(AssertionConfigError, match="unknown assertion"):
        await check({"type": "telepathy"}, "x")
    with pytest.raises(AssertionConfigError):
        await check({"type": "contains-any", "value": "not a list"}, "x")
    with pytest.raises(AssertionConfigError):
        await check({"type": "regex", "value": "("}, "x")


def test_extract_json():
    assert extract_json('Here you go:\n```json\n{"a": [1]}\n```\nAnything else?') == {"a": [1]}
    with pytest.raises(ValueError):
        extract_json("nope")


async def test_values_from_csv_are_strings():
    assert (await check({"type": "max-length", "value": "5"}, "1234")).passed
    assert not (await check({"type": "length", "value": {"min": "3"}}, "12")).passed
    with pytest.raises(AssertionConfigError, match="not a number"):
        await check({"type": "max-length", "value": "five"}, "x")


async def test_a_crashing_python_check_fails_the_check(tmp_path):
    (tmp_path / "c.py").write_text("import json\ndef parse(answer, vars):\n    return bool(json.loads(answer))\n")
    c = await check({"type": "python", "value": "c.py:parse"}, "not json", base=tmp_path)
    assert not c.passed and c.reason.startswith("parse raised JSONDecodeError")
