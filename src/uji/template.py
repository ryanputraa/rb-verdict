"""``{{ name }}`` placeholders, nothing more, so prompts stay readable and nothing in them runs.

- ``{{ name }}``, ``{{ user.name }}`` and ``{{ items.0 }}`` look a value up.
- ``{{ items | json }}``, ``| upper``, ``| lower`` and ``| trim`` change it; filters chain left to right.
- ``\\{{ name }}`` writes a literal ``{{ name }}``.
- Braces that don't look like a placeholder (``{"a": {"b": 1}}``, ``{{ 1 + 1 }}``) are left alone.

Values are inserted once: a value that itself contains ``{{ ... }}`` is not expanded again.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

_PLACEHOLDER = re.compile(r"(\\?)\{\{\s*([A-Za-z_][\w.]*)\s*((?:\|\s*[A-Za-z_]\w*\s*)*)\}\}")


class TemplateError(ValueError):
    pass


def _text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


FILTERS: dict[str, Callable[[Any], Any]] = {
    "json": lambda v: json.dumps(v, ensure_ascii=False),
    "upper": lambda v: _text(v).upper(),
    "lower": lambda v: _text(v).lower(),
    "trim": lambda v: _text(v).strip(),
}


def lookup(variables: dict[str, Any], dotted: str) -> Any:
    value: Any = variables
    for part in dotted.split("."):
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.isdecimal() and part.isascii() and int(part) < len(value):
            value = value[int(part)]
        else:
            raise TemplateError(f"no value for {{{{ {dotted} }}}}")
    return value


def _filters(spec: str) -> list[str]:
    names = [f.strip() for f in spec.split("|") if f.strip()]
    for name in names:
        if name not in FILTERS:
            raise TemplateError(f"unknown filter {name!r} (use {', '.join(FILTERS)})")
    return names


def _value(match: re.Match[str], variables: dict[str, Any]) -> Any:
    value = lookup(variables, match.group(2))
    for name in _filters(match.group(3)):
        value = FILTERS[name](value)
    return value


def render(template: str, variables: dict[str, Any]) -> str:
    """Fill ``{{ name }}``, ``{{ user.name }}`` and ``{{ items | json }}`` from ``variables``.

    A missing variable is an error rather than an empty string, because a prompt with a hole in it
    gives a misleading test result.
    """

    def fill(match: re.Match[str]) -> str:
        if match.group(1):  # \{{ name }} is a literal
            return match.group(0)[1:]
        return _text(_value(match, variables))

    return _PLACEHOLDER.sub(fill, template)


def render_deep(value: Any, variables: dict[str, Any]) -> Any:
    """Render every string inside lists and dicts (for assertion values that use variables).

    A string that is exactly one placeholder with no filter, such as ``"{{ qty }}"``, becomes the
    value itself, so ``equals: "{{ qty }}"`` compares with the number 2 rather than the text "2".
    """
    if isinstance(value, str):
        whole = _PLACEHOLDER.fullmatch(value.strip())
        if whole and not whole.group(1) and not whole.group(3).strip():
            return lookup(variables, whole.group(2))
        return render(value, variables)
    if isinstance(value, list):
        return [render_deep(v, variables) for v in value]
    if isinstance(value, dict):
        return {k: render_deep(v, variables) for k, v in value.items()}
    return value


def has_placeholder(value: Any) -> bool:
    """Whether a config value will only be known once the variables are filled in."""
    if isinstance(value, str):
        return any(not m.group(1) for m in _PLACEHOLDER.finditer(value))
    if isinstance(value, list):
        return any(has_placeholder(v) for v in value)
    if isinstance(value, dict):
        return any(has_placeholder(v) for v in value.values())
    return False
