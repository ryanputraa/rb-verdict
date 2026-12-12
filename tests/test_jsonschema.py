from uji.jsonschema import validate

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
    assert "$.name: shorter than 2" in problems
    assert "$.price: below 0" in problems
    assert "$.tags: more than 2 items" in problems
    assert any(p.startswith("$.tags[0]: 'warm' is not one of") for p in problems)
    assert "$: unexpected 'extra'" in problems


def test_types():
    assert validate(True, {"type": "integer"}) == ["$: expected integer, got boolean"]
    assert validate(1.5, {"type": "number"}) == []
    assert validate("x", {"anyOf": [{"type": "integer"}, {"type": "string"}]}) == []
    assert validate(3, {"not": {"type": "integer"}}) != []
    assert validate({}, {"required": ["a"]}) == ["$: missing 'a'"]
    assert validate("ab", {"pattern": "^a"}) == []
