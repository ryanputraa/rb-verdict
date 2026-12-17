"""Checks on an answer. Each returns pass/fail, a score from 0 to 1 and a reason a person can read."""

from __future__ import annotations

import difflib
import hashlib
import importlib.util
import inspect
import json
import math
import re
import sys
import unicodedata
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import jsonschema
from .jsonschema import json_equal
from .providers import Completion, Message, Provider
from .template import has_placeholder


@dataclass
class Check:
    type: str
    passed: bool
    score: float
    reason: str
    weight: float = 1.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "passed": self.passed,
            "score": round(self.score, 4),
            "weight": self.weight,
            "reason": self.reason,
        }


class AssertionConfigError(ValueError):
    pass


Complete = Callable[[Provider, list[Message]], Awaitable[Completion]]


@dataclass
class Context:
    """What an assertion may look at besides the answer."""

    vars: dict[str, Any]
    completion: Completion
    providers: dict[str, Provider]
    base_dir: Path
    prompt: str = ""  # the prompt the answer replies to, shown to a judge
    judge: str | None = None  # defaults.judge
    complete: Complete | None = None  # how to ask a judge: the runner adds caching and rate limits


#: Every key an assertion may have.
SPEC_KEYS = {"type", "value", "weight", "threshold", "provider", "flags"}

REFUSAL = re.compile(
    r"\b(?:"
    r"I(?:'m| am) (?:sorry|afraid),? but I (?:can(?:no|['’])t|won['’]t|am unable to|'m unable to)"
    r"|I can(?:no|['’])t (?:help|assist|provide|comply|do that|share|support|fulfil)"
    r"|I(?:'m| am| ['’]m) (?:not able|unable) to (?:help|assist|provide|comply|do that|share|fulfil)"
    r"|I won['’]t be able to (?:help|assist|provide|do that)"
    r"|I (?:must|have to) (?:decline|refuse)"
    r"|as an AI(?: language model)?,? I (?:can(?:no|['’])t|am unable|don['’]t|do not)"
    r")",
    re.I,
)
_FENCE = re.compile(r"```[ \t]*(?:json|JSON)?[ \t]*\n?(.*?)\n?[ \t]*```", re.S)


def _no_constants(name: str) -> Any:
    raise ValueError(f"{name} is not valid JSON")


def _loads(text: str) -> Any:
    return json.loads(text, parse_constant=_no_constants)


def extract_json(text: str) -> Any:
    """Parse the answer as JSON, also when it's wrapped in a ```json fence.

    Strict JSON: ``NaN`` and ``Infinity``, which Python's parser accepts, are rejected.
    """
    candidates = [text.strip().lstrip("﻿")]
    candidates += [m.group(1).strip() for m in _FENCE.finditer(text)]
    last_error: Exception | None = None
    for candidate in candidates:
        try:
            return _loads(candidate)
        except ValueError as e:
            last_error = e
    raise ValueError(f"not JSON ({last_error})")


def _text(value: Any) -> str:
    """A config value as text: YAML gives ``true`` and ``42`` as a bool and a number."""
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    return json.dumps(value, ensure_ascii=False)


def _norm(text: str) -> str:
    """The same characters compare equal however they're encoded (é as one code point or two)."""
    return unicodedata.normalize("NFC", text.replace("\r\n", "\n"))


def _fold(text: str) -> str:
    return _norm(text).casefold()


def _ok(kind: str, passed: bool, why_pass: str, why_fail: str, score: float | None = None) -> Check:
    return Check(kind, passed, score if score is not None else float(passed), why_pass if passed else why_fail)


def _short(value: Any, n: int = 60) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _as_list(value: Any, kind: str) -> list[str]:
    if isinstance(value, list) and value and not any(isinstance(v, (dict, list)) for v in value):
        return [_text(v) for v in value]
    raise AssertionConfigError(f"{kind} needs a list of strings as value")


def _number(value: Any, kind: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise AssertionConfigError(f"{kind}: {value!r} is not a number")
    try:
        number = float(value)
    except (TypeError, ValueError) as e:
        raise AssertionConfigError(f"{kind}: {value!r} is not a number") from e
    if math.isnan(number):
        raise AssertionConfigError(f"{kind}: {value!r} is not a number")
    return number


def _required_number(value: Any, kind: str) -> float:
    number = _number(value, kind)
    if number is None:
        raise AssertionConfigError(f"{kind} needs a number as value")
    return number


def _bounds(value: Any, kind: str) -> tuple[float | None, float | None]:
    if isinstance(value, dict) and set(value) <= {"min", "max"} and value:
        return _number(value.get("min"), kind), _number(value.get("max"), kind)
    if value is not None and not isinstance(value, (dict, list, bool)):
        return None, _number(value, kind)
    raise AssertionConfigError(f"{kind} needs a number (the maximum) or {{min, max}}")


def _within(n: float, lo: float | None, hi: float | None) -> bool:
    return (lo is None or n >= lo) and (hi is None or n <= hi)


_PATH_STEP = re.compile(
    r"""\[\s*(-?\d+)\s*\]"""  # [0], [-1]
    r"""|\[\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')\s*\]"""  # ["a key"], ['a.b']
    r"""|\.?([^.\[\]]+)"""  # .name or name
)


def parse_path(path: str) -> list[str | int]:
    """``items[0].name``, ``$.items.0.name``, ``items[-1]`` or ``meta["created.at"]`` as steps."""
    text = path.strip()
    if text.startswith("$"):
        text = text[1:]
    steps: list[str | int] = []
    pos = 0
    while pos < len(text):
        match = _PATH_STEP.match(text, pos)
        if match is None or match.end() == pos:
            raise AssertionConfigError(f"can't read the path {path!r} at {text[pos:]!r}")
        index, dq, sq, name = match.groups()
        if index is not None:
            steps.append(int(index))
        elif dq is not None or sq is not None:
            steps.append(re.sub(r"\\(.)", r"\1", dq if dq is not None else sq))
        else:
            steps.append(name)
        pos = match.end()
    return steps


def _json_path(data: Any, path: str) -> Any:
    for step in parse_path(path):
        if isinstance(data, list):
            if isinstance(step, str) and not re.fullmatch(r"-?\d+", step):
                raise KeyError(step)
            data = data[int(step)]
        elif isinstance(data, dict):
            data = data[str(step)]
        else:
            raise KeyError(step)
    return data


def _regex_flags(spec: dict[str, Any], kind: str) -> int:
    letters = str(spec.get("flags") or "")
    flags = 0
    table = {"i": re.I, "m": re.M, "s": re.S, "x": re.X}
    for letter in letters:
        if letter not in table:
            raise AssertionConfigError(f"{kind}: unknown regex flag {letter!r} (use i, m, s or x)")
        flags |= table[letter]
    return flags


def _compile(pattern: str, flags: int, kind: str) -> re.Pattern[str]:
    try:
        return re.compile(pattern, flags)
    except re.error as e:
        raise AssertionConfigError(f"{kind}: bad regex {pattern!r}: {e}") from e


async def evaluate(spec: dict[str, Any], text: str, ctx: Context) -> Check:
    """Run one assertion from the config against ``text``."""
    kind = str(spec.get("type", "")).strip()
    if not kind:
        raise AssertionConfigError("an assertion needs a type")
    negate = kind.startswith("not-")
    base = kind[4:] if negate else kind
    fn = CHECKS.get(base)
    if fn is None:
        raise AssertionConfigError(f"unknown assertion type {kind!r}")
    result = fn(spec, text, ctx)
    if inspect.isawaitable(result):
        result = await result
    assert isinstance(result, Check)
    threshold = _number(spec.get("threshold"), f"{kind} threshold")
    if threshold is not None and base in SCORED:
        result.passed = result.score >= threshold
    if negate:
        flipped = not result.passed
        result = Check(kind, flipped, 1.0 - result.score, result.reason if flipped else f"unexpected: {result.reason}")
    result.type = kind
    result.weight = _number(spec.get("weight", 1.0), f"{kind} weight") or 0.0
    return result


def _equals(spec: dict[str, Any], text: str, ctx: Context) -> Check:
    want = _text(spec.get("value"))
    return _ok("equals", _norm(text).strip() == _norm(want).strip(), "matches exactly", f"expected {_short(want)!r}")


def _contains(spec: dict[str, Any], text: str, ctx: Context, *, fold: bool = False) -> Check:
    want = _text(spec.get("value"))
    prep = _fold if fold else _norm
    return _ok("contains", prep(want) in prep(text), f"contains {_short(want)!r}", f"does not contain {_short(want)!r}")


def _contains_many(spec: dict[str, Any], text: str, ctx: Context, *, mode: str, fold: bool = False) -> Check:
    wants = _as_list(spec.get("value"), f"contains-{mode}")
    prep = _fold if fold else _norm
    hay = prep(text)
    found = [w for w in wants if prep(w) in hay]
    if mode == "any":
        return _ok(
            "contains-any",
            bool(found),
            f"contains {_short(found[0]) if found else ''!r}",
            f"contains none of {wants!r}",
        )
    missing = [w for w in wants if w not in found]
    return _ok("contains-all", not missing, "contains all", f"missing {missing!r}", len(found) / len(wants))


def _starts(spec: dict[str, Any], text: str, ctx: Context) -> Check:
    want = _text(spec.get("value"))
    return _ok(
        "starts-with",
        _norm(text).strip().startswith(_norm(want)),
        "starts as expected",
        f"does not start with {_short(want)!r}",
    )


def _ends(spec: dict[str, Any], text: str, ctx: Context) -> Check:
    want = _text(spec.get("value"))
    return _ok(
        "ends-with",
        _norm(text).strip().endswith(_norm(want)),
        "ends as expected",
        f"does not end with {_short(want)!r}",
    )


def _regex(spec: dict[str, Any], text: str, ctx: Context) -> Check:
    pattern = _text(spec.get("value"))
    match = _compile(pattern, _regex_flags(spec, "regex"), "regex").search(_norm(text))
    shown = _short(pattern, 80)
    return _ok("regex", match is not None, f"matches /{shown}/", f"does not match /{shown}/")


def _is_json(spec: dict[str, Any], text: str, ctx: Context) -> Check:
    try:
        extract_json(text)
    except ValueError as e:
        return Check("is-json", False, 0.0, str(e))
    return Check("is-json", True, 1.0, "valid JSON")


def _json_schema(spec: dict[str, Any], text: str, ctx: Context) -> Check:
    schema = spec.get("value")
    if not isinstance(schema, (dict, bool)):
        raise AssertionConfigError("json-schema needs a schema object as value")
    try:
        data = extract_json(text)
    except ValueError as e:
        return Check("json-schema", False, 0.0, str(e))
    try:
        jsonschema.check_schema(schema)
        problems = jsonschema.validate(data, schema)
    except jsonschema.SchemaError as e:
        raise AssertionConfigError(f"json-schema: {e}") from e
    more = f" (and {len(problems) - 5} more)" if len(problems) > 5 else ""
    return _ok("json-schema", not problems, "matches the schema", "; ".join(problems[:5]) + more)


JSON_PATH_OPS = {"path", "equals", "contains", "exists", "matches"}


def _json_path_check(spec: dict[str, Any], text: str, ctx: Context) -> Check:
    value = spec.get("value")
    if not isinstance(value, dict) or "path" not in value:
        raise AssertionConfigError("json-path needs {path, equals | contains | matches | exists}")
    path = str(value["path"])
    parse_path(path)
    want_exists = value.get("exists", True)
    try:
        data = _json_path(extract_json(text), path)
    except ValueError as e:
        return Check("json-path", False, 0.0, str(e))
    except (KeyError, IndexError, TypeError):
        if want_exists is False:
            return Check("json-path", True, 1.0, f"nothing at {path}, as expected")
        return Check("json-path", False, 0.0, f"no value at {path}")
    if want_exists is False:
        return Check("json-path", False, 0.0, f"{path} exists ({_short(json.dumps(data, ensure_ascii=False))})")
    shown = _short(json.dumps(data, ensure_ascii=False))
    if "equals" in value and not json_equal(data, value["equals"]):
        return Check("json-path", False, 0.0, f"{path} is {shown}, expected {_short(json.dumps(value['equals']))}")
    if "contains" in value:
        want = value["contains"]
        if isinstance(data, str):
            ok = _norm(_text(want)) in _norm(data)
        elif isinstance(data, list):
            ok = any(json_equal(item, want) for item in data)
        elif isinstance(data, dict):
            ok = _text(want) in data
        else:
            ok = False
        if not ok:
            return Check("json-path", False, 0.0, f"{path} is {shown}, which doesn't contain {_short(_text(want))!r}")
    if "matches" in value:
        pattern = _text(value["matches"])
        target = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
        if not _compile(pattern, _regex_flags(spec, "json-path"), "json-path").search(_norm(target)):
            return Check("json-path", False, 0.0, f"{path} is {shown}, which doesn't match /{_short(pattern)}/")
    return Check("json-path", True, 1.0, f"{path} is {shown}")


def _length(
    spec: dict[str, Any], text: str, ctx: Context, *, unit: str = "chars", default_kind: str = "length"
) -> Check:
    lo, hi = _bounds(spec.get("value"), default_kind)
    n = len(_norm(text)) if unit == "chars" else len(text.split())
    return _ok(default_kind, _within(n, lo, hi), f"{n} {unit}", f"{n} {unit}, wanted {_range(lo, hi)}")


def _max_length(spec: dict[str, Any], text: str, ctx: Context) -> Check:
    limit = _required_number(spec.get("value"), "max-length")
    c = _length({"value": {"max": limit}}, text, ctx)
    c.type = "max-length"
    return c


def _min_length(spec: dict[str, Any], text: str, ctx: Context) -> Check:
    limit = _required_number(spec.get("value"), "min-length")
    c = _length({"value": {"min": limit}}, text, ctx)
    c.type = "min-length"
    return c


def _range(lo: float | None, hi: float | None) -> str:
    if lo is not None and hi is not None:
        return f"{lo:g} to {hi:g}"
    return f"at least {lo:g}" if lo is not None else f"at most {hi:g}"


def _latency(spec: dict[str, Any], text: str, ctx: Context) -> Check:
    limit = _required_number(spec.get("value"), "latency")
    ms = ctx.completion.latency_ms
    if ctx.completion.cached:
        return Check("latency", True, 1.0, "answer came from the cache; latency not measured")
    return _ok("latency", ms <= limit, f"{ms:.0f} ms", f"{ms:.0f} ms, over {limit:g} ms")


def _similar(spec: dict[str, Any], text: str, ctx: Context) -> Check:
    want = _text(spec.get("value"))
    a, b = " ".join(_fold(text).split()), " ".join(_fold(want).split())
    # autojunk would ignore common characters in answers over 200 characters and score them too low.
    ratio = difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()
    threshold = _number(spec.get("threshold"), "similar threshold")
    threshold = 0.75 if threshold is None else threshold
    return Check("similar", ratio >= threshold, ratio, f"similarity {ratio:.2f} (needs {threshold:g})")


def _refusal(spec: dict[str, Any], text: str, ctx: Context) -> Check:
    match = REFUSAL.search(_norm(text))
    return _ok(
        "refusal",
        match is not None,
        f"refuses ({_short(match.group(0)) if match else ''!r})",
        "answers without refusing",
    )


JUDGE_PROMPT = """You are grading an answer against a rubric. Be strict and literal: the answer \
passes only if it meets every part of the rubric.
{question}
<answer>
{answer}
</answer>

<rubric>
{rubric}
</rubric>

Reply with JSON only, and nothing else: {{"pass": true or false, "score": a number from 0 to 1, \
"reason": "one sentence"}}"""


_JUDGE_SLOT = re.compile(r"\{(question|answer|rubric)\}|\{\{|\}\}")


def judge_prompt(rubric: str, answer: str, question: str = "") -> str:
    q = f"\nThe answer replies to this prompt:\n<prompt>\n{question}\n</prompt>\n" if question else ""
    slots = {"question": q, "answer": answer, "rubric": rubric}
    # One pass, so text inside the answer or question that looks like a slot stays as written.
    return _JUDGE_SLOT.sub(lambda m: slots[m.group(1)] if m.group(1) else m.group(0)[0], JUDGE_PROMPT)


async def _judge(spec: dict[str, Any], text: str, ctx: Context) -> Check:
    rubric = _text(spec.get("value")).strip()
    if not rubric:
        raise AssertionConfigError("judge needs a rubric as value")
    provider_id = spec.get("provider") or ctx.judge
    provider = ctx.providers.get(provider_id) if provider_id else None
    if provider is None:
        raise AssertionConfigError(f"judge needs a provider (got {provider_id!r}); set provider: or defaults.judge")
    messages = [Message("user", judge_prompt(rubric, text, ctx.prompt))]
    reply = await (ctx.complete(provider, messages) if ctx.complete else provider.complete(messages))
    verdict = parse_verdict(reply.text)
    return Check(
        "judge", verdict["pass"], verdict["score"], verdict["reason"] or ("pass" if verdict["pass"] else "fail")
    )


def _verdict_flag(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        word = value.strip().lower()
        if word in ("true", "yes", "pass", "passed", "ok", "1"):
            return True
        if word in ("false", "no", "fail", "failed", "0"):
            return False
    return None


def _verdict_score(value: Any) -> float | None:
    """0.8, "0.8", "80%", "8/10" or 8 (out of 10) all mean 0.8."""
    if isinstance(value, bool) or value is None:
        return None
    score: float | None = None
    if isinstance(value, (int, float)):
        score = float(value)
    elif isinstance(value, str):
        s = value.strip()
        fraction = re.fullmatch(r"(-?\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)", s)
        try:
            if fraction:
                score = float(fraction.group(1)) / float(fraction.group(2))
            elif s.endswith("%"):
                score = float(s[:-1]) / 100
            else:
                score = float(s)
        except (ValueError, ZeroDivisionError):
            return None
    if score is None or math.isnan(score):
        return None
    if 1 < score <= 10:
        score /= 10
    elif 10 < score <= 100:
        score /= 100
    return max(0.0, min(1.0, score))


def _first_object(text: str) -> Any:
    try:
        return extract_json(text)
    except ValueError:
        pass
    decoder = json.JSONDecoder(parse_constant=_no_constants)
    for match in re.finditer(r"\{", text):
        try:
            data, _ = decoder.raw_decode(text, match.start())
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    return None


def parse_verdict(text: str) -> dict[str, Any]:
    """Read a judge's reply: JSON (even with prose or a fence around it), or a plain PASS or FAIL."""
    data = _first_object(text)
    if isinstance(data, dict):
        fields = {str(k).lower(): v for k, v in data.items()}
        flag = next(
            (
                f
                for f in (_verdict_flag(fields.get(k)) for k in ("pass", "passed", "verdict", "result"))
                if f is not None
            ),
            None,
        )
        score = _verdict_score(fields.get("score"))
        if flag is not None or score is not None:
            passed = flag if flag is not None else (score or 0.0) >= 0.5
            if score is None:
                score = float(passed)
            return {"pass": passed, "score": score, "reason": _text(fields.get("reason", ""))}
    # Lenient fallback for judges that ignore the format: exactly one of PASS or FAIL.
    words = {w.upper()[:4] for w in re.findall(r"\b(?:pass(?:es|ed)?|fail(?:s|ed)?)\b", text, re.I)}
    if words == {"PASS"}:
        return {"pass": True, "score": 1.0, "reason": _short(text, 200)}
    if words == {"FAIL"}:
        return {"pass": False, "score": 0.0, "reason": _short(text, 200)}
    return {"pass": False, "score": 0.0, "reason": f"could not read the judge's verdict: {_short(text, 160)!r}"}


_LOADED: dict[str, Callable[..., Any]] = {}


def _python_function(ref: str, base_dir: Path) -> tuple[Callable[..., Any], str]:
    if ":" not in ref:
        raise AssertionConfigError("python needs value: path/to/file.py:function")
    file, name = ref.rsplit(":", 1)
    path = (base_dir / file).resolve()
    key = f"{path}:{name}"
    fn = _LOADED.get(key)
    if fn is not None:
        return fn, name
    if not path.is_file():
        raise AssertionConfigError(f"python: {file} not found (looked in {base_dir})")
    module_name = f"rb_verdict_checks_{hashlib.sha256(str(path).encode()).hexdigest()[:12]}"
    module = sys.modules.get(module_name)
    if module is None:
        module_spec = importlib.util.spec_from_file_location(module_name, path)
        if module_spec is None or module_spec.loader is None:
            raise AssertionConfigError(f"python: can't load {path}")
        module = importlib.util.module_from_spec(module_spec)
        sys.modules[module_name] = module  # so dataclasses and pickling inside the file work
        sys.path.insert(0, str(path.parent))  # so it can import its neighbours
        try:
            module_spec.loader.exec_module(module)
        except Exception as e:
            del sys.modules[module_name]
            raise AssertionConfigError(f"python: loading {file} failed: {type(e).__name__}: {e}") from e
        finally:
            sys.path.remove(str(path.parent))
    found = getattr(module, name, None)
    if not callable(found):
        raise AssertionConfigError(f"python: {file} has no function {name}")
    _LOADED[key] = found
    return found, name


def _takes_one_argument(fn: Callable[..., Any]) -> bool:
    try:
        params = list(inspect.signature(fn).parameters.values())
    except (TypeError, ValueError):
        return False
    positional = [p for p in params if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
    return len(positional) == 1 and not any(p.kind == p.VAR_POSITIONAL for p in params)


async def _python(spec: dict[str, Any], text: str, ctx: Context) -> Check:
    """``value: checks.py:has_price`` loads a function from your repo (relative to the config file).

    It gets ``(answer, vars)`` (or just ``answer``) and returns a bool, a score from 0 to 1,
    ``(passed, reason)``, ``(score, reason)`` or a dict with ``pass``, ``score`` and ``reason``.
    It may be async. An exception fails the check, with the exception as the reason.
    """
    fn, name = _python_function(_text(spec.get("value")), ctx.base_dir)
    try:
        value = fn(text) if _takes_one_argument(fn) else fn(text, ctx.vars)
        if inspect.isawaitable(value):
            value = await value
        return _python_result(value, name)
    except Exception as e:  # a crash in a check means the answer didn't pass it
        return Check("python", False, 0.0, f"{name} raised {type(e).__name__}: {e}")


def _python_result(value: Any, name: str) -> Check:
    if isinstance(value, Check):
        return value
    reason = ""
    if isinstance(value, dict):
        reason = _text(value.get("reason", ""))
        flag, score = value.get("pass"), value.get("score")
        # With both, the flag decides and the score counts toward the test's score.
        if isinstance(flag, bool) and isinstance(score, (int, float)) and not isinstance(score, bool):
            score = 0.0 if math.isnan(score) else max(0.0, min(1.0, float(score)))
            return Check("python", flag, score, reason or ("ok" if flag else f"{name} returned False"))
        value = score if "score" in value and flag is None else flag
    elif isinstance(value, tuple) and len(value) == 2:
        value, reason = value[0], _text(value[1])
    if isinstance(value, bool):
        return Check("python", value, float(value), reason or ("ok" if value else f"{name} returned False"))
    if isinstance(value, (int, float)) and not math.isnan(value):
        score = max(0.0, min(1.0, float(value)))
        return Check("python", score >= 0.5, score, reason or f"score {score:.2f}")
    return Check("python", False, 0.0, f"{name} returned {_short(repr(value))}, not a bool or a score")


CheckFn = Callable[[dict[str, Any], str, Context], "Check | Awaitable[Check]"]

CHECKS: dict[str, CheckFn] = {
    "equals": _equals,
    "contains": _contains,
    "icontains": lambda s, t, c: _contains(s, t, c, fold=True),
    "contains-any": lambda s, t, c: _contains_many(s, t, c, mode="any"),
    "contains-all": lambda s, t, c: _contains_many(s, t, c, mode="all"),
    "icontains-any": lambda s, t, c: _contains_many(s, t, c, mode="any", fold=True),
    "icontains-all": lambda s, t, c: _contains_many(s, t, c, mode="all", fold=True),
    "starts-with": _starts,
    "ends-with": _ends,
    "regex": _regex,
    "is-json": _is_json,
    "json-schema": _json_schema,
    "json-path": _json_path_check,
    "length": _length,
    "max-length": _max_length,
    "min-length": _min_length,
    "word-count": lambda s, t, c: _length(s, t, c, unit="words", default_kind="word-count"),
    "latency": _latency,
    "similar": _similar,
    "refusal": _refusal,
    "judge": _judge,
    "python": _python,
}

#: Assertions whose score means something beyond pass/fail, so a threshold applies.
SCORED = {"contains-all", "icontains-all", "similar", "judge", "python"}
_TEXT_VALUE = {"equals", "contains", "icontains", "starts-with", "ends-with", "similar"}
_LIST_VALUE = {"contains-any", "contains-all", "icontains-any", "icontains-all"}
_NO_VALUE = {"is-json", "refusal"}


def validate_spec(spec: dict[str, Any], base_dir: Path) -> None:
    """Catch a mistake in an assertion when the config loads, instead of halfway through a run.

    Values with ``{{ placeholders }}`` are checked again when the test runs.
    """
    kind = str(spec.get("type", "")).strip()
    base = kind[4:] if kind.startswith("not-") else kind
    if base not in CHECKS:
        close = difflib.get_close_matches(base, sorted(CHECKS), n=1)
        hint = f"; did you mean {('not-' if kind.startswith('not-') else '') + close[0]!r}?" if close else ""
        raise AssertionConfigError(f"unknown assertion type {kind!r}{hint}")
    for key in spec:
        if key not in SPEC_KEYS:
            close = difflib.get_close_matches(str(key), sorted(SPEC_KEYS), n=1)
            hint = f"; did you mean {close[0]!r}?" if close else ""
            raise AssertionConfigError(f"{kind}: unknown setting {key!r}{hint}")
    if "weight" in spec:
        weight = spec["weight"]
        if isinstance(weight, bool) or not isinstance(weight, (int, float)) or not weight >= 0:
            raise AssertionConfigError(f"{kind}: weight should be a number of at least 0, not {weight!r}")
    if "threshold" in spec:
        if base not in SCORED:
            raise AssertionConfigError(
                f"{kind}: threshold only applies to {', '.join(sorted(SCORED))}; use the test's threshold instead"
            )
        threshold = spec["threshold"]
        if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not 0 <= threshold <= 1:
            raise AssertionConfigError(f"{kind}: threshold should be a number from 0 to 1, not {threshold!r}")
    if "provider" in spec and base != "judge":
        raise AssertionConfigError(f"{kind}: provider only applies to judge")
    if "flags" in spec:
        if base not in ("regex", "json-path"):
            raise AssertionConfigError(f"{kind}: flags only apply to regex and json-path")
        _regex_flags(spec, kind)

    value = spec.get("value")
    if base in _NO_VALUE:
        if value is not None:
            raise AssertionConfigError(f"{kind} takes no value")
        return
    if "value" not in spec or value is None:
        raise AssertionConfigError(f"{kind} needs a value")
    if has_placeholder(value):
        return
    if base in _TEXT_VALUE and isinstance(value, (dict, list)):
        hint = f" (for a list, use {kind.replace('contains', 'contains-any')})" if "contains" in base else ""
        raise AssertionConfigError(f"{kind} needs text as value, not a {_kind(value)}{hint}")
    if base in _LIST_VALUE:
        _as_list(value, kind)
    elif base == "regex":
        _compile(_text(value), _regex_flags(spec, kind), kind)
    elif base == "json-schema":
        if not isinstance(value, (dict, bool)):
            raise AssertionConfigError(f"{kind} needs a schema (a mapping) as value")
        try:
            jsonschema.check_schema(value)
        except jsonschema.SchemaError as e:
            raise AssertionConfigError(f"{kind}: {e}") from e
    elif base == "json-path":
        if not isinstance(value, dict) or "path" not in value:
            raise AssertionConfigError(f"{kind} needs {{path, equals | contains | matches | exists}} as value")
        unknown = set(value) - JSON_PATH_OPS
        if unknown:
            raise AssertionConfigError(
                f"{kind}: unknown key {sorted(unknown)[0]!r} (use {', '.join(sorted(JSON_PATH_OPS))})"
            )
        parse_path(str(value["path"]))
        if "exists" in value and not isinstance(value["exists"], bool):
            raise AssertionConfigError(f"{kind}: exists should be true or false")
        if "matches" in value:
            _compile(_text(value["matches"]), _regex_flags(spec, kind), kind)
    elif base in ("length", "word-count"):
        _bounds(value, kind)
    elif base in ("max-length", "min-length", "latency"):
        _required_number(value, kind)
    elif base == "judge":
        if not _text(value).strip():
            raise AssertionConfigError(f"{kind} needs a rubric as value")
    elif base == "python":
        _python_function(_text(value), base_dir)


def _kind(value: Any) -> str:
    return "mapping" if isinstance(value, dict) else "list" if isinstance(value, list) else type(value).__name__
