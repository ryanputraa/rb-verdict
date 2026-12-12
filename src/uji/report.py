"""Results for people (terminal, HTML, Markdown) and for CI (JUnit XML, JSON)."""

from __future__ import annotations

import html
import json
from collections import defaultdict
from pathlib import Path
from xml.etree import ElementTree as ET

from .runner import CaseResult, RunResult

GREEN, RED, YELLOW, DIM, BOLD, RESET = "\033[32m", "\033[31m", "\033[33m", "\033[2m", "\033[1m", "\033[0m"


def _mark(r: CaseResult) -> str:
    if r.skipped:
        return "skip"
    if r.error:
        return "ERROR"
    return "pass" if r.passed else "FAIL"


def _first_problem(r: CaseResult) -> str:
    if r.error:
        return r.error
    for c in r.checks:
        if not c["passed"]:
            return f"{c['type']}: {c['reason']}"
    if not r.passed:
        return f"score {r.score:.2f} is under the threshold"
    return ""


def terminal(run: RunResult, *, color: bool = True, verbose: bool = False) -> str:
    def paint(code: str, text: str) -> str:
        return f"{code}{text}{RESET}" if color else text

    lines = []
    by_test: dict[str, list[CaseResult]] = defaultdict(list)
    for r in run.results:
        by_test[r.test].append(r)
    for test, results in by_test.items():
        lines.append(paint(BOLD, test))
        for r in results:
            mark = _mark(r)
            code = {"pass": GREEN, "FAIL": RED, "ERROR": RED, "skip": DIM}[mark]
            where = r.provider if len({x.prompt for x in run.results}) == 1 else f"{r.prompt} @ {r.provider}"
            extra = []
            if r.latency_ms is not None and not r.cached:
                extra.append(f"{r.latency_ms:.0f} ms")
            if r.cached:
                extra.append("cached")
            line = f"  {paint(code, mark.ljust(5))} {where}" + (paint(DIM, f"  ({', '.join(extra)})") if extra else "")
            lines.append(line)
            problem = _first_problem(r)
            if problem and mark != "pass":
                lines.append(f"        {paint(YELLOW, problem)}")
            if verbose or (mark in ("FAIL",) and r.output):
                snippet = " ".join(r.output.split())
                lines.append(paint(DIM, f"        answer: {snippet[:160]}{'…' if len(snippet) > 160 else ''}"))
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
            lines.append(f"  {pid}: {row['passed']}/{total} passed")
    return "\n".join(lines)


def to_json(run: RunResult) -> str:
    return json.dumps(run.as_dict(), ensure_ascii=False, indent=2)


def junit(run: RunResult) -> str:
    s = run.summary
    suites = ET.Element(
        "testsuites",
        name=run.description or "uji",
        tests=str(s["total"]),
        failures=str(s["failed"]),
        errors=str(s["errors"]),
        skipped=str(s["skipped"]),
        time=f"{run.duration_s:.3f}",
    )
    by_provider: dict[str, list[CaseResult]] = defaultdict(list)
    for r in run.results:
        by_provider[r.provider].append(r)
    for provider, results in by_provider.items():
        suite = ET.SubElement(suites, "testsuite", name=provider, tests=str(len(results)))
        for r in results:
            case = ET.SubElement(
                suite,
                "testcase",
                classname=f"{provider}.{r.prompt}",
                name=r.test,
                time=f"{(r.latency_ms or 0) / 1000:.3f}",
            )
            if r.skipped:
                ET.SubElement(case, "skipped")
            elif r.error:
                ET.SubElement(case, "error", message=r.error[:500]).text = r.error
            elif not r.passed:
                failure = ET.SubElement(case, "failure", message=_first_problem(r)[:500])
                failure.text = (
                    "\n".join(f"[{'ok' if c['passed'] else 'x'}] {c['type']}: {c['reason']}" for c in r.checks)
                    + f"\n\nanswer:\n{r.output}"
                )
            if r.output:
                ET.SubElement(case, "system-out").text = r.output
    ET.indent(suites)
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(suites, encoding="unicode") + "\n"


def markdown(run: RunResult) -> str:
    """A summary for pull request comments and ``$GITHUB_STEP_SUMMARY``."""
    s = run.summary
    providers = list(dict.fromkeys(r.provider for r in run.results))
    prompts = list(dict.fromkeys(r.prompt for r in run.results))
    head = "✅" if run.ok else "❌"
    out = [f"### {head} {run.description or 'uji'}: {s['passed']}/{s['total']} passed", ""]
    columns = [f"{p}" if len(prompts) == 1 else f"{pr} @ {p}" for pr in prompts for p in providers]
    out.append("| Test | " + " | ".join(columns) + " |")
    out.append("| --- |" + " :---: |" * len(columns))
    by_key = {(r.test, r.prompt, r.provider): r for r in run.results}
    for test in dict.fromkeys(r.test for r in run.results):
        cells = []
        for pr in prompts:
            for p in providers:
                r = by_key.get((test, pr, p))
                cells.append("" if r is None else {"pass": "✅", "FAIL": "❌", "ERROR": "⚠️", "skip": "➖"}[_mark(r)])
        out.append(f"| {_md(test)} | " + " | ".join(cells) + " |")
    failures = [r for r in run.results if not r.passed and not r.skipped]
    if failures:
        out += ["", "<details><summary>Failures</summary>", ""]
        for r in failures:
            out.append(f"- **{_md(r.test)}** ({r.prompt} @ {r.provider}): {_md(_first_problem(r))}")
        out += ["", "</details>"]
    return "\n".join(out) + "\n"


def _md(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def html_report(run: RunResult) -> str:
    """One self-contained HTML file: a filterable table with each answer and its checks."""
    s = run.summary
    rows = []
    for r in run.results:
        mark = _mark(r)
        checks = "".join(
            f"<li class={'ok' if c['passed'] else 'bad'}><b>{html.escape(c['type'])}</b> "
            f"{html.escape(c['reason'])}</li>"
            for c in r.checks
        )
        if r.error:
            checks += f"<li class=bad><b>error</b> {html.escape(r.error)}</li>"
        meta = []
        if r.latency_ms is not None:
            meta.append(f"{r.latency_ms:.0f} ms{' (cached)' if r.cached else ''}")
        if r.tokens_in is not None:
            meta.append(f"{r.tokens_in} in / {r.tokens_out} out tokens")
        rows.append(
            f"<tr data-status='{mark.lower()}'><td class='st {mark.lower()}'>{mark}</td>"
            f"<td>{html.escape(r.test)}</td><td>{html.escape(r.prompt)}</td><td>{html.escape(r.provider)}</td>"
            f"<td><details><summary>{html.escape(r.output[:120]) or '<i>no answer</i>'}</summary>"
            f"<pre>{html.escape(r.output)}</pre><p class=meta>{' · '.join(meta)}</p></details>"
            f"<ul>{checks}</ul></td></tr>"
        )
    title = html.escape(run.description or "uji results")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
:root {{ color-scheme: light dark; --ok: #1a7f37; --bad: #cf222e; --muted: #6e7781; }}
body {{ font: 14px/1.45 system-ui, sans-serif; margin: 2rem auto; max-width: 1200px; padding: 0 1rem; }}
h1 {{ font-size: 1.4rem; margin: 0 0 .25rem; }}
.sum {{ color: var(--muted); margin-bottom: 1rem; }}
.bar {{ display: flex; gap: .5rem; margin: 1rem 0; }}
button {{ font: inherit; padding: .25rem .75rem; border-radius: 6px; border: 1px solid var(--muted);
  background: none; cursor: pointer; }}
button.on {{ background: var(--muted); color: Canvas; }}
table {{ border-collapse: collapse; width: 100%; }}
td, th {{ border-bottom: 1px solid color-mix(in srgb, var(--muted) 35%, transparent); padding: .5rem; text-align: left;
  vertical-align: top; }}
.st {{ font-weight: 600; }} .pass {{ color: var(--ok); }} .fail, .error {{ color: var(--bad); }}
.skip {{ color: var(--muted); }}
pre {{ white-space: pre-wrap; background: color-mix(in srgb, var(--muted) 12%, transparent); padding: .5rem;
  border-radius: 6px; }}
ul {{ margin: .25rem 0 0; padding-left: 1.1rem; }} li.ok {{ color: var(--ok); }} li.bad {{ color: var(--bad); }}
.meta {{ color: var(--muted); margin: .25rem 0; }}
summary {{ cursor: pointer; }}
</style></head><body>
<h1>{title}</h1>
<div class="sum">{s["passed"]} of {s["total"]} passed · {s["failed"]} failed · {s["errors"]} errors ·
{run.started_at} · {run.duration_s:.1f}s</div>
<div class="bar"><button class="on" data-f="all">All</button><button data-f="fail">Failed</button>
<button data-f="pass">Passed</button></div>
<table><thead><tr><th></th><th>Test</th><th>Prompt</th><th>Provider</th><th>Answer and checks</th></tr></thead>
<tbody>{"".join(rows)}</tbody></table>
<script>
document.querySelectorAll('.bar button').forEach(b => b.onclick = () => {{
  document.querySelectorAll('.bar button').forEach(x => x.classList.toggle('on', x === b));
  document.querySelectorAll('tbody tr').forEach(tr => {{
    const s = tr.dataset.status, f = b.dataset.f;
    tr.hidden = f !== 'all' && !(f === 'fail' ? s === 'fail' || s === 'error' : s === f);
  }});
}});
</script></body></html>
"""


def write(path: str | Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
