import io
import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

from rb_verdict import report
from rb_verdict.cli import main
from rb_verdict.compare import compare, render
from rb_verdict.compare import markdown as compare_markdown
from rb_verdict.runner import CaseResult, RunResult


def result(name, passed, provider="p", error=None, output="answer"):
    checks = [{"type": "icontains", "passed": passed, "score": float(passed), "reason": "ok" if passed else "missing"}]
    return CaseResult(name, "default", provider, {}, output, passed, float(passed), checks, error, 120.0)


def run(*results):
    return RunResult("bot", "2026-12-12T00:00:00Z", 1.5, list(results))


def test_terminal_report():
    text = report.terminal(run(result("a", True), result("b", False)), color=False)
    assert "pass  p  (120 ms)" in text
    assert "FAIL  p" in text and "icontains: missing" in text and "answer: answer" in text
    assert text.splitlines()[-1] == "1 passed, 1 failed in 1.5s"


def test_junit_is_valid_xml():
    xml = report.junit(run(result("a", True), result("b", False), result("c", False, error="HTTP 500")))
    root = ET.fromstring(xml.split("\n", 1)[1])
    assert root.get("tests") == "3" and root.get("failures") == "1" and root.get("errors") == "1"
    cases = root.findall(".//testcase")
    assert [c.get("name") for c in cases] == ["a", "b", "c"]
    assert cases[1].find("failure").get("message") == "icontains: missing"
    assert cases[2].find("error").text == "HTTP 500"


def test_markdown_and_html():
    r = run(result("a | b", True, "x"), result("a | b", False, "y"))
    md = report.markdown(r)
    assert "### ❌ bot: 1/2 passed" in md
    assert "| a \\| b | ✅ | ❌ |" in md
    page = report.html_report(run(result("<script>", False, output="<b>hi</b>")))
    assert "&lt;script&gt;" in page and "<script>alert" not in page
    assert "&lt;b&gt;hi&lt;/b&gt;" in page


def test_compare():
    before = run(result("a", True), result("b", False), result("c", True), result("gone", True))
    after = run(result("a", False), result("b", True), result("c", True), result("new", True))
    diff = compare(before, after)
    assert [now.test for _, now in diff.regressions] == ["a"]
    assert [now.test for _, now in diff.fixes] == ["b"]
    assert [r.test for r in diff.added] == ["new"] and [r.test for r in diff.removed] == ["gone"]
    assert not diff.ok
    text = render(diff, before, after)
    assert "1 regressions:" in text and "a | default | p: icontains: missing" in text


STARTER_LIKE = """
description: cli test
providers:
  - id: bot
    type: echo
    replies:
      Sunday: "Open Sunday at Toko."
    reply: "No idea."
tests:
  - name: sunday
    vars: {prompt: "Are you open Sunday?"}
    assert: ["icontains: toko"]
  - name: monday
    vars: {prompt: "Monday?"}
    assert: ["icontains: toko"]
"""


def cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    return main(list(argv), out=out, err=err), out.getvalue(), err.getvalue()


def test_cli_run_and_compare(tmp_path):
    config = tmp_path / "verdict.yaml"
    config.write_text(STARTER_LIKE)
    code, out, _ = cli(
        "run",
        "-c",
        str(config),
        "--cache-dir",
        str(tmp_path / ".verdict"),
        "-o",
        str(tmp_path / "a.json"),
        "--junit",
        str(tmp_path / "r.xml"),
        "--html",
        str(tmp_path / "r.html"),
        "--markdown",
        str(tmp_path / "s.md"),
    )
    assert code == 1
    assert "1 passed, 1 failed" in out
    data = json.loads((tmp_path / "a.json").read_text())
    assert data["summary"]["passed"] == 1
    assert (tmp_path / "r.xml").exists() and (tmp_path / "r.html").exists()
    assert "1/2 passed" in (tmp_path / "s.md").read_text()

    code, out, _ = cli("run", "-c", str(config), "--no-cache", "-k", "sunday", "-o", str(tmp_path / "b.json"))
    assert code == 0
    code, out, _ = cli("compare", str(tmp_path / "a.json"), str(tmp_path / "b.json"))
    assert code == 0 and "1 no longer run" in out
    code, out, _ = cli("compare", str(tmp_path / "b.json"), str(tmp_path / "a.json"))
    assert code == 0  # monday is new, not a regression


def test_cli_init_and_errors(tmp_path):
    target = tmp_path / "verdict.yaml"
    assert cli("init", str(target))[0] == 0
    assert "providers:" in target.read_text()
    code, _, err = cli("init", str(target))
    assert code == 2 and "already exists" in err
    code, _, err = cli("run", "-c", str(tmp_path / "missing.yaml"))
    assert code == 2 and "verdict init" in err
    code, out, _ = cli("run", "-c", str(target), "-k", "no such test")
    assert code == 1 and "no tests matched" in out
    (tmp_path / "junk.json").write_text("[]")
    assert cli("compare", str(tmp_path / "junk.json"), str(tmp_path / "junk.json"))[0] == 2


def test_junit_survives_control_characters_and_counts_skips():
    nasty = "\x1b[31mred\x1b[0m, a NUL \x00 and a bell \x07"
    bad = result("b\x01", False, output=nasty)
    skipped = CaseResult("s", "default", "p", {}, skipped=True)
    xml = report.junit(run(result("a", True), bad, skipped))
    root = ET.fromstring(xml.split("\n", 1)[1])  # used to raise "not well-formed"
    assert root.get("tests") == "3" and root.get("skipped") == "1" and root.get("failures") == "1"
    suite = root.find("testsuite")
    assert (suite.get("tests"), suite.get("failures"), suite.get("errors"), suite.get("skipped")) == (
        "3",
        "1",
        "0",
        "1",
    )
    out = root.findall(".//system-out")[1].text
    assert out == "red, a NUL \ufffd and a bell \ufffd"


def test_html_escapes_answers_and_allows_only_its_own_script():
    payload = "</pre></details><script>alert(1)</script><img src=x onerror=alert(2)>"
    r = result("<b>t</b>", False, output=payload)
    r.vars = {"q": "<i>x</i>"}
    r.checks[0]["reason"] = payload
    page = report.html_report(RunResult('"><script>alert(3)</script>', "<now>", 1.0, [r]))
    assert "<script>alert" not in page and "<img" not in page and "<b>t" not in page and "<i>x" not in page
    assert page.count("<script>") == 1
    csp = re.search(r'Content-Security-Policy" content="([^"]+)"', page).group(1)
    assert "default-src 'none'" in csp
    script = re.search(r"<script>(.*)</script>", page, re.S).group(1)
    import base64
    import hashlib

    assert f"'sha256-{base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()}'" in csp


def test_markdown_escapes_and_caps_failures():
    r = result("a", False, output="x")
    r.checks[0]["reason"] = "</details><img src=x> | *bold* [link](http://x)\nsecond line"
    md = report.markdown(run(r))
    line = next(x for x in md.splitlines() if x.startswith("- **a**"))
    assert "<img" not in line and "</details>" not in line and "&lt;img" in line
    assert "\\|" in line and "\\*bold\\*" in line and "\\[link\\]" in line
    many = report.markdown(run(*[result(f"t{i}", False) for i in range(60)]), max_failures=10)
    assert "- and 50 more" in many


def test_terminal_drops_escape_sequences_from_answers():
    text = report.terminal(run(result("a", False, output="\x1b]0;pwned\x07\x1b[2Jhello")), color=False)
    assert "\x1b" not in text and "answer: hello" in text


def test_compare_markdown():
    before = run(result("a", True), result("b", False))
    after = run(result("a", False), result("b", True))
    md = compare_markdown(compare(before, after), before, after)
    assert (
        md.startswith("### ❌ 1 regressions")
        and "| Regressions | 1 |" in md
        and "- a (default @ p): icontains: missing" in md
    )


def test_errors_count_as_regressions():
    before = run(result("a", True))
    after = run(result("a", False, error="HTTP 500"))
    diff = compare(before, after)
    assert not diff.ok and "a | default | p: HTTP 500" in render(diff, before, after)


def test_cli_list_min_pass_rate_and_cache_clear(tmp_path):
    config = tmp_path / "verdict.yaml"
    config.write_text(STARTER_LIKE)
    code, out, _ = cli("run", "-c", str(config), "--list")
    assert code == 0 and out.splitlines() == ["sunday | default | bot", "monday | default | bot", "2 cases"]
    code, out, _ = cli("run", "-c", str(config), "--min-pass-rate", "0.5", "--cache-dir", str(tmp_path / "c"))
    assert code == 0 and "pass rate 50.0% meets the minimum of 50.0%" in out
    code, out, _ = cli("run", "-c", str(config), "--min-pass-rate", "0.9", "--cache-dir", str(tmp_path / "c"))
    assert code == 1
    code, _, err = cli("run", "-c", str(config), "--min-pass-rate", "90")
    assert code == 2 and "from 0 to 1" in err
    code, _, err = cli("run", "-c", str(config), "-p", "nope")
    assert code == 2 and "no provider 'nope'" in err
    code, out, _ = cli("cache", "clear", "--cache-dir", str(tmp_path / "c"))
    assert code == 0 and "removed 0 cached answers" in out  # echo answers aren't cached
    code, out, _ = cli("cache", "clear", "--cache-dir", str(tmp_path / "none"))
    assert code == 0 and "no cache" in out


def test_cli_config_errors_name_the_line(tmp_path):
    config = tmp_path / "verdict.yaml"
    config.write_text("providers: [echo]\ntests:\n  - name: a\n    asserts: [is-json]\n")
    code, _, err = cli("run", "-c", str(config))
    assert code == 2 and err.startswith("verdict: verdict.yaml:3: tests[0]: unknown test setting 'asserts'")


def test_cli_compare_markdown_and_bad_files(tmp_path):
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    a.write_text(report.to_json(run(result("x", True))))
    b.write_text(report.to_json(run(result("x", False))))
    code, out, _ = cli("compare", str(a), str(b), "--markdown", str(tmp_path / "out" / "cmp.md"))
    assert code == 1 and "1 regressions" in out
    assert "❌ 1 regressions" in (tmp_path / "out" / "cmp.md").read_text()
    (tmp_path / "bad.json").write_text("{not json")
    code, _, err = cli("compare", str(tmp_path / "bad.json"), str(b))
    assert code == 2 and "not a Verdict results file" in err


def test_end_to_end_against_a_local_openai_compatible_server(tmp_path, fake_openai, monkeypatch):
    fake_openai.reply = lambda body: (
        "We're open 8 to 17 on Sunday." if "Sunday" in body["messages"][-1]["content"] else "?"
    )
    monkeypatch.setenv("OPENAI_BASE_URL", fake_openai.base_url)  # what `reverb run` sets
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    config = tmp_path / "verdict.yaml"
    config.write_text(
        "providers:\n  - {id: api, type: openai, model: test-model, temperature: 0}\n"
        "prompts:\n  - {id: p, system: Be brief., template: '{{ q }}'}\n"
        "tests:\n"
        "  - {name: sunday, vars: {q: 'Open on Sunday?'}, assert: ['icontains: sunday', {regex: '\\d+'}]}\n"
        "  - {name: monday, vars: {q: 'Monday?'}, assert: ['icontains: monday']}\n"
    )
    args = ["run", "-c", str(config), "--cache-dir", str(tmp_path / ".verdict"), "-o", str(tmp_path / "r.json")]
    code, out, _ = cli(*args)
    assert code == 1 and "1 passed, 1 failed" in out
    assert fake_openai.requests[0]["model"] == "test-model" and fake_openai.requests[0]["temperature"] == 0
    assert fake_openai.requests[0]["messages"][0] == {"role": "system", "content": "Be brief."}
    assert fake_openai.headers[0]["authorization"] == "Bearer sk-test"
    code, out, _ = cli(*args)
    assert len(fake_openai.requests) == 2 and out.count("cached") == 2
    data = json.loads((tmp_path / "r.json").read_text())
    assert data["results"][0]["tokens_in"] == 10


def test_python_dash_m():
    out = subprocess.run([sys.executable, "-m", "rb_verdict", "--version"], capture_output=True, text=True, check=True)
    assert out.stdout.startswith("verdict ")


def test_terminal_lists_every_failed_check():
    r = result("a", False)
    r.checks = [
        {"type": "icontains", "passed": False, "score": 0.0, "weight": 1, "reason": "missing x"},
        {"type": "judge", "passed": False, "score": 0.2, "weight": 2, "reason": "invents a deadline"},
        {"type": "regex", "passed": False, "score": 0.0, "weight": 0, "reason": "informational"},
    ]
    text = report.terminal(run(r), color=False)
    assert "icontains: missing x" in text and "judge: invents a deadline" in text and "informational" not in text


def test_terminal_summary_counts_errors_and_skips_and_caps_long_failure_lists():
    many = result("many", False)
    many.checks = [{"type": f"c{i}", "passed": False, "score": 0.0, "weight": 1, "reason": "no"} for i in range(7)]
    skipped = result("later", True)
    skipped.skipped = True
    errored = result("broken", False, error="HTTP 500")
    text = report.terminal(run(many, skipped, errored), color=False)
    assert "c4: no" in text and "c5: no" not in text and "and 2 more" in text
    assert "HTTP 500" in text
    assert text.splitlines()[-1] == "0 passed, 1 failed, 1 errors, 1 skipped in 1.5s"


def test_first_problem_explains_a_score_under_the_threshold():
    r = result("close", True)
    r.passed, r.score = False, 0.6
    assert report.first_problem(r) == "score 0.60 is under the threshold"
    assert report.first_problem(result("fine", True)) == ""


def test_html_shows_timing_tokens_vars_and_errors():
    ok = result("ok", True)
    ok.cached, ok.tokens_in, ok.tokens_out, ok.vars = True, 12, 34, {"question": "<hi>"}
    broken = result("broken", False, error="HTTP 500 <oops>", output="")
    page = report.html_report(run(ok, broken))
    assert "120 ms (cached)" in page and "12 in / 34 out tokens" in page
    assert "&lt;hi&gt;" in page and "1 checks passed" in page
    assert "<b>error</b> HTTP 500 &lt;oops&gt;" in page and "<i>no answer</i>" in page
    assert "errors" in report.markdown(run(ok, broken))


def test_cli_rejects_bad_flags_and_reports_io_errors(tmp_path, monkeypatch):
    config = tmp_path / "verdict.yaml"
    config.write_text(STARTER_LIKE)
    code, _, err = cli("run", "-c", str(config), "--min-pass-rate", "2")
    assert code == 2 and "--min-pass-rate should be from 0 to 1" in err
    code, _, err = cli("run", "-c", str(config), "-j", "0")
    assert code == 2 and "--concurrency should be at least 1" in err
    (tmp_path / "file").write_text("")
    code, _, err = cli("run", "-c", str(config), "--no-cache", "-o", str(tmp_path / "file" / "out.json"))
    assert code == 2 and err.startswith("verdict: ")

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr("rb_verdict.cli.load", interrupted)
    code, _, err = cli("run", "-c", str(config))
    assert code == 130 and "interrupted" in err


def test_cli_shows_progress_on_a_terminal(tmp_path, monkeypatch):
    config = tmp_path / "verdict.yaml"
    config.write_text(STARTER_LIKE)
    monkeypatch.setattr("rb_verdict.cli._isatty", lambda stream: True)
    monkeypatch.delenv("NO_COLOR", raising=False)
    code, out, err = cli("run", "-c", str(config), "--no-cache")
    assert code == 1
    assert "\r  1/2 " in err and "\r  2/2 " in err and err.endswith("\r")
    assert "\x1b[" in out  # colour on a terminal


def test_min_pass_rate_is_not_met_by_rounding_up(tmp_path):
    # 1808 of 2009 is 89.995%, which the summary rounds to 0.9
    lines = [json.dumps({"name": f"t{i}", "vars": {"prompt": "ok" if i < 1808 else "no"}}) for i in range(2009)]
    (tmp_path / "cases.jsonl").write_text("\n".join(lines))
    config = tmp_path / "verdict.yaml"
    config.write_text("providers: [echo]\ndefaults:\n  assert: [{icontains: ok}]\ntests: [file://cases.jsonl]\n")
    code, out, _ = cli("run", "-c", str(config), "--no-cache", "--min-pass-rate", "0.9")
    assert code == 1 and "is under the minimum of 90.0%" in out
