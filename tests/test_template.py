import pytest

from uji.template import TemplateError, render, render_deep


def test_fills_placeholders():
    vars_ = {"name": "Sari", "user": {"city": "Bandung"}, "items": ["kopi", "teh"], "n": 3}
    assert render("Hi {{name}} from {{ user.city }}", vars_) == "Hi Sari from Bandung"
    assert render("{{ items | json }} / {{ items.1 }} / {{ n }}", vars_) == '["kopi", "teh"] / teh / 3'
    assert render("{{ name | upper }}{{ name|lower }}", vars_) == "SARIsari"
    assert render("no placeholders {single} braces", vars_) == "no placeholders {single} braces"


def test_missing_values_are_errors():
    with pytest.raises(TemplateError, match="missing"):
        render("{{ missing }}", {})
    with pytest.raises(TemplateError):
        render("{{ user.age }}", {"user": {}})


def test_render_deep():
    assert render_deep({"a": ["{{x}}", 1, {"b": "{{x}}!"}]}, {"x": "y"}) == {"a": ["y", 1, {"b": "y!"}]}
