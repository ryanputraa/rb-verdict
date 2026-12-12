"""Reading ``uji.yaml``: providers, prompts, defaults and tests (inline or from CSV, YAML or JSONL files)."""

from __future__ import annotations

import csv
import json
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


def load(path: str | Path) -> Config:
    path = Path(path)
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except FileNotFoundError as e:
        raise ConfigError(f"{path} not found; `uji init` writes a starter config") from e
    except yaml.YAMLError as e:
        raise ConfigError(f"{path}: {e}") from e
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: expected a mapping at the top level")
    return parse(raw, path)


def parse(raw: dict[str, Any], path: Path) -> Config:
    base = path.parent
    providers = _providers(raw.get("providers"))
    prompts = _prompts(raw.get("prompts"), base)
    defaults = raw.get("defaults") or {}
    default_vars = defaults.get("vars") or {}
    default_asserts = _asserts(defaults.get("assert") or [], "defaults")
    default_threshold = defaults.get("threshold")

    tests: list[TestCase] = []
    for i, item in enumerate(_expand_tests(raw.get("tests") or [], base)):
        if not isinstance(item, dict):
            raise ConfigError(f"tests[{i}]: expected a mapping")
        vars_ = {**default_vars, **(item.get("vars") or {})}
        name = str(item.get("name") or item.get("description") or _auto_name(vars_, i))
        tests.append(
            TestCase(
                name=name,
                vars=vars_,
                asserts=default_asserts + _asserts(item.get("assert") or [], name),
                prompts=_ids(item.get("prompts") or item.get("prompt")),
                providers=_ids(item.get("providers") or item.get("provider")),
                threshold=item.get("threshold", default_threshold),
                skip=bool(item.get("skip", False)),
            )
        )
    if not tests:
        raise ConfigError("no tests found")
    names = [t.name for t in tests]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        raise ConfigError(f"test names must be unique (results are matched by name): {', '.join(dupes)}")

    known_prompts = {p.id for p in prompts}
    known_providers = {p["id"] for p in providers}
    for t in tests:
        for pid in t.prompts or []:
            if pid not in known_prompts:
                raise ConfigError(f"test {t.name!r} names unknown prompt {pid!r}")
        for pid in t.providers or []:
            if pid not in known_providers:
                raise ConfigError(f"test {t.name!r} names unknown provider {pid!r}")
    judge = defaults.get("judge")
    if judge is not None and judge not in known_providers:
        raise ConfigError(f"defaults.judge names unknown provider {judge!r}")
    return Config(
        path=path,
        description=str(raw.get("description", "")),
        providers=providers,
        prompts=prompts,
        tests=tests,
        concurrency=int(raw.get("concurrency", 4)),
        judge=judge,
    )


def _providers(raw: Any) -> list[dict[str, Any]]:
    if not raw:
        raise ConfigError("add at least one provider")
    if isinstance(raw, dict):
        raw = [{"id": k, **(v or {})} for k, v in raw.items()]
    out = []
    for i, p in enumerate(raw):
        if isinstance(p, str):
            p = {"id": p, "type": p}
        if not isinstance(p, dict):
            raise ConfigError(f"providers[{i}]: expected a mapping")
        p = dict(p)
        p.setdefault("id", p.get("type", "openai") + (f"-{p['model']}" if p.get("model") else ""))
        out.append(p)
    ids = [p["id"] for p in out]
    if len(set(ids)) != len(ids):
        raise ConfigError("provider ids must be unique")
    return out


def _prompts(raw: Any, base: Path) -> list[Prompt]:
    if not raw:
        return [Prompt("default", "{{ prompt }}")]
    if isinstance(raw, (str, dict)):
        raw = [raw]
    out = []
    for i, p in enumerate(raw):
        if isinstance(p, str):
            out.append(Prompt(f"prompt{i + 1}" if len(raw) > 1 else "default", _maybe_file(p, base)))
            continue
        if "template" not in p and "file" not in p:
            raise ConfigError(f"prompts[{i}]: needs template or file")
        template = _read(base / p["file"]) if "file" in p else p["template"]
        system = p.get("system")
        if isinstance(system, str):
            system = _maybe_file(system, base)
        out.append(Prompt(str(p.get("id", f"prompt{i + 1}")), template, system))
    if len({p.id for p in out}) != len(out):
        raise ConfigError("prompt ids must be unique")
    return out


def _maybe_file(value: str, base: Path) -> str:
    return _read(base / value[len("file://") :]) if value.startswith("file://") else value


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as e:
        raise ConfigError(f"can't read {path}: {e}") from e


def _asserts(raw: Any, where: str) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        raise ConfigError(f"{where}: assert should be a list")
    out = []
    for a in raw:
        if isinstance(a, str):  # shorthand: "contains: refund" or just "is-json"
            kind, _, value = a.partition(":")
            a = {"type": kind.strip()} | ({"value": value.strip()} if value else {})
        elif isinstance(a, dict) and "type" not in a and len(a) == 1 and _known(next(iter(a))):
            # shorthand: {icontains: refund}
            ((kind, value),) = a.items()
            a = {"type": str(kind), "value": value}
        if not isinstance(a, dict) or "type" not in a:
            raise ConfigError(f"{where}: every assertion needs a type")
        out.append(a)
    return out


def _known(kind: Any) -> bool:
    from .assertions import CHECKS

    kind = str(kind)
    return (kind[4:] if kind.startswith("not-") else kind) in CHECKS


def _ids(value: Any) -> list[str] | None:
    if value is None:
        return None
    return [value] if isinstance(value, str) else [str(v) for v in value]


def _auto_name(vars_: dict[str, Any], i: int) -> str:
    first = next((str(v) for v in vars_.values() if isinstance(v, str)), "")
    return f"#{i + 1} {first[:50]}".strip()


def _expand_tests(raw: Any, base: Path) -> list[Any]:
    items = raw if isinstance(raw, list) else [raw]
    out: list[Any] = []
    for item in items:
        if isinstance(item, str) and item.startswith("file://"):
            out += _tests_from_file(base / item[len("file://") :])
        else:
            out.append(item)
    return out


def _tests_from_file(path: Path) -> list[dict[str, Any]]:
    """CSV: one test per row; columns are vars, except ``__name``, ``__expected`` and ``__assert``.

    ``__expected`` adds an ``icontains`` check; ``__assert`` holds assertions as JSON or
    ``type:value`` shorthand separated by `` | ``.
    """
    text = _read(path)
    if path.suffix in (".yaml", ".yml"):
        data = yaml.safe_load(text) or []
        return data if isinstance(data, list) else [data]
    if path.suffix == ".jsonl":
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    if path.suffix != ".csv":
        raise ConfigError(f"{path}: tests files can be .csv, .yaml or .jsonl")
    tests = []
    for row in csv.DictReader(text.splitlines()):
        vars_ = {k: v for k, v in row.items() if k and not k.startswith("__")}
        asserts: list[Any] = []
        if row.get("__expected"):
            asserts.append({"type": "icontains", "value": row["__expected"]})
        if row.get("__assert"):
            spec = row["__assert"].strip()
            if spec.startswith("["):
                asserts += json.loads(spec)
            else:
                asserts += [s.strip() for s in spec.split(" | ") if s.strip()]
        test: dict[str, Any] = {"vars": vars_, "assert": asserts}
        if row.get("__name"):
            test["name"] = row["__name"]
        tests.append(test)
    return tests


STARTER = """\
# uji: tests for prompts and agents. Run with `uji run`.
description: Support bot answers

providers:
  # Free and local: change the model to one you have pulled in Ollama.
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
