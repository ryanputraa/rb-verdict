"""Reading ``verdict.yaml``: providers, prompts, defaults and tests (inline or from CSV, YAML or JSONL files).

Everything is checked when the config loads, and a problem is reported with the file, the line and
the place in the config, so a typo fails in a second instead of silently passing a test.
"""

from __future__ import annotations

import csv
import difflib
import io
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


class ConfigError(ValueError):
    pass


@dataclass
class Prompt:
    id: str
    template: str
    system: str | None = None


@dataclass
class TestCase:
    __test__ = False  # not a pytest class

    name: str
    vars: dict[str, Any] = field(default_factory=dict)
    asserts: list[dict[str, Any]] = field(default_factory=list)
    prompts: list[str] | None = None
    providers: list[str] | None = None
    threshold: float | None = None
    skip: bool = False


@dataclass
class Config:
    path: Path
    description: str
    providers: list[dict[str, Any]]
    prompts: list[Prompt]
    tests: list[TestCase]
    concurrency: int = 4
    judge: str | None = None

    @property
    def base_dir(self) -> Path:
        return self.path.parent


TOP_KEYS = {"description", "providers", "prompts", "defaults", "tests", "concurrency"}
DEFAULT_KEYS = {"vars", "assert", "judge", "threshold"}
TEST_KEYS = {"name", "description", "vars", "assert", "prompt", "prompts", "provider", "providers", "threshold", "skip"}
PROMPT_KEYS = {"id", "template", "file", "system"}


# --- YAML -------------------------------------------------------------------------------------
#
# PyYAML follows YAML 1.1, where `yes`, `no`, `on` and `off` are booleans, `12:30` is the number 750,
# `010` is 8 and `2026-11-12` is a date. In test data those are almost always meant as text, so Verdict
# reads YAML with the YAML 1.2 core rules instead: only true/false are booleans, numbers are decimal
# (or 0x/0o), and dates stay strings. Mappings remember their line, and duplicate keys are an error.


class _Map(dict[Any, Any]):
    line: int | None = None


class _Loader(yaml.SafeLoader):
    pass


_BOOL = "tag:yaml.org,2002:bool"
_INT = "tag:yaml.org,2002:int"
_FLOAT = "tag:yaml.org,2002:float"
_DROP = {_BOOL, _INT, _FLOAT, "tag:yaml.org,2002:timestamp"}
_Loader.yaml_implicit_resolvers = {
    first: [(tag, rx) for tag, rx in resolvers if tag not in _DROP]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_Loader.add_implicit_resolver(_BOOL, re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"), list("tTfF"))
_Loader.add_implicit_resolver(_INT, re.compile(r"^(?:[-+]?[0-9]+|0o[0-7]+|0x[0-9a-fA-F]+)$"), list("-+0123456789"))
_Loader.add_implicit_resolver(
    _FLOAT,
    re.compile(
        r"^(?:[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))$"
    ),
    list("-+0123456789."),
)


def _int(loader: yaml.SafeLoader, node: yaml.ScalarNode) -> int:
    text = str(loader.construct_scalar(node))
    return int(text, 0) if text.startswith(("0o", "0x")) else int(text, 10)


def _map(loader: yaml.SafeLoader, node: yaml.MappingNode) -> _Map:
    seen: set[str] = set()
    for key_node, _ in node.value:
        if isinstance(key_node, yaml.ScalarNode) and key_node.tag != "tag:yaml.org,2002:merge":
            if key_node.value in seen:
                raise yaml.constructor.ConstructorError(
                    None, None, f"duplicate key {key_node.value!r}", key_node.start_mark
                )
            seen.add(key_node.value)
    out = _Map(loader.construct_mapping(node, deep=True))
    out.line = node.start_mark.line + 1
    return out


_Loader.add_constructor(_INT, _int)
_Loader.add_constructor("tag:yaml.org,2002:map", _map)


def load_yaml(text: str, name: str) -> Any:
    """Parse YAML with Verdict's rules (see above), naming the file and line in any error."""
    try:
        return yaml.load(text, Loader=_Loader)  # a SafeLoader subclass: no arbitrary objects
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        problem = getattr(e, "problem", None) or str(e)
        where = f"{name}:{mark.line + 1}" if mark is not None else name
        raise ConfigError(f"{where}: {problem}") from e


# --- locations --------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Loc:
    """Where a value came from, for errors: ``verdict.yaml:23: tests[2] (refund policy).assert[0]: ...``."""

    file: str
    line: int | None = None
    path: str = ""

    def at(self, sub: str, node: Any = None) -> _Loc:
        line = getattr(node, "line", None) or self.line
        return _Loc(self.file, line, f"{self.path}{sub}" if sub.startswith(("[", ".")) else sub)

    def error(self, message: str) -> ConfigError:
        where = f"{self.file}:{self.line}" if self.line else self.file
        return ConfigError(f"{where}: {self.path}: {message}" if self.path else f"{where}: {message}")


def _suggest(word: Any, choices: Iterable[str]) -> str:
    close = difflib.get_close_matches(str(word), sorted(choices), n=1)
    return f"; did you mean {close[0]!r}?" if close else ""


def _check_keys(raw: dict[str, Any], allowed: set[str], loc: _Loc, what: str) -> None:
    for key in raw:
        if str(key).startswith("x-"):  # room for YAML anchors and your own notes
            continue
        if key not in allowed:
            raise loc.error(f"unknown {what} setting {key!r}{_suggest(key, allowed)}")


def _mapping(value: Any, loc: _Loc, what: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise loc.error(f"{what} should be a mapping, not {_kind(value)}")
    return value


def _number(value: Any, loc: _Loc, what: str, lo: float | None = None, hi: float | None = None) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        raise loc.error(f"{what} should be a number, not {value!r}")
    if (lo is not None and value < lo) or (hi is not None and value > hi):
        bounds = f"from {lo:g} to {hi:g}" if lo is not None and hi is not None else f"at least {lo:g}"
        raise loc.error(f"{what} should be {bounds}, not {value!r}")
    return float(value)


def _positive_int(value: Any, loc: _Loc, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise loc.error(f"{what} should be a whole number of at least 1, not {value!r}")
    return value


def _kind(value: Any) -> str:
    if isinstance(value, dict):
        return "a mapping"
    if isinstance(value, list):
        return "a list"
    return "text" if isinstance(value, str) else type(value).__name__


# --- loading ----------------------------------------------------------------------------------


def load(path: str | Path) -> Config:
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError as e:
        raise ConfigError(f"{path} not found; `verdict init` writes a starter config") from e
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError(f"can't read {path}: {e}") from e
    raw = load_yaml(text, path.name) or {}
    if not isinstance(raw, dict):
        raise ConfigError(f"{path.name}: expected a mapping at the top level")
    return parse(raw, path)


def parse(raw: dict[str, Any], path: Path) -> Config:
    base = path.parent
    top = _Loc(path.name, getattr(raw, "line", None))
    _check_keys(raw, TOP_KEYS, top, "top-level")
    providers = _providers(raw.get("providers"), top)
    prompts = _prompts(raw.get("prompts"), base, top)
    known_prompts = {p.id for p in prompts}
    known_providers = {p["id"] for p in providers}

    dloc = top.at("defaults", raw.get("defaults"))
    defaults = _mapping(raw.get("defaults"), dloc, "defaults")
    _check_keys(defaults, DEFAULT_KEYS, dloc, "defaults")
    default_vars = _mapping(defaults.get("vars"), dloc.at(".vars"), "vars")
    default_asserts = _asserts(defaults.get("assert"), dloc.at(".assert"), base, known_providers)
    default_threshold = _number(defaults.get("threshold"), dloc, "threshold", 0, 1)
    judge = defaults.get("judge")
    if judge is not None and judge not in known_providers:
        raise dloc.error(f"judge names unknown provider {judge!r}{_suggest(judge, known_providers)}")

    tests: list[TestCase] = []
    for i, (item, loc) in enumerate(_expand_tests(raw.get("tests"), base, top)):
        if not isinstance(item, dict):
            raise loc.error(f"expected a test (a mapping), not {_kind(item)}")
        _check_keys(item, TEST_KEYS, loc, "test")
        vars_ = {**default_vars, **_mapping(item.get("vars"), loc, "vars")}
        name = str(item.get("name") or item.get("description") or _auto_name(vars_, i))
        tloc = _Loc(loc.file, loc.line, f"{loc.path} ({name})")
        skip = item.get("skip", False)
        if not isinstance(skip, bool):
            raise tloc.error(f"skip should be true or false, not {skip!r}")
        threshold = _number(item.get("threshold"), tloc, "threshold", 0, 1)
        test = TestCase(
            name=name,
            vars=vars_,
            asserts=default_asserts + _asserts(item.get("assert"), tloc.at(".assert"), base, known_providers),
            prompts=_ids(item.get("prompts") or item.get("prompt"), tloc, "prompts"),
            providers=_ids(item.get("providers") or item.get("provider"), tloc, "providers"),
            threshold=threshold if threshold is not None else default_threshold,
            skip=skip,
        )
        for pid in test.prompts or []:
            if pid not in known_prompts:
                raise tloc.error(f"unknown prompt {pid!r}{_suggest(pid, known_prompts)}")
        for pid in test.providers or []:
            if pid not in known_providers:
                raise tloc.error(f"unknown provider {pid!r}{_suggest(pid, known_providers)}")
        tests.append(test)
    if not tests:
        raise top.error("no tests found; add some under tests:")
    names = [t.name for t in tests]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        raise top.error(f"test names must be unique (results are matched by name): {', '.join(dupes)}")
    return Config(
        path=path,
        description=str(raw.get("description") or ""),
        providers=providers,
        prompts=prompts,
        tests=tests,
        concurrency=_positive_int(raw.get("concurrency", 4), top, "concurrency"),
        judge=judge,
    )


def _providers(raw: Any, top: _Loc) -> list[dict[str, Any]]:
    from .providers import TYPES

    loc = top.at("providers", raw)
    if not raw:
        raise loc.error("add at least one provider")
    if isinstance(raw, dict):
        raw = [{"id": k, **_mapping(v, loc.at(f".{k}", v), str(k))} for k, v in raw.items()]
    if not isinstance(raw, list):
        raise loc.error("providers should be a list")
    out = []
    for i, p in enumerate(raw):
        ploc = loc.at(f"[{i}]", p)
        if isinstance(p, str):
            p = {"id": p, "type": p}
        if not isinstance(p, dict):
            raise ploc.error(f"expected a provider (a mapping), not {_kind(p)}")
        kind = p.get("type", "openai")
        if kind not in TYPES:
            raise ploc.error(f"unknown provider type {kind!r}{_suggest(kind, TYPES)} (use {', '.join(TYPES)})")
        _check_keys(p, TYPES[kind].SETTINGS, ploc, f"{kind} provider")
        if "concurrency" in p:
            _positive_int(p["concurrency"], ploc, "concurrency")
        for flag in ("cache", "judge_only"):
            if flag in p and not isinstance(p[flag], bool):
                raise ploc.error(f"{flag} should be true or false, not {p[flag]!r}")
        if "timeout" in p:
            _number(p["timeout"], ploc, "timeout", 0.001)
        if "retries" in p and (isinstance(p["retries"], bool) or not isinstance(p["retries"], int) or p["retries"] < 0):
            raise ploc.error(f"retries should be a whole number, 0 or more, not {p['retries']!r}")
        for key in ("headers", "extra_body", "env", "replies"):
            if p.get(key) is not None and not isinstance(p[key], dict):
                raise ploc.error(f"{key} should be a mapping, not {_kind(p[key])}")
        if p.get("cwd") is not None and not isinstance(p["cwd"], str):
            raise ploc.error(f"cwd should be text, not {_kind(p['cwd'])}")
        p = dict(p)
        p.setdefault("id", kind + (f"-{p['model']}" if p.get("model") else ""))
        p["id"] = str(p["id"])
        out.append(p)
    ids = [p["id"] for p in out]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        raise loc.error(f"provider ids must be unique: {', '.join(dupes)}")
    return out


def _prompts(raw: Any, base: Path, top: _Loc) -> list[Prompt]:
    loc = top.at("prompts", raw)
    if not raw:
        return [Prompt("default", "{{ prompt }}")]
    if isinstance(raw, (str, dict)):
        raw = [raw]
    if not isinstance(raw, list):
        raise loc.error("prompts should be a list")
    out = []
    for i, p in enumerate(raw):
        ploc = loc.at(f"[{i}]", p)
        if isinstance(p, str):
            out.append(Prompt(f"prompt{i + 1}" if len(raw) > 1 else "default", _maybe_file(p, base, ploc)))
            continue
        if not isinstance(p, dict):
            raise ploc.error(f"expected a prompt (text or a mapping), not {_kind(p)}")
        _check_keys(p, PROMPT_KEYS, ploc, "prompt")
        if ("template" in p) == ("file" in p):
            raise ploc.error("needs either template or file")
        template = _read(base / str(p["file"]), ploc) if "file" in p else p["template"]
        if not isinstance(template, str):
            raise ploc.error(f"template should be text, not {_kind(template)}")
        system = p.get("system")
        if system is not None and not isinstance(system, str):
            raise ploc.error(f"system should be text, not {_kind(system)}")
        if isinstance(system, str):
            system = _maybe_file(system, base, ploc)
        out.append(Prompt(str(p.get("id", f"prompt{i + 1}")), template, system))
    ids = [p.id for p in out]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        raise loc.error(f"prompt ids must be unique: {', '.join(dupes)}")
    return out


def _maybe_file(value: str, base: Path, loc: _Loc) -> str:
    return _read(base / value[len("file://") :], loc) if value.startswith("file://") else value


def _read(path: Path, loc: _Loc) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as e:
        raise loc.error(f"can't read {path}: {e}") from e


def _asserts(raw: Any, loc: _Loc, base: Path, providers: set[str]) -> list[dict[str, Any]]:
    from .assertions import CHECKS, SPEC_KEYS, AssertionConfigError, validate_spec

    if raw is None:
        return []
    if not isinstance(raw, list):
        raise loc.error(f"assert should be a list, not {_kind(raw)}")
    out = []
    for i, a in enumerate(raw):
        aloc = loc.at(f"[{i}]", a)
        if isinstance(a, str):  # shorthand: "contains: refund" or just "is-json"
            kind, _, value = a.partition(":")
            a = {"type": kind.strip()} | ({"value": value.strip()} if value.strip() else {})
        elif isinstance(a, dict) and "type" not in a and len(a) == 1 and next(iter(a)) not in SPEC_KEYS:
            # shorthand: {icontains: refund}
            ((kind, value),) = a.items()
            a = {"type": str(kind), "value": value}
        if isinstance(a, dict) and "type" not in a:
            named = [str(k) for k in a if str(k) not in SPEC_KEYS]
            if len(named) == 1 and named[0].removeprefix("not-") in CHECKS:
                # {judge: rubric, provider: grader}: the shorthand only works on its own
                raise aloc.error(f"with options, write it as type: {named[0]} and value: ...")
        if not isinstance(a, dict) or not a.get("type"):
            raise aloc.error("every assertion needs a type")
        a = dict(a)
        a["type"] = str(a["type"]).strip()
        try:
            validate_spec(a, base)
        except AssertionConfigError as e:
            raise aloc.error(str(e)) from e
        provider = a.get("provider")
        if provider is not None and provider not in providers:
            raise aloc.error(f"unknown provider {provider!r}{_suggest(provider, providers)}")
        out.append(a)
    return out


def _ids(value: Any, loc: _Loc, what: str) -> list[str] | None:
    if value is None:
        return None
    if isinstance(value, str):
        return [value]
    if not isinstance(value, list):
        raise loc.error(f"{what} should be an id or a list of ids")
    return [str(v) for v in value]


def _auto_name(vars_: dict[str, Any], i: int) -> str:
    first = next((str(v) for v in vars_.values() if isinstance(v, str)), "")
    return f"#{i + 1} {' '.join(first.split())[:50]}".strip()


def _expand_tests(raw: Any, base: Path, top: _Loc) -> list[tuple[Any, _Loc]]:
    loc = top.at("tests", raw)
    if raw is None:
        return []
    items = raw if isinstance(raw, list) else [raw]
    out: list[tuple[Any, _Loc]] = []
    for i, item in enumerate(items):
        if isinstance(item, str) and item.startswith("file://"):
            out += _tests_from_file(base / item[len("file://") :], loc.at(f"[{i}]"))
        else:
            out.append((item, loc.at(f"[{i}]", item)))
    return out


def _tests_from_file(path: Path, loc: _Loc) -> list[tuple[Any, _Loc]]:
    """CSV: one test per row; columns are vars, except ``__name``, ``__expected`` and ``__assert``.

    ``__expected`` adds an ``icontains`` check; ``__assert`` holds assertions as a JSON list or as
    ``type:value`` shorthand separated by `` | ``.
    """
    text = _read(path, loc)
    name = path.name
    if path.suffix in (".yaml", ".yml"):
        data = load_yaml(text, name) or []
        rows = data if isinstance(data, list) else [data]
        return [(row, _Loc(name, getattr(row, "line", None), f"[{i}]")) for i, row in enumerate(rows)]
    if path.suffix == ".jsonl":
        out: list[tuple[Any, _Loc]] = []
        for n, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                out.append((json.loads(line), _Loc(name, n)))
            except json.JSONDecodeError as e:
                raise _Loc(name, n).error(f"not JSON: {e}") from e
        return out
    if path.suffix != ".csv":
        raise loc.error(f"{name}: tests files can be .csv, .yaml, .yml or .jsonl")
    tests: list[tuple[Any, _Loc]] = []
    # Read from a stream, not split lines, so quoted cells can hold line breaks.
    reader = csv.DictReader(io.StringIO(text, newline=""))
    start = 2  # the header is line 1
    for row in reader:
        rloc = _Loc(name, start)
        start = reader.line_num + 1
        if None in row:
            raise rloc.error("this row has more cells than the header")
        vars_ = {k: ("" if v is None else v) for k, v in row.items() if k and not k.startswith("__")}
        asserts: list[Any] = []
        if row.get("__expected"):
            asserts.append({"type": "icontains", "value": row["__expected"]})
        spec = (row.get("__assert") or "").strip()
        if spec.startswith("["):
            try:
                asserts += json.loads(spec)
            except json.JSONDecodeError as e:
                raise rloc.error(f"__assert is not a JSON list: {e}") from e
        elif spec:
            asserts += [s.strip() for s in spec.split(" | ") if s.strip()]
        test: dict[str, Any] = {"vars": vars_, "assert": asserts}
        if row.get("__name"):
            test["name"] = row["__name"]
        tests.append((test, rloc))
    return tests


STARTER = """\
# Verdict: tests for prompts and agents. Run with `verdict run`.
# Reference: https://github.com/ryanputraa/rb-verdict#configuration
description: Support bot answers

providers:
  # Any OpenAI-compatible endpoint. This one is Ollama on your machine: free and local.
  # Leave base_url out to use $OPENAI_BASE_URL, or else the OpenAI API (with $OPENAI_API_KEY).
  - id: local
    type: openai
    base_url: http://localhost:11434/v1
    model: llama3.2
    temperature: 0

  # Any program that reads the prompt on stdin and prints an answer:
  # - id: my-agent
  #   type: command
  #   command: ["python", "agent.py"]

prompts:
  - id: support
    system: You are the support assistant for {{ shop }}. Answer in at most three sentences.
    template: "Customer: {{ question }}"

defaults:
  vars:
    shop: Toko Kopi Senja
  assert:
    - type: max-length
      value: 600
    - type: not-refusal

tests:
  - name: opening hours
    vars:
      question: When are you open on Sunday?
    assert:
      - type: icontains-any
        value: ["sunday", "minggu"]

  - name: refund policy
    vars:
      question: Can I return a bag of coffee I already opened?
    assert:
      - type: icontains-any
        value: ["unopened", "sealed", "can't", "cannot"]
      - type: not-icontains
        value: as an AI
"""
