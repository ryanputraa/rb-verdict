"""Results for people (terminal, HTML, Markdown) and for CI (JUnit XML, JSON).

Answers come from models and programs, so every report treats them as untrusted text: HTML is
escaped (and the page forbids scripts other than its own), Markdown is escaped, JUnit XML drops the
characters XML can't hold, and the terminal drops escape sequences.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from .runner import CaseResult, RunResult

GREEN, RED, YELLOW, DIM, BOLD, RESET = "\033[32m", "\033[31m", "\033[33m", "\033[2m", "\033[1m", "\033[0m"
_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_NOT_XML = re.compile("[^\x09\x0a\x0d\x20-퟿-�\U00010000-\U0010ffff]")


def _mark(r: CaseResult) -> str:
    return {"skip": "skip", "error": "ERROR", "pass": "pass", "fail": "FAIL"}[r.status]


def first_problem(r: CaseResult) -> str:
    """The one-line reason a result didn't pass."""
    if r.error:
        return r.error
    for c in r.checks:
        if not c["passed"]:
            return f"{c['type']}: {c['reason']}"
    if not r.passed:
        return f"score {r.score:.2f} is under the threshold"
    return ""


def clean(text: str) -> str:
    """Drop terminal escape sequences and control characters (keeping tabs and line breaks)."""
    return _CONTROL.sub("", _ANSI.sub("", text))


def _one_line(text: str, n: int) -> str:
    text = " ".join(clean(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def terminal(run: RunResult, *, color: bool = True, verbose: bool = False) -> str:
    def paint(code: str, text: str) -> str:
        return f"{code}{text}{RESET}" if color else text

    lines = []
    by_test: dict[str, list[CaseResult]] = defaultdict(list)
    for r in run.results:
        by_test[r.test].append(r)
    one_prompt = len({x.prompt for x in run.results}) == 1
    for test, results in by_test.items():
        lines.append(paint(BOLD, clean(test)))
        for r in results:
            mark = _mark(r)
            code = {"pass": GREEN, "FAIL": RED, "ERROR": RED, "skip": DIM}[mark]
            where = clean(r.provider if one_prompt else f"{r.prompt} @ {r.provider}")
            extra = []
            if r.latency_ms is not None and not r.cached:
                extra.append(f"{r.latency_ms:.0f} ms")
            if r.cached:
                extra.append("cached")
            if r.checks and any(c["score"] not in (0, 1) for c in r.checks):
                extra.append(f"score {r.score:.2f}")
            line = f"  {paint(code, mark.ljust(5))} {where}" + (paint(DIM, f"  ({', '.join(extra)})") if extra else "")
            lines.append(line)
            problems = [f"{c['type']}: {c['reason']}" for c in r.checks if not c["passed"] and c.get("weight", 1)]
            if r.error or not problems:
                problems = [first_problem(r)] if mark != "pass" else []
            for problem in problems[:5]:
                lines.append(f"        {paint(YELLOW, _one_line(problem, 300))}")
            if len(problems) > 5:
                lines.append(f"        {paint(YELLOW, f'and {len(problems) - 5} more')}")
            if verbose or (mark == "FAIL" and r.output):
                lines.append(paint(DIM, f"        answer: {_one_line(r.output, 160)}"))
    s = run.summary
    tail = f"{s['passed']} passed, {s['failed']} failed"
    if s["errors"]:
        tail += f", {s['errors']} errors"
    if s["skipped"]:
        tail += f", {s['skipped']} skipped"
    tail += f" in {run.duration_s:.1f}s"
    lines.append("")
    lines.append(paint(GREEN if run.ok else RED, tail))
    if len(s["by_provider"]) > 1:
        for pid, row in s["by_provider"].items():
            total = sum(row.values())
            lines.append(f"  {clean(pid)}: {row['passed']}/{total} passed")
    return "\n".join(lines)


def to_json(run: RunResult) -> str:
    return json.dumps(run.as_dict(), ensure_ascii=False, indent=2)


def _xml(text: object) -> str:
    """Text XML 1.0 can hold: escape sequences dropped, other forbidden characters replaced."""
    return _NOT_XML.sub("�", _ANSI.sub("", str(text)))


def junit(run: RunResult) -> str:
    """JUnit XML: one ``testsuite`` per provider, one ``testcase`` per test and prompt."""
    s = run.summary
    suites = ET.Element(
        "testsuites",
        name=_xml(run.description or "verdict"),
        tests=str(len(run.results)),
        failures=str(s["failed"]),
        errors=str(s["errors"]),
        skipped=str(s["skipped"]),
        time=f"{run.duration_s:.3f}",
    )
    by_provider: dict[str, list[CaseResult]] = defaultdict(list)
    for r in run.results:
        by_provider[r.provider].append(r)
    for provider, results in by_provider.items():
        suite = ET.SubElement(
            suites,
            "testsuite",
            name=_xml(provider),
            tests=str(len(results)),
            failures=str(sum(r.status == "fail" for r in results)),
            errors=str(sum(r.status == "error" for r in results)),
            skipped=str(sum(r.status == "skip" for r in results)),
            time=f"{sum((r.latency_ms or 0) for r in results) / 1000:.3f}",
            timestamp=_xml(run.started_at),
        )
        for r in results:
            case = ET.SubElement(
                suite,
                "testcase",
                classname=_xml(f"{provider}.{r.prompt}"),
                name=_xml(r.test),
                time=f"{(r.latency_ms or 0) / 1000:.3f}",
            )
            if r.skipped:
                ET.SubElement(case, "skipped")
            elif r.error:
                ET.SubElement(case, "error", message=_xml(r.error[:500])).text = _xml(r.error)
            elif not r.passed:
                failure = ET.SubElement(case, "failure", message=_xml(first_problem(r)[:500]))
                failure.text = _xml(
                    "\n".join(f"[{'ok' if c['passed'] else 'x'}] {c['type']}: {c['reason']}" for c in r.checks)
                    + f"\n\nscore: {r.score}\n\nanswer:\n{r.output}"
                )
            if r.output:
                ET.SubElement(case, "system-out").text = _xml(r.output)
    ET.indent(suites)
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(suites, encoding="unicode") + "\n"


_MD_SPECIAL = re.compile(r"([\\`*_\[\]|#])")


def md_text(text: str, n: int = 300) -> str:
    """Text for a Markdown table cell or list item: nothing in it becomes markup or HTML."""
    text = _one_line(text, n)
    return _MD_SPECIAL.sub(r"\\\1", html.escape(text, quote=False))


def md_case(r: CaseResult, *, bold: bool = False) -> str:
    """``test (prompt @ provider)`` for a Markdown list."""
    name = md_text(r.test, 120)
    return f"{f'**{name}**' if bold else name} ({md_text(r.prompt, 40)} @ {md_text(r.provider, 40)})"


def markdown(run: RunResult, *, max_failures: int = 50) -> str:
    """A summary for pull request comments and ``$GITHUB_STEP_SUMMARY``."""
    s = run.summary
    providers = list(dict.fromkeys(r.provider for r in run.results))
    prompts = list(dict.fromkeys(r.prompt for r in run.results))
    head = "✅" if run.ok else "❌"
    counts = f"{s['passed']}/{s['total']} passed"
    if s["errors"]:
        counts += f", {s['errors']} errors"
    out = [f"### {head} {md_text(run.description or 'Verdict', 120)}: {counts}", ""]
    columns = [
        md_text(p, 60) if len(prompts) == 1 else f"{md_text(pr, 40)} @ {md_text(p, 40)}"
        for pr in prompts
        for p in providers
    ]
    out.append("| Test | " + " | ".join(columns) + " |")
    out.append("| --- |" + " :---: |" * len(columns))
    by_key = {(r.test, r.prompt, r.provider): r for r in run.results}
    for test in dict.fromkeys(r.test for r in run.results):
        cells = []
        for pr in prompts:
            for p in providers:
                r = by_key.get((test, pr, p))
                cells.append("" if r is None else {"pass": "✅", "FAIL": "❌", "ERROR": "⚠️", "skip": "➖"}[_mark(r)])
        out.append(f"| {md_text(test, 120)} | " + " | ".join(cells) + " |")
    failures = [r for r in run.results if not r.passed and not r.skipped]
    if failures:
        out += ["", "<details><summary>Failures</summary>", ""]
        for r in failures[:max_failures]:
            out.append(f"- {md_case(r, bold=True)}: {md_text(first_problem(r))}")
        if len(failures) > max_failures:
            out.append(f"- and {len(failures) - max_failures} more")
        out += ["", "</details>"]
    return "\n".join(out) + "\n"


_SCRIPT = """
const rows = [...document.querySelectorAll('tbody tr')];
const buttons = [...document.querySelectorAll('.bar button')];
const search = document.querySelector('#q');
let status = 'all';
function apply() {
  const q = search.value.trim().toLowerCase();
  for (const tr of rows) {
    const s = tr.dataset.status;
    const okStatus = status === 'all' || (status === 'fail' ? s === 'fail' || s === 'error' : s === status);
    tr.hidden = !okStatus || (q !== '' && !tr.textContent.toLowerCase().includes(q));
  }
}
for (const b of buttons) b.addEventListener('click', () => {
  status = b.dataset.f;
  for (const x of buttons) x.classList.toggle('on', x === b);
  apply();
});
search.addEventListener('input', apply);
"""
_SCRIPT_HASH = base64.b64encode(hashlib.sha256(_SCRIPT.encode()).digest()).decode()

_STYLE = """
:root { color-scheme: light dark; --ok: #1a7f37; --bad: #cf222e; --muted: #6e7781;
  --line: color-mix(in srgb, var(--muted) 30%, transparent);
  --tint: color-mix(in srgb, var(--muted) 10%, transparent); }
@media (prefers-color-scheme: dark) { :root { --ok: #3fb950; --bad: #f85149; --muted: #8b949e; } }
body { font: 14px/1.45 system-ui, -apple-system, "Segoe UI", sans-serif; margin: 2rem auto; max-width: 1200px;
  padding: 0 1rem; }
h1 { font-size: 1.4rem; margin: 0 0 .25rem; }
.sum { color: var(--muted); margin-bottom: 1rem; }
.cards { display: flex; flex-wrap: wrap; gap: .75rem; margin: 1rem 0; }
.card { border: 1px solid var(--line); border-radius: 8px; padding: .5rem .9rem; min-width: 9rem; }
.card b { display: block; font-size: 1.25rem; }
.meter { height: 4px; border-radius: 2px; background: var(--line); margin-top: .35rem; overflow: hidden; }
.meter i { display: block; height: 100%; background: var(--ok); }
.bar { display: flex; flex-wrap: wrap; gap: .5rem; margin: 1rem 0; align-items: center; }
button, input { font: inherit; padding: .25rem .75rem; border-radius: 6px; border: 1px solid var(--line);
  background: none; color: inherit; }
button { cursor: pointer; } button.on { background: var(--muted); color: Canvas; border-color: var(--muted); }
input { margin-left: auto; min-width: 14rem; }
table { border-collapse: collapse; width: 100%; }
td, th { border-bottom: 1px solid var(--line); padding: .5rem; text-align: left; vertical-align: top; }
th { color: var(--muted); font-weight: 500; }
.st { font-weight: 600; white-space: nowrap; } .pass { color: var(--ok); } .fail, .error { color: var(--bad); }
.skip { color: var(--muted); }
pre { white-space: pre-wrap; word-break: break-word; background: var(--tint); padding: .5rem; border-radius: 6px;
  margin: .4rem 0; }
ul { margin: .25rem 0 0; padding-left: 1.1rem; } li.ok { color: var(--ok); } li.bad { color: var(--bad); }
li span { color: var(--muted); }
.meta { color: var(--muted); margin: .25rem 0; }
summary { cursor: pointer; }
"""


def _esc(text: object) -> str:
    return html.escape(clean(str(text)), quote=True)


def html_report(run: RunResult) -> str:
    """One self-contained HTML file: a filterable table with each answer and its checks.

    Every value from the run is escaped, and a Content-Security-Policy allows no script but the
    page's own, so an answer that contains HTML is shown as text and never runs.
    """
    s = run.summary
    rows = []
    for r in run.results:
        status = r.status

        def item(c: dict[str, Any]) -> str:
            score = f" <span>({float(c['score']):.2f})</span>" if c.get("score") not in (0, 1, None) else ""
            ok = "ok" if c["passed"] else "bad"
            return f"<li class='{ok}'><b>{_esc(c['type'])}</b> {_esc(c['reason'])}{score}</li>"

        failed = [c for c in r.checks if not c["passed"]]
        shown = "".join(item(c) for c in failed)
        if r.error:
            shown += f"<li class='bad'><b>error</b> {_esc(r.error)}</li>"
        passed_note = ""
        if r.checks and not failed and not r.error:
            passed_note = f"<p class='meta'>{len(r.checks)} checks passed</p>"
        meta = []
        if r.latency_ms is not None:
            meta.append(f"{float(r.latency_ms):.0f} ms{' (cached)' if r.cached else ''}")
        if r.tokens_in is not None or r.tokens_out is not None:
            meta.append(f"{_esc(r.tokens_in)} in / {_esc(r.tokens_out)} out tokens")
        if r.checks:
            meta.append(f"score {float(r.score):.2f}")
        vars_ = json.dumps(r.vars, ensure_ascii=False, indent=2, default=str) if r.vars else ""
        summary = _esc(_one_line(r.output, 120)) if r.output else "<i>no answer</i>"
        rows.append(
            f"<tr data-status='{status}'><td class='st {status}'>{_mark(r)}</td>"
            f"<td>{_esc(r.test)}</td><td>{_esc(r.prompt)}</td><td>{_esc(r.provider)}</td>"
            f"<td><details><summary>{summary}</summary>"
            f"<pre>{_esc(r.output)}</pre>"
            + (f"<ul>{''.join(item(c) for c in r.checks)}</ul>" if r.checks else "")
            + (f"<p class='meta'>vars</p><pre>{_esc(vars_)}</pre>" if vars_ else "")
            + f"<p class='meta'>{' · '.join(meta)}</p></details>"
            + (f"<ul>{shown}</ul>" if shown else passed_note)
            + "</td></tr>"
        )
    cards = []
    for pid, row in s["by_provider"].items():
        total = sum(row.values()) or 1
        pct = 100 * row["passed"] / total
        cards.append(
            f"<div class='card'>{_esc(pid)}<b>{row['passed']}/{sum(row.values())}</b>"
            f"<div class='meter'><i style='width:{pct:.1f}%'></i></div></div>"
        )
    title = _esc(run.description or "Verdict results")
    csp = (
        "default-src 'none'; img-src data:; style-src 'unsafe-inline'; "
        f"script-src 'sha256-{_SCRIPT_HASH}'; base-uri 'none'; form-action 'none'"
    )
    errors = f" · {s['errors']} errors" if s["errors"] else ""
    skipped = f" · {s['skipped']} skipped" if s["skipped"] else ""
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{csp}">
<meta name="generator" content="Verdict {_esc(run.version)}">
<title>{title}</title>
<style>{_STYLE}</style></head><body>
<h1>{title}</h1>
<div class="sum">{s["passed"]} of {s["total"]} passed · {s["failed"]} failed{errors}{skipped} ·
{_esc(run.started_at)} · {run.duration_s:.1f}s</div>
<div class="cards">{"".join(cards)}</div>
<div class="bar"><button class="on" data-f="all">All</button><button data-f="fail">Failed</button>
<button data-f="pass">Passed</button><input id="q" type="search" placeholder="Filter" aria-label="Filter"></div>
<table><thead><tr><th></th><th>Test</th><th>Prompt</th><th>Provider</th><th>Answer and checks</th></tr></thead>
<tbody>{"".join(rows)}</tbody></table>
<script>{_SCRIPT}</script></body></html>
"""


def write(path: str | Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
