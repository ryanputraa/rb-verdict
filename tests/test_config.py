from pathlib import Path

import pytest

from uji.config import STARTER, ConfigError, load, parse


def write(tmp_path, text, name="uji.yaml"):
    path = tmp_path / name
    path.write_text(text)
    return path


def test_starter_config_loads(tmp_path):
    config = load(write(tmp_path, STARTER))
    assert [p["id"] for p in config.providers] == ["local"]
    assert config.prompts[0].system.startswith("You are the support assistant")
    assert [t.name for t in config.tests] == ["opening hours", "refund policy"]
    # defaults come first, then the test's own
    assert [a["type"] for a in config.tests[0].asserts] == ["max-length", "not-refusal", "icontains-any"]
    assert config.tests[0].vars["shop"] == "Toko Kopi Senja"


def test_shorthand_and_files(tmp_path):
    (tmp_path / "prompt.txt").write_text("Translate to Indonesian: {{ text }}")
    (tmp_path / "cases.csv").write_text(
        "__name,text,__expected,__assert\n"
        "greeting,Good morning,selamat pagi,max-length:40 | not-refusal\n"
        ",Thank you,terima kasih,\n"
    )
    (tmp_path / "more.yaml").write_text("- name: from yaml\n  vars: {text: Hello}\n")
    config = load(
        write(
            tmp_path,
            """
providers:
  echo: {type: echo}
prompts:
  - file://prompt.txt
tests:
  - file://cases.csv
  - file://more.yaml
  - vars: {text: Good night}
    assert: ["icontains: malam"]
""",
        )
    )
    assert config.prompts[0].template == "Translate to Indonesian: {{ text }}"
    names = [t.name for t in config.tests]
    assert names == ["greeting", "#2 Thank you", "from yaml", "#4 Good night"]
    assert config.tests[0].asserts == [
        {"type": "icontains", "value": "selamat pagi"},
        {"type": "max-length", "value": "40"},
        {"type": "not-refusal"},
    ]
    assert config.tests[3].asserts == [{"type": "icontains", "value": "malam"}]


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("tests: [{vars: {}}]", "provider"),
        ("providers: [echo]\ntests: []", "no tests"),
        ("providers: [echo]\ntests: [{name: a}, {name: a}]", "unique"),
        ("providers: [echo]\ntests: [{name: a, prompt: nope}]", "unknown prompt"),
        ("providers: [echo]\ntests: [{name: a, provider: nope}]", "unknown provider"),
        ("providers: [echo]\ntests: [{name: a, assert: [{value: 1}]}]", "needs a type"),
        ("providers: [echo]\ndefaults: {judge: nope}\ntests: [{name: a}]", "judge"),
        ("providers: [echo]\ntests: [file://missing.csv]", "can't read"),
    ],
)
def test_errors(tmp_path, text, message):
    with pytest.raises(ConfigError, match=message):
        load(write(tmp_path, text))


def test_missing_file():
    with pytest.raises(ConfigError, match="uji init"):
        load("/nonexistent/uji.yaml")


def test_default_prompt_passes_the_prompt_var():
    config = parse({"providers": ["echo"], "tests": [{"vars": {"prompt": "hi"}}]}, Path("x/uji.yaml"))
    assert config.prompts[0].template == "{{ prompt }}"
    assert config.base_dir == Path("x")


def test_single_key_assertion_shorthand(tmp_path):
    config = load(write(tmp_path, "providers: [echo]\ntests:\n  - name: a\n    assert:\n      - icontains: halo\n"))
    assert config.tests[0].asserts == [{"type": "icontains", "value": "halo"}]


def test_example_configs_load():
    root = Path(__file__).parent.parent / "examples"
    for path in root.glob("*/uji.yaml"):
        assert load(path).tests, path
