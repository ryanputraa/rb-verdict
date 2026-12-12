"""Checks on an answer. Each returns pass/fail, a score from 0 to 1 and a reason a person can read."""

from __future__ import annotations

import difflib
import importlib.util
import inspect
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import jsonschema
from .providers import Completion, Message, Provider


@dataclass
class Check:
    type: str
    passed: bool
    score: float
    reason: str
    weight: float = 1.0

    def as_dict(self) -> dict[str, Any]:
        return {"type": self.type, "passed": self.passed, "score": round(self.score, 4), "reason": self.reason}


class AssertionConfigError(ValueError):
    pass


@dataclass
class Context:
    """What an assertion may look at besides the answer."""

    vars: dict[str, Any]
    completion: Completion
    providers: dict[str, Provider]
    base_dir: Path


REFUSAL = re.compile(
    r"\b(I can(?:no|')t (?:help|assist|provide|do that)|I(?:'m| am) (?:sorry|unable)|I won't be able|"
    r"as an AI(?: language model)?|I(?:'m| am) not able to|I must decline)\b",
    re.I,
)
_FENCE = re.compile(r"```(?:json)?\s*\n(.*?)\n```", re.S)


def extract_json(text: str) -> Any:
    """Parse the answer as JSON, also when it's wrapped in a ```json fence."""
    candidates = [text.strip()]
    candidates += [m.group(1) for m in _FENCE.finditer(text)]
    last_error: Exception | None = None
    for candidate in candidates:
        try:
            return json.loads(candidate)
        except json.JSONDecodeError as e:
            last_error = e
    raise ValueError(f"not JSON ({last_error})")


def _ok(kind: str, passed: bool, why_pass: str, why_fail: str, score: float | None = None) -> Check:
    return Check(kind, passed, score if score is not None else float(passed), why_pass if passed else why_fail)


def _short(text: str, n: int = 60) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _as_list(value: Any, kind: str) -> list[str]:
    if isinstance(value, list) and value:
        return [str(v) for v in value]
    raise AssertionConfigError(f"{kind} needs a list of strings as value")


def _number(value: Any, kind: str) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError) as e:
        raise AssertionConfigError(f"{kind}: {value!r} is not a number") from e


def _bounds(value: Any, kind: str) -> tuple[float | None, float | None]:
    if isinstance(value, dict) and ("min" in value or "max" in value):
        return _number(value.get("min"), kind), _number(value.get("max"), kind)
    if value is not None and not isinstance(value, (dict, list, bool)):
        return None, _number(value, kind)
    raise AssertionConfigError(f"{kind} needs a number (the maximum) or {{min, max}}")


def _within(n: float, lo: float | None, hi: float | None) -> bool:
    return (lo is None or n >= lo) and (hi is None or n <= hi)


def _json_path(data: Any, path: str) -> Any:
    for part in [p for p in re.split(r"\.|\[(\d+)\]", path.lstrip("$.")) if p]:
        if isinstance(data, list) and part.lstrip("-").isdigit():
            data = data[int(part)]
        elif isinstance(data, dict):
            data = data[part]
        else:
            raise KeyError(part)
    return data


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
    if negate:
        flipped = not result.passed
        result = Check(kind, flipped, 1.0 - result.score, result.reason if flipped else f"unexpected: {result.reason}")
    result.type = kind
    result.weight = float(spec.get("weight", 1.0))
    threshold = spec.get("threshold")
    if threshold is not None and not negate and base in SCORED:
        result.passed = result.score >= float(threshold)
    return result


def _equals(spec, text, ctx):
    want = str(spec.get("value", ""))
    return _ok("equals", text.strip() == want.strip(), "matches exactly", f"expected {_short(want)!r}")


def _contains(spec, text, ctx, *, fold=False):
    want = str(spec.get("value", ""))
    hay, needle = (text.lower(), want.lower()) if fold else (text, want)
    return _ok("contains", needle in hay, f"contains {_short(want)!r}", f"does not contain {_short(want)!r}")


def _contains_many(spec, text, ctx, *, mode: str, fold=False):
    wants = _as_list(spec.get("value"), f"contains-{mode}")
    hay = text.lower() if fold else text
    found = [w for w in wants if (w.lower() if fold else w) in hay]
    if mode == "any":
        return _ok(
            "contains-any",
            bool(found),
            f"contains {_short(found[0]) if found else ''!r}",
            f"contains none of {wants!r}",
        )
    missing = [w for w in wants if w not in found]
    return _ok("contains-all", not missing, "contains all", f"missing {missing!r}", len(found) / len(wants))


def _starts(spec, text, ctx):
    want = str(spec.get("value", ""))
    return _ok("starts-with", text.strip().startswith(want), "starts as expected", f"does not start with {want!r}")


def _ends(spec, text, ctx):
    want = str(spec.get("value", ""))
    return _ok("ends-with", text.strip().endswith(want), "ends as expected", f"does not end with {want!r}")


def _regex(spec, text, ctx):
    pattern = str(spec.get("value", ""))
    try:
        match = re.search(pattern, text)
    except re.error as e:
        raise AssertionConfigError(f"bad regex {pattern!r}: {e}") from e
    return _ok("regex", match is not None, f"matches /{pattern}/", f"does not match /{pattern}/")


def _is_json(spec, text, ctx):
    try:
        extract_json(text)
    except ValueError as e:
        return Check("is-json", False, 0.0, str(e))
    return Check("is-json", True, 1.0, "valid JSON")


def _json_schema(spec, text, ctx):
    schema = spec.get("value")
    if not isinstance(schema, dict):
        raise AssertionConfigError("json-schema needs a schema object as value")
    try:
        data = extract_json(text)
    except ValueError as e:
        return Check("json-schema", False, 0.0, str(e))
    problems = jsonschema.validate(data, schema)
    return _ok("json-schema", not problems, "matches the schema", "; ".join(problems[:5]))


def _json_path_check(spec, text, ctx):
    value = spec.get("value")
    if not isinstance(value, dict) or "path" not in value:
        raise AssertionConfigError("json-path needs {path, equals|contains|exists}")
    try:
        data = _json_path(extract_json(text), str(value["path"]))
    except ValueError as e:
        return Check("json-path", False, 0.0, str(e))
    except (KeyError, IndexError, TypeError):
        return Check("json-path", False, 0.0, f"no value at {value['path']}")
    if "equals" in value:
        return _ok(
            "json-path",
            data == value["equals"],
            f"{value['path']} = {data!r}",
            f"{value['path']} is {data!r}, expected {value['equals']!r}",
        )
    if "contains" in value:
        ok = value["contains"] in data if isinstance(data, (str, list)) else False
        return _ok("json-path", ok, f"{value['path']} contains it", f"{value['path']} is {_short(data)!r}")
    return Check("json-path", True, 1.0, f"{value['path']} exists")


def _length(spec, text, ctx, *, unit="chars", default_kind="length"):
    lo, hi = _bounds(spec.get("value"), default_kind)
    n = len(text) if unit == "chars" else len(text.split())
    return _ok(default_kind, _within(n, lo, hi), f"{n} {unit}", f"{n} {unit}, wanted {_range(lo, hi)}")


def _max_length(spec, text, ctx):
    return _length({"value": {"max": spec.get("value")}}, text, ctx)


def _min_length(spec, text, ctx):
    return _length({"value": {"min": spec.get("value")}}, text, ctx)


def _range(lo, hi) -> str:
    if lo is not None and hi is not None:
        return f"{lo:g} to {hi:g}"
    return f"at least {lo:g}" if lo is not None else f"at most {hi:g}"


def _latency(spec, text, ctx):
    limit = _number(spec.get("value"), "latency") or 0.0
    ms = ctx.completion.latency_ms
    if ctx.completion.cached:
        return Check("latency", True, 1.0, "answer came from the cache; latency not measured")
    return _ok("latency", ms <= limit, f"{ms:.0f} ms", f"{ms:.0f} ms, over {limit:g} ms")


def _similar(spec, text, ctx):
    want = str(spec.get("value", ""))
    ratio = difflib.SequenceMatcher(None, " ".join(text.lower().split()), " ".join(want.lower().split())).ratio()
    threshold = float(spec.get("threshold", 0.75))
    return Check("similar", ratio >= threshold, ratio, f"similarity {ratio:.2f} (needs {threshold:g})")


def _refusal(spec, text, ctx):
    match = REFUSAL.search(text)
    return _ok(
        "refusal",
        match is not None,
        f"refuses ({_short(match.group(0)) if match else ''!r})",
        "answers without refusing",
    )


JUDGE_PROMPT = """You are grading an answer against a rubric. Be strict and literal.

Rubric:
{rubric}

Answer to grade:
<answer>
{answer}
</answer>

Reply with JSON only: {{"pass": true or false, "score": a number from 0 to 1, "reason": "one sentence"}}"""


async def _judge(spec, text, ctx):
    rubric = spec.get("value")
    if not rubric:
        raise AssertionConfigError("judge needs a rubric as value")
    provider_id = spec.get("provider") or ctx.vars.get("__judge")
    provider = ctx.providers.get(provider_id) if provider_id else None
    if provider is None:
        raise AssertionConfigError(f"judge needs a provider (got {provider_id!r}); set provider: or defaults.judge")
    reply = await provider.complete([Message("user", JUDGE_PROMPT.format(rubric=rubric, answer=text))])
    verdict = parse_verdict(reply.text)
    threshold = float(spec.get("threshold", 0.5))
    passed = verdict["pass"] if spec.get("threshold") is None else verdict["score"] >= threshold
    return Check("judge", passed, verdict["score"], verdict["reason"] or ("pass" if passed else "fail"))


def parse_verdict(text: str) -> dict[str, Any]:
    try:
        data = extract_json(text)
        if isinstance(data, dict) and "pass" in data:
            passed = bool(data["pass"])
            score = float(data.get("score", 1.0 if passed else 0.0))
            return {"pass": passed, "score": max(0.0, min(1.0, score)), "reason": str(data.get("reason", ""))}
    except (ValueError, TypeError):
        pass
    # Lenient fallback for judges that ignore the format.
    upper = text.upper()
    passed = "PASS" in upper and "FAIL" not in upper
    return {"pass": passed, "score": float(passed), "reason": _short(text, 200)}


_LOADED: dict[str, Callable] = {}


def _python(spec, text, ctx):
    """``value: checks.py:has_price`` loads a function from your repo (relative to the config file).

    It gets ``(answer, vars)`` and returns a bool, a score from 0 to 1, or ``(passed, reason)``.
    """
    ref = str(spec.get("value", ""))
    if ":" not in ref:
        raise AssertionConfigError("python needs value: path/to/file.py:function")
    file, name = ref.rsplit(":", 1)
    key = f"{ctx.base_dir}/{ref}"
    fn = _LOADED.get(key)
    if fn is None:
        path = (ctx.base_dir / file).resolve()
        module_spec = importlib.util.spec_from_file_location(f"uji_checks_{path.stem}", path)
        if module_spec is None or module_spec.loader is None:
            raise AssertionConfigError(f"can't load {path}")
        module = importlib.util.module_from_spec(module_spec)
        module_spec.loader.exec_module(module)
        fn = getattr(module, name, None)
        if not callable(fn):
            raise AssertionConfigError(f"{file} has no function {name}")
        _LOADED[key] = fn
    try:
        return _python_result(fn(text, ctx.vars))
    except Exception as e:  # a crash in a check means the answer didn't pass it
        return Check("python", False, 0.0, f"{name} raised {type(e).__name__}: {e}")


async def _python_async(spec, text, ctx):
    result = _python(spec, text, ctx)
    if inspect.isawaitable(result):
        try:
            result = _python_result(await result)
        except Exception as e:
            return Check("python", False, 0.0, f"raised {type(e).__name__}: {e}")
    return result


def _python_result(value: Any) -> Check | Awaitable:
    if inspect.isawaitable(value):
        return value
    if isinstance(value, Check):
        return value
    reason = ""
    if isinstance(value, tuple):
        value, reason = value[0], str(value[1])
    if isinstance(value, bool):
        return Check("python", value, float(value), reason or ("ok" if value else "returned False"))
    score = float(value)
    return Check("python", score >= 0.5, score, reason or f"score {score:.2f}")


CHECKS: dict[str, Callable[..., Any]] = {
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
    "python": _python_async,
}

#: Assertions whose score means something beyond pass/fail, so a threshold applies.
SCORED = {"contains-all", "icontains-all", "similar", "judge", "python"}
