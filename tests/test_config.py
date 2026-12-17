from pathlib import Path

import pytest

from rb_verdict.config import STARTER, ConfigError, load, parse


def write(tmp_path, text, name="verdict.yaml"):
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
    with pytest.raises(ConfigError, match="verdict init"):
        load("/nonexistent/verdict.yaml")


def test_default_prompt_passes_the_prompt_var():
    config = parse({"providers": ["echo"], "tests": [{"vars": {"prompt": "hi"}}]}, Path("x/verdict.yaml"))
    assert config.prompts[0].template == "{{ prompt }}"
    assert config.base_dir == Path("x")


def test_single_key_assertion_shorthand(tmp_path):
    config = load(write(tmp_path, "providers: [echo]\ntests:\n  - name: a\n    assert:\n      - icontains: halo\n"))
    assert config.tests[0].asserts == [{"type": "icontains", "value": "halo"}]


def test_example_configs_load():
    root = Path(__file__).parent.parent / "examples"
    for path in root.glob("*/verdict.yaml"):
        assert load(path).tests, path


BASE = "providers: [echo]\n"


def test_yaml_scalars_follow_yaml_1_2(tmp_path):
    # PyYAML's YAML 1.1 rules turned these into True, 750, 8 and a date, so `contains: yes` or
    # `equals: 2026-11-12` could never pass.
    config = load(
        write(
            tmp_path,
            BASE
            + """
tests:
  - name: a
    vars: {answer: yes, off_word: off, time: 12:30, code: 010, day: 2026-11-12, flag: true, hex: 0x10, n: 1.5e3}
    assert:
      - contains: yes
""",
        )
    )
    test = config.tests[0]
    assert test.vars == {
        "answer": "yes",
        "off_word": "off",
        "time": "12:30",
        "code": 10,
        "day": "2026-11-12",
        "flag": True,
        "hex": 16,
        "n": 1500.0,
    }
    assert test.asserts == [{"type": "contains", "value": "yes"}]


def test_duplicate_keys_are_errors(tmp_path):
    with pytest.raises(ConfigError, match=r"verdict.yaml:5: duplicate key 'vars'"):
        load(write(tmp_path, BASE + "tests:\n  - name: a\n    vars: {q: 1}\n    vars: {q: 2}\n"))


def test_yaml_anchors_and_merge_keys_still_work(tmp_path):
    config = load(
        write(
            tmp_path,
            BASE
            + "x-common: &common {q: hi, shop: Toko}\n"
            + "tests:\n  - name: a\n    vars: {<<: *common, q: halo}\n",
        )
    )
    assert config.tests[0].vars == {"q": "halo", "shop": "Toko"}


@pytest.mark.parametrize(
    ("text", "message"),
    [
        # typos that used to be ignored, so the test ran with no assertions and passed
        (
            BASE + "tests:\n  - name: a\n    asserts: [is-json]\n",
            r"verdict.yaml:3: tests\[0\]: unknown test setting 'asserts'; did you mean 'assert'\?",
        ),
        (BASE + "test:\n  - name: a\n", "unknown top-level setting 'test'; did you mean 'tests'"),
        (
            BASE + "tests:\n  - name: refund\n    assert:\n      - type: contians\n        value: x\n",
            r"verdict.yaml:5: tests\[0\] \(refund\).assert\[0\]: "
            r"unknown assertion type 'contians'; did you mean 'contains'",
        ),
        (BASE + "tests:\n  - name: a\n    assert: [not-is-jsn]\n", "did you mean 'not-is-json'"),
        (BASE + "tests:\n  - name: a\n    assert: [{type: contains, values: x}]\n", "unknown setting 'values'"),
        (BASE + "tests:\n  - name: a\n    assert: [max-length]\n", "max-length needs a value"),
        (BASE + "tests:\n  - name: a\n    assert: [{type: contains, value: x, weight: -1}]\n", "weight"),
        (BASE + "tests:\n  - name: a\n    assert: [{type: contains, value: x, threshold: 0.5}]\n", "threshold only"),
        (BASE + "tests:\n  - name: a\n    assert: [{type: similar, value: x, threshold: 5}]\n", "from 0 to 1"),
        (BASE + "tests:\n  - name: a\n    threshold: 1.5\n", "threshold should be from 0 to 1"),
        (BASE + "tests:\n  - name: a\n    assert: [{type: regex, value: '('}]\n", "bad regex"),
        (BASE + "tests:\n  - name: a\n    assert: [{type: regex, value: a, flags: q}]\n", "unknown regex flag"),
        (BASE + "tests:\n  - name: a\n    assert: [{contains: [a, b]}]\n", "use contains-any"),
        (BASE + "tests:\n  - name: a\n    assert: [{type: is-json, value: x}]\n", "takes no value"),
        (BASE + "tests:\n  - name: a\n    assert: [{json-path: {path: a, equal: 1}}]\n", "unknown key 'equal'"),
        (BASE + "tests:\n  - name: a\n    assert: [{json-path: {path: 'a[', equals: 1}}]\n", "can't read the path"),
        (
            BASE + "tests:\n  - name: a\n    assert: [{json-schema: {type: object, requird: [a]}}]\n",
            "unsupported keyword",
        ),
        (BASE + "tests:\n  - name: a\n    assert: [{json-schema: {$ref: 'other.json'}}]\n", "within the schema"),
        (
            BASE + "tests:\n  - name: a\n    assert: [{json-schema: {type: object, required: total}}]\n",
            "#/required: should be a list of property names",
        ),
        (BASE + "tests:\n  - name: a\n    assert: ['python: checks.py:nope']\n", "checks.py not found"),
        (
            BASE + "tests:\n  - name: a\n    assert: [{type: judge, value: x, provider: nope}]\n",
            "unknown provider 'nope'",
        ),
        (
            BASE + "tests:\n  - name: a\n    assert: [{type: contains, value: x, provider: echo}]\n",
            "only applies to judge",
        ),
        (
            BASE + "tests:\n  - name: a\n    assert: [{not-similar: x, threshold: 0.5}]\n",
            "with options, write it as type: not-similar and value: ...",
        ),
        (BASE + "tests:\n  - name: a\n    skip: yes\n", "skip should be true or false"),
        (BASE + "tests:\n  - name: a\n    vars: [1, 2]\n", "vars should be a mapping"),
        (BASE + "tests: [hello]\n", "expected a test"),
        (BASE + "concurrency: 0\ntests: [{name: a}]\n", "concurrency"),
        (
            "providers:\n  - type: openai\n    model: m\n    temprature: 0\ntests: [{name: a}]\n",
            "did you mean 'temperature'",
        ),
        ("providers: [{type: carrier-pigeon}]\ntests: [{name: a}]\n", "unknown provider type"),
        ("providers: [{type: echo, concurrency: 0}]\ntests: [{name: a}]\n", "concurrency"),
        ("providers: [{type: openai, model: m, headers: [x]}]\ntests: [{name: a}]\n", "headers should be a mapping"),
        ("providers: [{type: openai, model: m, retries: -1}]\ntests: [{name: a}]\n", "retries should be"),
        ("providers: [{type: echo, replies: [x]}]\ntests: [{name: a}]\n", "replies should be a mapping"),
        ("providers: [{type: command, command: [x], cwd: [x]}]\ntests: [{name: a}]\n", "cwd should be text"),
        (BASE + "prompts: [{id: a, template: x, file: y}]\ntests: [{name: a}]\n", "either template or file"),
        (BASE + "tests: [{name: a, prompt: shrot}]\nprompts: [{id: short, template: x}]\n", "did you mean 'short'"),
        ("providers: [echo\n", "verdict.yaml:2"),
    ],
)
def test_mistakes_are_reported_with_where_they_are(tmp_path, text, message):
    with pytest.raises(ConfigError, match=message):
        load(write(tmp_path, text))


def test_values_with_placeholders_are_checked_when_the_test_runs(tmp_path):
    config = load(
        write(tmp_path, BASE + "tests:\n  - name: a\n    vars: {n: 5}\n    assert: ['max-length: {{ n }}']\n")
    )
    assert config.tests[0].asserts == [{"type": "max-length", "value": "{{ n }}"}]


def test_csv_cells_keep_line_breaks_and_unicode(tmp_path):
    # Cells were read from str.splitlines(), which dropped the line breaks inside quoted cells and
    # split rows at characters such as U+2028.
    (tmp_path / "cases.csv").write_text(
        '﻿__name,question,__assert\nmulti,"line one\nline two",\nsep,"a b",max-length:10\n',
        encoding="utf-8",
    )
    config = load(write(tmp_path, BASE + "tests: [file://cases.csv]\n"))
    assert [t.name for t in config.tests] == ["multi", "sep"]
    assert config.tests[0].vars == {"question": "line one\nline two"}
    assert config.tests[1].vars == {"question": "a b"}


def test_csv_and_jsonl_errors_name_the_row(tmp_path):
    (tmp_path / "bad.csv").write_text("__name,q,__assert\nok,1,\nbroken,2,[not json\n")
    with pytest.raises(ConfigError, match=r"bad.csv:3: __assert is not a JSON list"):
        load(write(tmp_path, BASE + "tests: [file://bad.csv]\n"))
    (tmp_path / "extra.csv").write_text("__name,q\na,1,surprise\n")
    with pytest.raises(ConfigError, match=r"extra.csv:2: this row has more cells"):
        load(write(tmp_path, BASE + "tests: [file://extra.csv]\n"))
    (tmp_path / "bad.jsonl").write_text('{"name": "a"}\n\n{"name": \n')
    with pytest.raises(ConfigError, match=r"bad.jsonl:3: not JSON"):
        load(write(tmp_path, BASE + "tests: [file://bad.jsonl]\n"))
    (tmp_path / "more.yaml").write_text("- name: b\n- name: c\n  assert: [contians: x]\n")
    with pytest.raises(ConfigError, match=r"more.yaml:3: \[1\] \(c\).assert\[0\]: unknown assertion type"):
        load(write(tmp_path, BASE + "tests: [file://more.yaml]\n"))
    with pytest.raises(ConfigError, match="tests files can be"):
        (tmp_path / "x.txt").write_text("")
        load(write(tmp_path, BASE + "tests: [file://x.txt]\n"))


def test_x_keys_hold_anchors_and_notes(tmp_path):
    config = load(write(tmp_path, BASE + "x-note: anything\ntests:\n  - name: a\n    x-owner: sari\n"))
    assert config.tests[0].name == "a"
