"""``{{ name }}`` placeholders, nothing more, so prompts stay readable and nothing in them runs."""

from __future__ import annotations

import json
import re
from typing import Any

_PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_][\w.]*)\s*(?:\|\s*(json|upper|lower|trim))?\s*\}\}")


class TemplateError(ValueError):
    pass


def lookup(variables: dict[str, Any], dotted: str) -> Any:
    value: Any = variables
    for part in dotted.split("."):
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        else:
            raise TemplateError(f"no value for {{{{ {dotted} }}}}")
    return value


def render(template: str, variables: dict[str, Any]) -> str:
    """Fill ``{{ name }}``, ``{{ user.name }}`` and ``{{ items | json }}`` from ``variables``.

    A missing variable is an error rather than an empty string, because a prompt with a hole in it
    gives a misleading test result.
    """

    def fill(match: re.Match[str]) -> str:
        value = lookup(variables, match.group(1))
        filt = match.group(2)
        if filt == "json":
            return json.dumps(value, ensure_ascii=False)
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        if filt == "upper":
            return text.upper()
        if filt == "lower":
            return text.lower()
        if filt == "trim":
            return text.strip()
        return text

    return _PLACEHOLDER.sub(fill, template)


def render_deep(value: Any, variables: dict[str, Any]) -> Any:
    """Render every string inside lists and dicts (for assertion values that use variables)."""
    if isinstance(value, str):
        return render(value, variables)
    if isinstance(value, list):
        return [render_deep(v, variables) for v in value]
    if isinstance(value, dict):
        return {k: render_deep(v, variables) for k, v in value.items()}
    return value
