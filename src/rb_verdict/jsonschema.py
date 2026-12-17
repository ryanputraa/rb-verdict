"""The part of JSON Schema that answer checks need, so Verdict has no extra dependency for it.

Follows draft 2020-12 (and accepts the draft-07 and draft-04 spellings of the same keywords):

- type, enum, const (``true`` is not ``1``; ``1.0`` is an integer)
- properties, required, additionalProperties, patternProperties, propertyNames,
  minProperties, maxProperties, dependentRequired
- items, prefixItems (and draft-07 array-form ``items`` with ``additionalItems``), contains,
  minContains, maxContains, minItems, maxItems, uniqueItems
- minLength, maxLength, pattern
- minimum, maximum, exclusiveMinimum, exclusiveMaximum (number or draft-04 boolean), multipleOf
- allOf, anyOf, oneOf, not, if / then / else
- ``$ref`` to the same document (``#``, ``#/$defs/...``, ``#/definitions/...``), and boolean schemas

Not supported: ``$ref`` to other documents, ``$dynamicRef``, ``unevaluated*`` and ``format`` (which
the spec makes optional). An unsupported keyword is reported by :func:`check_schema` rather than
silently ignored, so a schema never passes an answer because part of it was skipped.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any, TypeGuard
from urllib.parse import unquote

_TYPES = {"object", "array", "string", "boolean", "null", "integer", "number"}

KEYWORDS = {
    "$schema", "$id", "$comment", "$defs", "definitions", "$ref", "$anchor",
    "title", "description", "default", "examples", "deprecated", "readOnly", "writeOnly", "format",
    "contentEncoding", "contentMediaType",
    "type", "enum", "const",
    "properties", "required", "additionalProperties", "patternProperties", "propertyNames",
    "minProperties", "maxProperties", "dependentRequired",
    "items", "prefixItems", "additionalItems", "contains", "minContains", "maxContains",
    "minItems", "maxItems", "uniqueItems",
    "minLength", "maxLength", "pattern",
    "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf",
    "allOf", "anyOf", "oneOf", "not", "if", "then", "else",
}  # fmt: skip


class SchemaError(ValueError):
    """The schema itself is wrong or uses something this validator doesn't support."""


def json_equal(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(json_equal(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(json_equal(x, y) for x, y in zip(a, b, strict=True))
    return type(a) is type(b) and bool(a == b)


def _is_number(value: Any) -> TypeGuard[int | float]:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_type(value: Any, name: str) -> bool:
    if name == "integer":
        return (isinstance(value, int) and not isinstance(value, bool)) or (
            isinstance(value, float) and math.isfinite(value) and value.is_integer()
        )
    if name == "number":
        return _is_number(value)
    if name == "object":
        return isinstance(value, dict)
    if name == "array":
        return isinstance(value, list)
    if name == "string":
        return isinstance(value, str)
    if name == "boolean":
        return isinstance(value, bool)
    if name == "null":
        return value is None
    raise SchemaError(f"unknown type {name!r}")


def check_schema(schema: Any, path: str = "#") -> None:
    """Raise :class:`SchemaError` for a schema this validator would misread."""
    if isinstance(schema, bool):
        return
    if not isinstance(schema, dict):
        raise SchemaError(f"{path}: a schema should be a mapping or a boolean")
    for key, sub in schema.items():
        if key not in KEYWORDS:
            raise SchemaError(f"{path}: unsupported keyword {key!r}")
        if key == "type":
            for name in sub if isinstance(sub, list) else [sub]:
                if not isinstance(name, str) or name not in _TYPES:
                    raise SchemaError(f"{path}: unknown type {name!r}")
        elif key == "$ref" and not str(sub).startswith("#"):
            raise SchemaError(f"{path}: only references within the schema are supported, not {sub!r}")
        elif key == "pattern":
            _regex(sub, path)
        elif key in ("properties", "patternProperties", "$defs", "definitions"):
            if not isinstance(sub, dict):
                raise SchemaError(f"{path}/{key}: should be a mapping")
            for name, s in sub.items():
                if key == "patternProperties":
                    _regex(name, path)
                check_schema(s, f"{path}/{key}/{name}")
        elif key in ("allOf", "anyOf", "oneOf", "prefixItems"):
            if not isinstance(sub, list) or not sub:
                raise SchemaError(f"{path}/{key}: should be a non-empty list")
            for i, s in enumerate(sub):
                check_schema(s, f"{path}/{key}/{i}")
        elif key == "items" and isinstance(sub, list):
            for i, s in enumerate(sub):
                check_schema(s, f"{path}/{key}/{i}")
        elif key in ("items", "additionalProperties", "additionalItems", "contains", "propertyNames",
                     "not", "if", "then", "else"):  # fmt: skip
            check_schema(sub, f"{path}/{key}")
        elif key == "enum" and not isinstance(sub, list):
            raise SchemaError(f"{path}/enum: should be a list")
        elif key == "required" and not _strings(sub):
            raise SchemaError(f"{path}/required: should be a list of property names")
        elif key == "dependentRequired" and not (
            isinstance(sub, dict) and all(_strings(names) for names in sub.values())
        ):
            raise SchemaError(f"{path}/dependentRequired: should map property names to lists of names")
        elif key in _COUNTS and not (isinstance(sub, int) and not isinstance(sub, bool) and sub >= 0):
            raise SchemaError(f"{path}/{key}: should be a whole number, 0 or more, not {sub!r}")
        elif key in _BOUNDS and not (_is_number(sub) or (key.startswith("exclusive") and isinstance(sub, bool))):
            raise SchemaError(f"{path}/{key}: should be a number, not {sub!r}")
        elif key == "multipleOf" and not (_is_number(sub) and sub > 0):
            raise SchemaError(f"{path}/multipleOf: should be a number above 0, not {sub!r}")
        elif key == "uniqueItems" and not isinstance(sub, bool):
            raise SchemaError(f"{path}/uniqueItems: should be true or false, not {sub!r}")


_BOUNDS = {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"}  # draft-04 allows a boolean exclusive*
_COUNTS = {
    "minLength",
    "maxLength",
    "minItems",
    "maxItems",
    "minProperties",
    "maxProperties",
    "minContains",
    "maxContains",
}


def _strings(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


def _regex(pattern: Any, path: str) -> re.Pattern[str]:
    try:
        return re.compile(str(pattern))
    except re.error as e:
        raise SchemaError(f"{path}: bad pattern {pattern!r}: {e}") from e


def validate(value: Any, schema: Any, path: str = "$") -> list[str]:
    """Return a list of problems, each starting with where in the value it is; empty means valid."""
    return _Validator(schema).run(value, schema, path)


class _Validator:
    def __init__(self, root: Any):
        self.root = root
        self.depth = 0

    def resolve(self, ref: str) -> Any:
        if not ref.startswith("#"):
            raise SchemaError(f"only references within the schema are supported, not {ref!r}")
        node = self.root
        for part in [p for p in ref[1:].split("/") if p]:
            part = unquote(part).replace("~1", "/").replace("~0", "~")
            if isinstance(node, dict) and part in node:
                node = node[part]
            elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
                node = node[int(part)]
            else:
                raise SchemaError(f"can't resolve $ref {ref!r}")
        return node

    def run(self, value: Any, schema: Any, path: str) -> list[str]:
        if schema is True or schema == {}:
            return []
        if schema is False:
            return [f"{path}: no value is allowed here"]
        if not isinstance(schema, dict):
            raise SchemaError("a schema should be a mapping or a boolean")
        self.depth += 1
        try:
            if self.depth > 100:
                raise SchemaError("$ref loops without end")
            return self._run(value, schema, path)
        finally:
            self.depth -= 1

    def _run(self, value: Any, schema: dict[str, Any], path: str) -> list[str]:
        errors: list[str] = []
        if "$ref" in schema:
            errors += self.run(value, self.resolve(str(schema["$ref"])), path)

        kind = schema.get("type")
        if kind is not None:
            kinds = kind if isinstance(kind, list) else [kind]
            if not any(_is_type(value, k) for k in kinds):
                return errors + [f"{path}: expected {' or '.join(kinds)}, got {_name(value)}"]
        if "const" in schema and not json_equal(value, schema["const"]):
            errors.append(f"{path}: expected {_show(schema['const'])}, got {_show(value)}")
        if "enum" in schema and not any(json_equal(value, option) for option in schema["enum"]):
            errors.append(f"{path}: {_show(value)} is not one of {_show(schema['enum'])}")

        if isinstance(value, dict):
            errors += self._object(value, schema, path)
        if isinstance(value, list):
            errors += self._array(value, schema, path)
        if isinstance(value, str):
            n = len(value)  # code points, as the spec says
            if "minLength" in schema and n < schema["minLength"]:
                errors.append(f"{path}: shorter than {schema['minLength']} characters")
            if "maxLength" in schema and n > schema["maxLength"]:
                errors.append(f"{path}: longer than {schema['maxLength']} characters")
            if "pattern" in schema and not _regex(schema["pattern"], path).search(value):
                errors.append(f"{path}: does not match {schema['pattern']!r}")
        if _is_number(value):
            errors += _numeric(value, schema, path)

        for sub in schema.get("allOf", []):
            errors += self.run(value, sub, path)
        if "anyOf" in schema and not any(not self.run(value, s, path) for s in schema["anyOf"]):
            errors.append(f"{path}: matches none of anyOf")
        if "oneOf" in schema:
            matches = sum(not self.run(value, s, path) for s in schema["oneOf"])
            if matches != 1:
                errors.append(f"{path}: matches {matches} of oneOf, needs exactly 1")
        if "not" in schema and not self.run(value, schema["not"], path):
            errors.append(f"{path}: matches a schema it must not")
        if "if" in schema:
            branch = "then" if not self.run(value, schema["if"], path) else "else"
            if branch in schema:
                errors += self.run(value, schema[branch], path)
        return errors

    def _object(self, value: dict[str, Any], schema: dict[str, Any], path: str) -> list[str]:
        errors: list[str] = []
        props = schema.get("properties", {})
        patterns = {p: _regex(p, path) for p in schema.get("patternProperties", {})}
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{path}: missing {key!r}")
        for key, needs in schema.get("dependentRequired", {}).items():
            if key in value:
                errors += [f"{path}: {key!r} needs {n!r}" for n in needs if n not in value]
        if "minProperties" in schema and len(value) < schema["minProperties"]:
            errors.append(f"{path}: fewer than {schema['minProperties']} properties")
        if "maxProperties" in schema and len(value) > schema["maxProperties"]:
            errors.append(f"{path}: more than {schema['maxProperties']} properties")
        extra = schema.get("additionalProperties", True)
        for key, item in value.items():
            where = f"{path}.{key}" if re.fullmatch(r"[A-Za-z_]\w*", key) else f"{path}[{key!r}]"
            if "propertyNames" in schema and self.run(key, schema["propertyNames"], where):
                errors.append(f"{path}: property name {key!r} is not allowed")
            matched = False
            if key in props:
                matched = True
                errors += self.run(item, props[key], where)
            for pattern, rx in patterns.items():
                if rx.search(key):
                    matched = True
                    errors += self.run(item, schema["patternProperties"][pattern], where)
            if not matched:
                if extra is False:
                    errors.append(f"{path}: unexpected {key!r}")
                elif isinstance(extra, dict):
                    errors += self.run(item, extra, where)
        return errors

    def _array(self, value: list[Any], schema: dict[str, Any], path: str) -> list[str]:
        errors: list[str] = []
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{path}: fewer than {schema['minItems']} items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{path}: more than {schema['maxItems']} items")
        if schema.get("uniqueItems"):
            for i, item in enumerate(value):
                if any(json_equal(item, other) for other in value[:i]):
                    errors.append(f"{path}[{i}]: repeats an earlier item")
                    break
        prefix = schema.get("prefixItems")
        items = schema.get("items")
        rest: Any = items
        if isinstance(items, list):  # draft-07 tuple form
            prefix, rest = items, schema.get("additionalItems", True)
        prefix = prefix or []
        for i, item in enumerate(value):
            sub = prefix[i] if i < len(prefix) else rest
            if sub is not None:
                errors += self.run(item, sub, f"{path}[{i}]")
        if "contains" in schema:
            hits = sum(not self.run(item, schema["contains"], f"{path}[{i}]") for i, item in enumerate(value))
            least, most = schema.get("minContains", 1), schema.get("maxContains")
            if hits < least:
                errors.append(f"{path}: {hits} items match contains, needs at least {least}")
            if most is not None and hits > most:
                errors.append(f"{path}: {hits} items match contains, allows at most {most}")
        return errors


def _numeric(value: float, schema: dict[str, Any], path: str) -> list[str]:
    errors: list[str] = []
    lo, hi = schema.get("minimum"), schema.get("maximum")
    ex_lo, ex_hi = schema.get("exclusiveMinimum"), schema.get("exclusiveMaximum")
    if ex_lo is True:  # draft-04: a flag on minimum
        ex_lo, lo = lo, None
    if ex_hi is True:
        ex_hi, hi = hi, None
    if _is_number(lo) and value < lo:
        errors.append(f"{path}: below {_show(lo)}")
    if _is_number(hi) and value > hi:
        errors.append(f"{path}: above {_show(hi)}")
    if _is_number(ex_lo) and value <= ex_lo:
        errors.append(f"{path}: not above {_show(ex_lo)}")
    if _is_number(ex_hi) and value >= ex_hi:
        errors.append(f"{path}: not below {_show(ex_hi)}")
    step = schema.get("multipleOf")
    if _is_number(step) and step > 0:
        quotient = value / step
        if not math.isfinite(quotient) or not math.isclose(quotient, round(quotient), rel_tol=1e-9, abs_tol=1e-9):
            errors.append(f"{path}: not a multiple of {_show(step)}")
    return errors


def _show(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= 60 else text[:59] + "…"


def _name(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if value is None:
        return "null"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "array"
    return "string" if isinstance(value, str) else type(value).__name__
