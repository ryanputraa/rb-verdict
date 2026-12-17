import pytest

from rb_verdict.template import TemplateError, has_placeholder, render, render_deep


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


def test_unknown_filters_are_errors_not_left_in_the_prompt():
    # Used to stay in the prompt as literal text, so the model saw "{{ name | title }}".
    with pytest.raises(TemplateError, match="unknown filter 'title'"):
        render("Hi {{ name | title }}", {"name": "sari"})


def test_filters_chain():
    assert render("{{ name | trim | upper }}!", {"name": "  sari "}) == "SARI!"
    assert render("{{ tags | json | upper }}", {"tags": ["a"]}) == '["A"]'


def test_escaped_placeholders_and_other_braces_stay_literal():
    assert render(r"Write \{{ name }} literally, {{ name }}", {"name": "Sari"}) == "Write {{ name }} literally, Sari"
    assert render('JSON: {"a": {"b": 1}} and {{ 1 + 1 }}', {}) == 'JSON: {"a": {"b": 1}} and {{ 1 + 1 }}'


def test_values_are_not_expanded_twice():
    # A test value that happens to contain a placeholder must reach the model as written.
    assert render("{{ q }}", {"q": "say {{ secret }}", "secret": "x"}) == "say {{ secret }}"


def test_values_render_as_json_and_list_indexes_need_ascii_digits():
    assert render("{{ a }} {{ b }} {{ c }}", {"a": True, "b": None, "c": 1.5}) == "true null 1.5"
    with pytest.raises(TemplateError):
        render("{{ items.² }}", {"items": ["x", "y", "z"]})


def test_a_whole_placeholder_keeps_its_type_in_assertion_values():
    vars_ = {"qty": 2, "tags": ["hot"], "name": "kopi"}
    assert render_deep({"equals": "{{ qty }}"}, vars_) == {"equals": 2}
    assert render_deep(" {{ tags }} ", vars_) == ["hot"]
    assert render_deep("{{ qty }} cups", vars_) == "2 cups"
    assert render_deep("{{ name | upper }}", vars_) == "KOPI"


def test_has_placeholder():
    assert has_placeholder({"a": ["x {{ y }}"]})
    assert not has_placeholder(r"\{{ y }}")
    assert not has_placeholder(["{a}", 3, None])
