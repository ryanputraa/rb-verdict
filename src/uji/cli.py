"""``uji run``, ``uji compare`` and ``uji init``."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

import httpx

from . import __version__, report
from .cache import Cache
from .compare import compare, render
from .config import STARTER, ConfigError, load
from .providers import ProviderError
from .runner import Runner, RunResult


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="uji", description="Test prompts and AI agents like code.")
    p.add_argument("--version", action="version", version=f"uji {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="run the tests in a config")
    run.add_argument("-c", "--config", default="uji.yaml")
    run.add_argument("-p", "--provider", action="append", help="only these providers (repeatable)")
    run.add_argument("-k", "--filter", help="only tests whose name contains this")
    run.add_argument("-j", "--concurrency", type=int, help="requests in flight (default from config, or 4)")
    run.add_argument("--no-cache", action="store_true", help="always ask the providers")
    run.add_argument("--cache-dir", default=".uji", help="where answers are cached (default .uji)")
    run.add_argument("-o", "--output", help="write results as JSON (for uji compare)")
    run.add_argument("--junit", help="write JUnit XML for CI")
    run.add_argument("--html", help="write a self-contained HTML report")
    run.add_argument("--markdown", help="write a Markdown summary (e.g. $GITHUB_STEP_SUMMARY)")
    run.add_argument("-v", "--verbose", action="store_true", help="show every answer")
    run.add_argument("--no-color", action="store_true")

    cmp_ = sub.add_parser("compare", help="compare two result files and fail on regressions")
    cmp_.add_argument("before")
    cmp_.add_argument("after")

    init = sub.add_parser("init", help="write a starter uji.yaml")
    init.add_argument("path", nargs="?", default="uji.yaml")
    return p


async def _run(args: argparse.Namespace, out: TextIO, transport: httpx.AsyncBaseTransport | None) -> int:
    config = load(args.config)
    cache = None if args.no_cache else Cache(Path(args.cache_dir) / "cache.db")
    runner = Runner(
        config,
        cache=cache,
        only_providers=args.provider,
        name_filter=args.filter,
        concurrency=args.concurrency,
        transport=transport,
    )
    if not runner.plan():
        out.write("no tests matched\n")
        return 1
    try:
        result = await runner.run()
    finally:
        if cache:
            cache.close()
    color = not args.no_color and out.isatty() and "NO_COLOR" not in os.environ
    out.write(report.terminal(result, color=color, verbose=args.verbose) + "\n")
    if args.output:
        report.write(args.output, report.to_json(result))
    if args.junit:
        report.write(args.junit, report.junit(result))
    if args.html:
        report.write(args.html, report.html_report(result))
    if args.markdown:
        with open(args.markdown, "a", encoding="utf-8") as f:
            f.write(report.markdown(result))
    return 0 if result.ok else 1


def _compare(args: argparse.Namespace, out: TextIO) -> int:
    runs = []
    for path in (args.before, args.after):
        try:
            runs.append(RunResult.from_dict(json.loads(Path(path).read_text(encoding="utf-8"))))
        except (OSError, ValueError, TypeError, AttributeError) as e:
            raise ConfigError(f"{path}: not a uji results file ({e})") from e
    diff = compare(*runs)
    out.write(render(diff, *runs) + "\n")
    return 0 if diff.ok else 1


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
            path = Path(args.path)
            if path.exists():
                err.write(f"uji: {path} already exists\n")
                return 1
            path.write_text(STARTER, encoding="utf-8")
            out.write(f"wrote {path}; edit the provider, then run `uji run`\n")
            return 0
        if args.command == "compare":
            return _compare(args, out)
        return asyncio.run(_run(args, out, transport))
    except (ConfigError, ProviderError) as e:
        err.write(f"uji: {e}\n")
        return 2


if __name__ == "__main__":
    sys.exit(main())
