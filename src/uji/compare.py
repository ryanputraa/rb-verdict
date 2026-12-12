"""What changed between two runs: the check to put in front of a prompt change."""

from __future__ import annotations

from dataclasses import dataclass, field

from .runner import CaseResult, RunResult


@dataclass
class Diff:
    regressions: list[tuple[CaseResult, CaseResult]] = field(default_factory=list)
    fixes: list[tuple[CaseResult, CaseResult]] = field(default_factory=list)
    still_failing: list[CaseResult] = field(default_factory=list)
    added: list[CaseResult] = field(default_factory=list)
    removed: list[CaseResult] = field(default_factory=list)
    unchanged: int = 0
    score_delta: float = 0.0

    @property
    def ok(self) -> bool:
        return not self.regressions


def compare(before: RunResult, after: RunResult) -> Diff:
    old = {r.key: r for r in before.results if not r.skipped}
    new = {r.key: r for r in after.results if not r.skipped}
    diff = Diff()
    for key, r in new.items():
        prev = old.get(key)
        if prev is None:
            diff.added.append(r)
        elif prev.passed and not r.passed:
            diff.regressions.append((prev, r))
        elif not prev.passed and r.passed:
            diff.fixes.append((prev, r))
        elif not r.passed:
            diff.still_failing.append(r)
        else:
            diff.unchanged += 1
    diff.removed = [r for key, r in old.items() if key not in new]
    shared = [k for k in new if k in old]
    if shared:
        diff.score_delta = sum(new[k].score - old[k].score for k in shared) / len(shared)
    return diff


def render(diff: Diff, before: RunResult, after: RunResult) -> str:
    b, a = before.summary, after.summary
    lines = [f"pass rate {b['pass_rate']:.0%} -> {a['pass_rate']:.0%} (average score {diff.score_delta:+.3f})", ""]
    if diff.regressions:
        lines.append(f"{len(diff.regressions)} regressions:")
        for _prev, now in diff.regressions:
            why = now.error or next((f"{c['type']}: {c['reason']}" for c in now.checks if not c["passed"]), "")
            lines.append(f"  - {now.key}: {why}")
    if diff.fixes:
        lines.append(f"{len(diff.fixes)} fixed:")
        lines += [f"  + {now.key}" for _, now in diff.fixes]
    if diff.still_failing:
        lines.append(f"{len(diff.still_failing)} still failing")
    if diff.added:
        lines.append(f"{len(diff.added)} new ({sum(r.passed for r in diff.added)} passing)")
    if diff.removed:
        lines.append(f"{len(diff.removed)} no longer run")
    lines.append(f"{diff.unchanged} unchanged and passing")
    return "\n".join(lines)
