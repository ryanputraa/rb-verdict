import re

import pytest

from rb_verdict.jsonschema import SchemaError, check_schema, validate

SCHEMA = {
    "type": "object",
    "required": ["name", "price", "tags"],
    "additionalProperties": False,
    "properties": {
        "name": {"type": "string", "minLength": 2},
        "price": {"type": "integer", "minimum": 0},
        "tags": {"type": "array", "items": {"type": "string", "enum": ["hot", "cold"]}, "maxItems": 2},
        "note": {"type": ["string", "null"]},
    },
}


def test_valid():
    assert validate({"name": "Kopi", "price": 18000, "tags": ["hot"], "note": None}, SCHEMA) == []


def test_reports_every_problem_with_a_path():
    problems = validate({"name": "K", "price": -1, "tags": ["warm", "hot", "cold"], "extra": 1}, SCHEMA)
    assert "$.name: shorter than 2 characters" in problems
    assert "$.price: below 0" in problems
    assert "$.tags: more than 2 items" in problems
    assert any(p.startswith('$.tags[0]: "warm" is not one of') for p in problems)
    assert "$: unexpected 'extra'" in problems


def test_types():
    assert validate(True, {"type": "integer"}) == ["$: expected integer, got boolean"]
    assert validate(1.5, {"type": "number"}) == []
    assert validate("x", {"anyOf": [{"type": "integer"}, {"type": "string"}]}) == []
    assert validate(3, {"not": {"type": "integer"}}) != []
    assert validate({}, {"required": ["a"]}) == ["$: missing 'a'"]
    assert validate("ab", {"pattern": "^a"}) == []


def test_integers_and_strict_equality():
    assert validate(1.0, {"type": "integer"}) == []  # JSON Schema: 1.0 is an integer
    assert validate(1.5, {"type": "integer"}) != []
    # Python's True == 1 used to make these pass
    assert validate(True, {"const": 1}) != []
    assert validate(False, {"enum": [0, 1]}) != []
    assert validate(1, {"enum": [True]}) != []
    assert validate(2.0, {"const": 2}) == []
    assert validate({"a": [1]}, {"const": {"a": [1.0]}}) == []


def test_refs_and_defs():
    schema = {
        "$defs": {"item": {"type": "object", "required": ["qty"], "properties": {"qty": {"type": "integer"}}}},
        "definitions": {"name": {"type": "string", "minLength": 1}},
        "type": "object",
        "properties": {
            "items": {"type": "array", "items": {"$ref": "#/$defs/item"}},
            "name": {"$ref": "#/definitions/name"},
        },
    }
    assert validate({"items": [{"qty": 1}], "name": "x"}, schema) == []
    assert validate({"items": [{"qty": "1"}], "name": ""}, schema) == [
        "$.items[0].qty: expected integer, got string",
        "$.name: shorter than 1 characters",
    ]
    tree = {"type": "object", "properties": {"kids": {"type": "array", "items": {"$ref": "#"}}}, "required": ["kids"]}
    assert validate({"kids": [{"kids": []}]}, tree) == []
    assert validate({"kids": [{}]}, tree) == ["$.kids[0]: missing 'kids'"]
    with pytest.raises(SchemaError, match="loops"):
        validate(1, {"$defs": {"a": {"$ref": "#/$defs/a"}}, "$ref": "#/$defs/a"})


def test_combinators_and_conditionals():
    one = {"oneOf": [{"type": "integer"}, {"type": "number", "minimum": 0}]}
    assert validate(1.5, one) == []
    assert validate(-1.5, one) == ["$: matches 0 of oneOf, needs exactly 1"]
    assert validate(3, one) == ["$: matches 2 of oneOf, needs exactly 1"]
    cond = {
        "if": {"properties": {"kind": {"const": "card"}}},
        "then": {"required": ["last4"]},
        "else": {"required": ["bank"]},
    }
    assert validate({"kind": "card", "last4": "1234"}, cond) == []
    assert validate({"kind": "card"}, cond) == ["$: missing 'last4'"]
    assert validate({"kind": "transfer"}, cond) == ["$: missing 'bank'"]
    assert validate("x", False) == ["$: no value is allowed here"]
    assert validate("x", True) == []


def test_numbers():
    assert validate(5, {"exclusiveMinimum": 5}) == ["$: not above 5"]
    assert validate(5, {"minimum": 5, "exclusiveMinimum": True}) == ["$: not above 5"]  # draft-04
    assert validate(10, {"exclusiveMaximum": 10}) == ["$: not below 10"]
    assert validate(0.3, {"multipleOf": 0.1}) == []  # 0.3 / 0.1 is 2.9999999999999996
    assert validate(0.35, {"multipleOf": 0.1}) == ["$: not a multiple of 0.1"]


def test_objects_and_arrays():
    obj = {
        "type": "object",
        "properties": {"id": {"type": "integer"}},
        "patternProperties": {"^x-": {"type": "string"}},
        "additionalProperties": False,
        "propertyNames": {"maxLength": 6},
        "dependentRequired": {"card": ["expiry"]},
        "minProperties": 1,
    }
    assert validate({"id": 1, "x-a": "ok"}, obj) == []
    problems = validate({"x-a": 1, "other": 1, "card": 1}, obj)
    assert "$['x-a']: expected string, got integer" in problems
    assert "$: unexpected 'other'" in problems
    assert "$: 'card' needs 'expiry'" in problems
    assert validate({"toolongname": 1}, {"propertyNames": {"maxLength": 6}}) == [
        "$: property name 'toolongname' is not allowed"
    ]
    arr = {"prefixItems": [{"type": "string"}, {"type": "integer"}], "items": False, "uniqueItems": True}
    assert validate(["a", 1], arr) == []
    assert validate(["a", "b", 3], arr) == ["$[1]: expected integer, got string", "$[2]: no value is allowed here"]
    assert validate([1, 1.0], {"uniqueItems": True}) == ["$[1]: repeats an earlier item"]
    assert validate([1, True], {"uniqueItems": True}) == []
    tup = {"items": [{"type": "string"}], "additionalItems": False}  # draft-07 tuple form
    assert validate(["a", "b"], tup) == ["$[1]: no value is allowed here"]
    has = {"contains": {"type": "integer"}, "minContains": 2}
    assert validate(["a", 1], has) == ["$: 1 items match contains, needs at least 2"]


def test_check_schema_rejects_what_it_would_misread():
    check_schema({"type": "object", "properties": {"a": {"$ref": "#/$defs/x"}}, "$defs": {"x": True}})
    for bad, message in [
        ({"type": "obect"}, "unknown type"),
        ({"requird": ["a"]}, "unsupported keyword 'requird'"),
        ({"$ref": "https://example.com/s.json"}, "within the schema"),
        ({"properties": {"a": {"maxLenght": 3}}}, r"#/properties/a: unsupported keyword"),
        ({"pattern": "("}, "bad pattern"),
        ({"anyOf": []}, "non-empty list"),
        ([], "mapping or a boolean"),
    ]:
        with pytest.raises(SchemaError, match=message):
            check_schema(bad)


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        ({"required": "total"}, "#/required: should be a list of property names"),
        ({"required": [1]}, "list of property names"),
        ({"dependentRequired": {"a": "b"}}, "dependentRequired"),
        ({"minLength": "3"}, "#/minLength: should be a whole number"),
        ({"maxItems": -1}, "maxItems: should be a whole number"),
        ({"minProperties": True}, "whole number"),
        ({"maxContains": 1.5}, "whole number"),
        ({"minimum": "0"}, "#/minimum: should be a number"),
        ({"exclusiveMaximum": "9"}, "exclusiveMaximum: should be a number"),
        ({"multipleOf": 0}, "multipleOf: should be a number above 0"),
        ({"uniqueItems": "yes"}, "uniqueItems: should be true or false"),
        ({"properties": {"a": {"minLength": "2"}}}, "#/properties/a/minLength"),
        ({"items": [{"type": "nope"}]}, "unknown type"),
        ({"patternProperties": {"(": {}}}, "bad pattern"),
        ({"properties": []}, "should be a mapping"),
        ({"enum": "a"}, "should be a list"),
        ({"type": ["string", {"x": 1}]}, "unknown type"),
        ({"type": {}}, "unknown type"),
    ],
)
def test_check_schema_rejects_keyword_values_of_the_wrong_type(bad, message):
    # `required: total` used to be read letter by letter, and `minLength: "3"` crashed mid-run.
    with pytest.raises(SchemaError, match=re.escape(message) if "/" in message else message):
        check_schema(bad)


def test_check_schema_accepts_draft_04_flags_and_both_tuple_forms():
    check_schema({"minimum": 0, "exclusiveMinimum": True, "maximum": 1.5, "exclusiveMaximum": 2})
    check_schema({"items": [{"type": "string"}], "additionalItems": False, "uniqueItems": True})
    check_schema({"prefixItems": [True], "items": False, "minContains": 0, "contains": {}})


def test_validator_edge_cases():
    with pytest.raises(SchemaError, match="can't resolve"):
        validate(1, {"$ref": "#/$defs/missing"})
    with pytest.raises(SchemaError, match="within the schema"):
        validate(1, {"$ref": "other.json#/a"})
    with pytest.raises(SchemaError, match="loops"):
        validate(1, {"$defs": {"a": {"$ref": "#/$defs/a"}}, "$ref": "#/$defs/a"})
    listed = {"$defs": {"list": [{"type": "string"}]}, "$ref": "#/$defs/list/0"}
    assert validate(1, listed) == ["$: expected string, got integer"]
    escaped = {"$defs": {"a/b": {"const": 1}}, "$ref": "#/$defs/a~1b"}
    assert validate(2, escaped) == ["$: expected 1, got 2"]
    assert validate("x", False) == ["$: no value is allowed here"]
    assert validate({"bad key": 1}, {"additionalProperties": {"type": "string"}}) == [
        "$['bad key']: expected string, got integer"
    ]
    assert validate({"a": 1}, {"propertyNames": {"maxLength": 0}}) == ["$: property name 'a' is not allowed"]
    assert validate([1, 1.0], {"uniqueItems": True}) == ["$[1]: repeats an earlier item"]
    assert validate(1e308, {"multipleOf": 1e-308}) == ["$: not a multiple of 1e-308"]
    assert validate(5, {"exclusiveMinimum": 5}) == ["$: not above 5"]
    assert validate(5, {"maximum": 5, "exclusiveMaximum": True}) == ["$: not below 5"]
    assert validate("x" * 100, {"const": "y" * 100})[0].endswith("…")
