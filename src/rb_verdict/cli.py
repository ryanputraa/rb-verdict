"""``verdict run``, ``verdict compare``, ``verdict init`` and ``verdict cache clear``.

Exit codes: 0 when everything passed, 1 when a test failed (``run``) or something regressed
(``compare``), and 2 for a problem with the config, a results file or the command line.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

import httpx

from . import __version__, report
from . import compare as comparing
from .cache import Cache
from .config import STARTER, ConfigError, load
from .providers import ProviderError
from .runner import CaseResult, Runner, RunResult


class UsageError(Exception):
    pass


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="verdict", description="Test prompts and AI agents like code.")
    p.add_argument("--version", action="version", version=f"verdict {__version__}")
    sub = p.add_subparsers(dest="command", required=True, metavar="{run,compare,init,cache}")

    run = sub.add_parser("run", help="run the tests in a config")
    run.add_argument("-c", "--config", default="verdict.yaml", help="the config file (default verdict.yaml)")
    run.add_argument("-p", "--provider", action="append", help="only this provider (repeatable)")
    run.add_argument("--prompt", action="append", help="only this prompt (repeatable)")
    run.add_argument(
        "-k", "--filter", action="append", help="only tests whose name contains this, ignoring case (repeatable)"
    )
    run.add_argument("-j", "--concurrency", type=int, help="requests in flight (default from config, or 4)")
    run.add_argument("--no-cache", action="store_true", help="always ask the providers")
    run.add_argument("--cache-dir", default=".verdict", help="where answers are cached (default .verdict)")
    run.add_argument("--list", action="store_true", help="list the cases that would run, and stop")
    run.add_argument(
        "--min-pass-rate",
        type=float,
        metavar="RATE",
        help="exit 0 when at least this share of cases pass (0 to 1), instead of requiring all",
    )
    run.add_argument("-o", "--output", help="write results as JSON (for verdict compare)")
    run.add_argument("--junit", help="write JUnit XML for CI")
    run.add_argument("--html", help="write a self-contained HTML report")
    run.add_argument("--markdown", help="append a Markdown summary to this file (e.g. $GITHUB_STEP_SUMMARY)")
    run.add_argument("-v", "--verbose", action="store_true", help="show every answer")
    run.add_argument("--no-color", action="store_true", help="plain text (also when NO_COLOR is set)")

    cmp_ = sub.add_parser("compare", help="compare two result files and fail on regressions")
    cmp_.add_argument("before", help="results of the baseline run (verdict run -o)")
    cmp_.add_argument("after", help="results of the new run")
    cmp_.add_argument("--markdown", help="append the comparison as Markdown to this file")

    init = sub.add_parser("init", help="write a starter verdict.yaml")
    init.add_argument("path", nargs="?", default="verdict.yaml")

    cache = sub.add_parser("cache", help="manage cached answers")
    cache.add_argument("action", choices=["clear"])
    cache.add_argument("--cache-dir", default=".verdict", help="where answers are cached (default .verdict)")
    return p


class _Progress:
    """A ``12/40`` counter on stderr while a run is going, when stderr is a terminal."""

    def __init__(self, err: TextIO, total: int, enabled: bool):
        self.err, self.total, self.done = err, total, 0
        self.enabled = enabled and total > 1

    def __call__(self, result: CaseResult) -> None:
        self.done += 1
        if self.enabled:
            self.err.write(f"\r  {self.done}/{self.total} ")
            self.err.flush()

    def finish(self) -> None:
        if self.enabled:
            self.err.write("\r" + " " * (len(str(self.total)) * 2 + 4) + "\r")
            self.err.flush()


def _isatty(stream: TextIO) -> bool:
    try:
        return stream.isatty()
    except (AttributeError, ValueError):
        return False


async def _run(args: argparse.Namespace, out: TextIO, err: TextIO, transport: httpx.AsyncBaseTransport | None) -> int:
    if args.min_pass_rate is not None and not 0 <= args.min_pass_rate <= 1:
        raise UsageError("--min-pass-rate should be from 0 to 1")
    if args.concurrency is not None and args.concurrency < 1:
        raise UsageError("--concurrency should be at least 1")
    config = load(args.config)
    for flag, wanted, known in (
        ("--provider", args.provider, [p["id"] for p in config.providers]),
        ("--prompt", args.prompt, [p.id for p in config.prompts]),
    ):
        unknown = [w for w in wanted or [] if w not in known]
        if unknown:
            raise UsageError(f"{flag}: no {flag[2:]} {unknown[0]!r} in {args.config} (there's {', '.join(known)})")
    runner = Runner(
        config,
        only_providers=args.provider,
        only_prompts=args.prompt,
        name_filter=args.filter,
        concurrency=args.concurrency,
        transport=transport,
    )
    plan = runner.plan()
    if not plan:
        out.write("no tests matched\n")
        return 1
    if args.list:
        for test, prompt, provider in plan:
            out.write(f"{test.name} | {prompt.id} | {provider['id']}{'  (skip)' if test.skip else ''}\n")
        out.write(f"{len(plan)} cases\n")
        return 0
    progress = _Progress(err, len(plan), _isatty(err) and not args.verbose)
    runner.on_result = progress
    runner.cache = None if args.no_cache else Cache(Path(args.cache_dir) / "cache.db")
    try:
        result = await runner.run()
    finally:
        progress.finish()
        if runner.cache:
            runner.cache.close()
    color = not args.no_color and _isatty(out) and "NO_COLOR" not in os.environ
    out.write(report.terminal(result, color=color, verbose=args.verbose) + "\n")
    if args.output:
        report.write(args.output, report.to_json(result))
    if args.junit:
        report.write(args.junit, report.junit(result))
    if args.html:
        report.write(args.html, report.html_report(result))
    if args.markdown:
        _append(args.markdown, report.markdown(result))
    if args.min_pass_rate is not None:
        s = result.summary
        rate = s["passed"] / s["total"] if s["total"] else 0.0  # not the rounded pass_rate, which can round up
        ok = rate >= args.min_pass_rate - 1e-9
        out.write(f"pass rate {rate:.1%} {'meets' if ok else 'is under'} the minimum of {args.min_pass_rate:.1%}\n")
        return 0 if ok else 1
    return 0 if result.ok else 1


def _append(path: str, text: str) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(text)


def _read_results(path: str) -> RunResult:
    try:
        return RunResult.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError) as e:
        raise UsageError(f"{path}: not a Verdict results file ({e})") from e


def _compare(args: argparse.Namespace, out: TextIO) -> int:
    before, after = _read_results(args.before), _read_results(args.after)
    diff = comparing.compare(before, after)
    out.write(comparing.render(diff, before, after) + "\n")
    if args.markdown:
        _append(args.markdown, comparing.markdown(diff, before, after))
    return 0 if diff.ok else 1


def _init(args: argparse.Namespace, out: TextIO) -> int:
    path = Path(args.path)
    if path.exists():
        raise UsageError(f"{path} already exists")
    path.write_text(STARTER, encoding="utf-8")
    out.write(f"wrote {path}; point the provider at a model you have, then run `verdict run`\n")
    return 0


def _cache(args: argparse.Namespace, out: TextIO) -> int:
    path = Path(args.cache_dir) / "cache.db"
    if not path.exists():
        out.write(f"no cache at {path}\n")
        return 0
    with Cache(path) as cache:
        removed = cache.clear()
    out.write(f"removed {removed} cached answers from {path}\n")
    return 0


def main(
    argv: Sequence[str] | None = None,
    *,
    out: TextIO | None = None,
    err: TextIO | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> int:
    out = out or sys.stdout
    err = err or sys.stderr
    args = _parser().parse_args(argv)
    try:
        if args.command == "init":
            return _init(args, out)
        if args.command == "compare":
            return _compare(args, out)
        if args.command == "cache":
            return _cache(args, out)
        return asyncio.run(_run(args, out, err, transport))
    except (ConfigError, ProviderError, UsageError) as e:
        err.write(f"verdict: {e}\n")
        return 2
    except (OSError, sqlite3.Error) as e:
        err.write(f"verdict: {type(e).__name__}: {e}\n")
        return 2
    except KeyboardInterrupt:
        err.write("verdict: interrupted\n")
        return 130


if __name__ == "__main__":
    sys.exit(main())
