import io
import json
import xml.etree.ElementTree as ET

from uji import report
from uji.cli import main
from uji.compare import compare, render
from uji.runner import CaseResult, RunResult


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
    config = tmp_path / "uji.yaml"
    config.write_text(STARTER_LIKE)
    code, out, _ = cli(
        "run",
        "-c",
        str(config),
        "--cache-dir",
        str(tmp_path / ".uji"),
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
    target = tmp_path / "uji.yaml"
    assert cli("init", str(target))[0] == 0
    assert "providers:" in target.read_text()
    code, _, err = cli("init", str(target))
    assert code == 1 and "already exists" in err
    code, _, err = cli("run", "-c", str(tmp_path / "missing.yaml"))
    assert code == 2 and "uji init" in err
    code, out, _ = cli("run", "-c", str(target), "-k", "no such test")
    assert code == 1 and "no tests matched" in out
    (tmp_path / "junk.json").write_text("[]")
    assert cli("compare", str(tmp_path / "junk.json"), str(tmp_path / "junk.json"))[0] == 2
