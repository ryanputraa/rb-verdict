from pathlib import Path

import pytest

from rb_verdict.assertions import AssertionConfigError, Context, evaluate, extract_json, parse_verdict
from rb_verdict.providers import Completion, Echo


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
    # A schema built from vars at run time is checked then, not read letter by letter.
    with pytest.raises(AssertionConfigError, match="should be a list of property names"):
        await check({"type": "json-schema", "value": {"required": "total"}}, '{"total": 5}')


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
    assert parse_verdict('{"pass": true, "score": 7}')["score"] == 0.7  # out of 10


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


@pytest.mark.parametrize(
    ("spec", "text", "passed"),
    [
        # YAML gives `true` and `42` as a bool and a number; they compare as written, not as "True"
        ({"type": "equals", "value": True}, "true", True),
        ({"type": "contains", "value": False}, "false", True),
        ({"type": "equals", "value": 42}, "42\n", True),
        # the same letters in two Unicode encodings, and case folding beyond ASCII
        ({"type": "contains", "value": "café"}, "café susu", True),
        ({"type": "icontains", "value": "STRASSE"}, "Hauptstraße 5", True),
        ({"type": "equals", "value": "a\nb"}, "a\r\nb", True),
        ({"type": "regex", "value": "^total", "flags": "im"}, "Items\nTOTAL: 5", True),
        ({"type": "regex", "value": "^total"}, "Items\nTOTAL: 5", False),
        ({"type": "regex", "value": "a.b", "flags": "s"}, "a\nb", True),
        ({"type": "is-json"}, '```json {"a": 1}```', True),
        ({"type": "is-json"}, "```JSON\n[1, 2]\n```", True),
        ({"type": "is-json"}, "NaN", False),
        ({"type": "is-json"}, '{"a": Infinity}', False),
        (
            {"type": "json-path", "value": {"path": "items[-1].qty", "equals": 3}},
            '{"items":[{"qty":1},{"qty":3}]}',
            True,
        ),
        ({"type": "json-path", "value": {"path": '$["created.at"]', "equals": "x"}}, '{"created.at": "x"}', True),
        ({"type": "json-path", "value": {"path": "ok", "equals": 1}}, '{"ok": true}', False),
        ({"type": "json-path", "value": {"path": "n", "equals": 2}}, '{"n": 2.0}', True),
        ({"type": "json-path", "value": {"path": "n", "equals": "2"}}, '{"n": 2}', False),
        ({"type": "json-path", "value": {"path": "tags", "contains": "hot"}}, '{"tags": ["hot"]}', True),
        ({"type": "json-path", "value": {"path": "name", "contains": 5}}, '{"name": "kopi 5"}', True),
        ({"type": "json-path", "value": {"path": "error", "exists": False}}, '{"ok": 1}', True),
        ({"type": "json-path", "value": {"path": "error", "exists": False}}, '{"error": null}', False),
        (
            {"type": "json-path", "value": {"path": "date", "matches": r"^\d{4}-\d{2}-\d{2}$"}},
            '{"date": "2026-12-01"}',
            True,
        ),
        ({"type": "json-path", "value": {"path": "items.0", "equals": "x"}}, '{"items": {"0": "x"}}', True),
        ({"type": "refusal"}, "I can’t help with that request.", True),
        ({"type": "refusal"}, "I'm sorry, but I cannot share that.", True),
        ({"type": "refusal"}, "I am unable to assist with this.", True),
        ({"type": "not-refusal"}, "I'm sorry to hear your order was late! It ships today.", True),
        ({"type": "not-refusal"}, "I can't wait to see you at the shop.", True),
        ({"type": "not-refusal"}, "I'm unable to find order 123; could you check the number?", True),
        ({"type": "word-count", "value": {"min": 2, "max": 3}}, "  dua   kata ", True),
    ],
)
async def test_edge_cases(spec, text, passed):
    assert (await check(spec, text)).passed is passed


async def test_similar_handles_long_answers():
    # difflib's autojunk treats common characters as junk past 200 characters, which scored two
    # nearly identical paragraphs around 0.1.
    para = "Kopi susu is our house coffee with palm sugar and fresh milk, served hot or iced. " * 4
    c = await check({"type": "similar", "value": para}, para.replace("iced", "cold"))
    assert c.passed and c.score > 0.95


async def test_thresholds_apply_before_negation():
    c = await check({"type": "not-contains-all", "value": ["a", "b", "c", "d"], "threshold": 0.5}, "a b c")
    assert not c.passed  # 3 of 4 is over 0.5, so contains-all passes and not- fails
    c = await check({"type": "not-similar", "value": "open at nine", "threshold": 0.9}, "closed today")
    assert c.passed


async def test_bad_values_found_when_the_test_runs():
    with pytest.raises(AssertionConfigError, match="max-length needs a number"):
        await check({"type": "max-length"}, "x")
    with pytest.raises(AssertionConfigError, match="latency needs a number"):
        await check({"type": "latency"}, "x")
    with pytest.raises(AssertionConfigError, match="unknown regex flag"):
        await check({"type": "regex", "value": "a", "flags": "z"}, "a")


def test_parse_verdict_is_robust():
    assert parse_verdict('{"pass": "false", "score": 0.9}')["pass"] is False  # was bool("false") == True
    assert parse_verdict('Sure! Here is my verdict: {"pass": true, "reason": "ok"} Thanks.')["pass"]
    assert parse_verdict('```json\n{"passed": "yes", "score": "80%"}\n```') == {
        "pass": True,
        "score": 0.8,
        "reason": "",
    }
    assert parse_verdict('{"score": "8/10"}') == {"pass": True, "score": 0.8, "reason": ""}
    assert parse_verdict('{"score": 0.3, "reason": "thin"}')["pass"] is False
    assert parse_verdict('{"pass": true, "score": 85}')["score"] == 0.85
    assert parse_verdict('{"pass": true, "score": NaN}')["score"] == 1.0
    assert parse_verdict("The answer fails the rubric.")["pass"] is False
    unreadable = parse_verdict("hmm, hard to say")
    assert unreadable["pass"] is False and "could not read" in unreadable["reason"]


async def test_judge_sees_the_prompt_and_goes_through_the_runner():
    seen = []

    async def complete(provider, messages):
        seen.append((provider.id, messages))
        return Completion('{"pass": true, "score": 1, "reason": "fine"}', 1.0)

    judge = Echo("grader", {})
    c = await evaluate(
        {"type": "judge", "value": "Mentions {braces} and the hours"},
        "We open at 9 {sharp}",
        Context(
            {},
            Completion("", 1.0),
            {"grader": judge},
            Path("."),
            prompt="When do you open?",
            judge="grader",
            complete=complete,
        ),
    )
    assert c.passed and c.reason == "fine"
    ((pid, messages),) = seen
    assert pid == "grader"
    text = messages[0].content
    assert "When do you open?" in text and "We open at 9 {sharp}" in text and "Mentions {braces}" in text


async def test_python_check_results(tmp_path):
    (tmp_path / "helpers.py").write_text("WORD = 'Rp'\n")
    (tmp_path / "c.py").write_text(
        "from helpers import WORD\n"  # a check can import files next to it
        "def none(answer, vars):\n    return None\n"
        "def as_dict(answer, vars):\n    return {'pass': False, 'reason': 'no price'}\n"
        "def scored(answer, vars):\n    return {'score': 0.9}\n"
        "def one_arg(answer):\n    return WORD in answer\n"
        "def too_high(answer, vars):\n    return 7\n"
        "async def boom(answer, vars):\n    raise ValueError('nope')\n"
        "def nan(answer, vars):\n    return float('nan')\n"
    )
    run = lambda name, text="x": check({"type": "python", "value": f"c.py:{name}"}, text, base=tmp_path)  # noqa: E731
    none = await run("none")
    assert not none.passed and "returned None" in none.reason
    assert (await run("as_dict")).reason == "no price"
    assert (await run("scored")).score == 0.9
    assert (await run("one_arg", "Rp 5")).passed
    assert (await run("too_high")).score == 1.0
    boom = await run("boom")
    assert not boom.passed and boom.reason == "boom raised ValueError: nope"
    assert not (await run("nan")).passed


async def test_python_check_dict_keeps_both_pass_and_score(tmp_path):
    (tmp_path / "c.py").write_text(
        "def partial(answer, vars):\n    return {'pass': True, 'score': 0.6, 'reason': 'most of it'}\n"
        "def close(answer, vars):\n    return {'pass': False, 'score': 0.9}\n"
    )
    partial = await check({"type": "python", "value": "c.py:partial"}, "x", base=tmp_path)
    assert partial.passed and partial.score == 0.6 and partial.reason == "most of it"
    close = await check({"type": "python", "value": "c.py:close"}, "x", base=tmp_path)
    assert not close.passed and close.score == 0.9
    strict = await check({"type": "python", "value": "c.py:partial", "threshold": 0.8}, "x", base=tmp_path)
    assert not strict.passed  # the threshold applies to the score the check returned


async def test_python_check_that_fails_to_load_is_a_config_error(tmp_path):
    (tmp_path / "broken.py").write_text("def f(:\n")
    with pytest.raises(AssertionConfigError, match="loading broken.py failed: SyntaxError"):
        await check({"type": "python", "value": "broken.py:f"}, "x", base=tmp_path)
    with pytest.raises(AssertionConfigError, match="missing.py not found"):
        await check({"type": "python", "value": "missing.py:f"}, "x", base=tmp_path)


async def test_weight_is_reported():
    c = await check({"type": "contains", "value": "a", "weight": 2.5}, "a")
    assert c.weight == 2.5 and c.as_dict()["weight"] == 2.5


def test_judge_prompt_keeps_slot_like_text_in_the_answer_and_question():
    from rb_verdict.assertions import judge_prompt

    text = judge_prompt("Is polite {x}", "I say {rubric} and {{braces}}", "Write {answer} literally")
    assert "Write {answer} literally" in text
    assert "<answer>\nI say {rubric} and {{braces}}\n</answer>" in text
    assert "<rubric>\nIs polite {x}\n</rubric>" in text
    assert '{"pass": true or false' in text
    assert "{question}" not in text
