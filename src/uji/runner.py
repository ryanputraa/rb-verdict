"""Run every test against every prompt and provider it applies to."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

import httpx

from . import __version__
from .assertions import AssertionConfigError, Check, Context, evaluate
from .cache import Cache
from .config import Config, Prompt, TestCase
from .providers import Completion, Message, Provider, ProviderError, make_provider
from .template import TemplateError, render, render_deep


@dataclass
class CaseResult:
    test: str
    prompt: str
    provider: str
    vars: dict[str, Any]
    output: str = ""
    passed: bool = False
    score: float = 0.0
    checks: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None
    latency_ms: float | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    cached: bool = False
    skipped: bool = False

    @property
    def key(self) -> str:
        return f"{self.test} | {self.prompt} | {self.provider}"


@dataclass
class RunResult:
    description: str
    started_at: str
    duration_s: float
    results: list[CaseResult]
    version: str = __version__

    @property
    def summary(self) -> dict[str, Any]:
        ran = [r for r in self.results if not r.skipped]
        by_provider: dict[str, dict[str, int]] = {}
        for r in ran:
            row = by_provider.setdefault(r.provider, {"passed": 0, "failed": 0, "errors": 0})
            row["passed" if r.passed else "errors" if r.error else "failed"] += 1
        return {
            "total": len(ran),
            "passed": sum(r.passed for r in ran),
            "failed": sum(not r.passed and not r.error for r in ran),
            "errors": sum(bool(r.error) for r in ran),
            "skipped": len(self.results) - len(ran),
            "pass_rate": round(sum(r.passed for r in ran) / len(ran), 4) if ran else 0.0,
            "by_provider": by_provider,
        }

    @property
    def ok(self) -> bool:
        return all(r.passed or r.skipped for r in self.results)

    def as_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "description": self.description,
            "started_at": self.started_at,
            "duration_s": round(self.duration_s, 3),
            "summary": self.summary,
            "results": [asdict(r) for r in self.results],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RunResult:
        return cls(
            description=data.get("description", ""),
            started_at=data.get("started_at", ""),
            duration_s=data.get("duration_s", 0.0),
            results=[CaseResult(**r) for r in data.get("results", [])],
            version=data.get("version", "?"),
        )


def build_messages(prompt: Prompt, vars_: dict[str, Any]) -> list[Message]:
    messages = []
    if prompt.system:
        messages.append(Message("system", render(prompt.system, vars_)))
    messages.append(Message("user", render(prompt.template, vars_)))
    return messages


class Runner:
    def __init__(
        self,
        config: Config,
        *,
        cache: Cache | None = None,
        only_providers: list[str] | None = None,
        name_filter: str | None = None,
        concurrency: int | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        on_result: Callable[[CaseResult], None] | None = None,
    ):
        self.config = config
        self.cache = cache
        self.only_providers = only_providers
        self.name_filter = name_filter.lower() if name_filter else None
        self.concurrency = concurrency or config.concurrency
        self.transport = transport
        self.on_result = on_result

    def plan(self) -> list[tuple[TestCase, Prompt, dict[str, Any]]]:
        cases = []
        for test in self.config.tests:
            if self.name_filter and self.name_filter not in test.name.lower():
                continue
            for prompt in self.config.prompts:
                if test.prompts and prompt.id not in test.prompts:
                    continue
                for provider in self.config.providers:
                    if test.providers and provider["id"] not in test.providers:
                        continue
                    if self.only_providers and provider["id"] not in self.only_providers:
                        continue
                    cases.append((test, prompt, provider))
        return cases

    async def run(self) -> RunResult:
        started = time.time()
        plan = self.plan()
        providers: dict[str, Provider] = {}
        for p in self.config.providers:
            providers[p["id"]] = make_provider(p, self.transport, self.config.base_dir)
        limits = {
            pid: asyncio.Semaphore(int(cfg.get("concurrency", self.concurrency)))
            for pid, cfg in ((p["id"], p) for p in self.config.providers)
        }
        overall = asyncio.Semaphore(self.concurrency)

        async def one(test: TestCase, prompt: Prompt, provider_cfg: dict[str, Any]) -> CaseResult:
            async with overall, limits[provider_cfg["id"]]:
                result = await self._case(test, prompt, providers[provider_cfg["id"]], providers)
            if self.on_result:
                self.on_result(result)
            return result

        try:
            results = await asyncio.gather(*(one(*case) for case in plan))
        finally:
            for provider in providers.values():
                await provider.aclose()
        return RunResult(
            description=self.config.description,
            started_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)),
            duration_s=time.time() - started,
            results=list(results),
        )

    async def _case(
        self, test: TestCase, prompt: Prompt, provider: Provider, providers: dict[str, Provider]
    ) -> CaseResult:
        result = CaseResult(test.name, prompt.id, provider.id, test.vars)
        if test.skip:
            result.skipped = True
            return result
        try:
            messages = build_messages(prompt, test.vars)
        except TemplateError as e:
            result.error = f"prompt {prompt.id}: {e}"
            return result
        try:
            completion = await self._complete(provider, messages)
        except ProviderError as e:
            result.error = str(e)
            return result
        result.output = completion.text
        result.latency_ms = round(completion.latency_ms, 1)
        result.tokens_in, result.tokens_out, result.cached = (
            completion.tokens_in,
            completion.tokens_out,
            completion.cached,
        )

        vars_ = {**test.vars, "__judge": self.config.judge, "output": completion.text}
        ctx = Context(vars_, completion, providers, self.config.base_dir)
        checks: list[Check] = []
        try:
            for spec in test.asserts:
                checks.append(await evaluate(render_deep(spec, vars_), completion.text, ctx))
        except (AssertionConfigError, TemplateError) as e:
            result.error = f"assertion: {e}"
        except ProviderError as e:
            result.error = f"judge: {e}"
        except Exception as e:  # keep one odd answer from stopping the whole run
            result.error = f"assertion {spec.get('type')}: {type(e).__name__}: {e}"
        result.checks = [c.as_dict() for c in checks]
        total_weight = sum(c.weight for c in checks) or 1.0
        result.score = round(sum(c.score * c.weight for c in checks) / total_weight, 4) if checks else 1.0
        if result.error:
            result.passed = False
        elif test.threshold is not None:
            result.passed = result.score >= float(test.threshold)
        else:
            result.passed = all(c.passed for c in checks)
        return result

    async def _complete(self, provider: Provider, messages: list[Message]) -> Completion:
        if self.cache is None:
            return await provider.complete(messages)
        key = Cache.key({"id": provider.id, **provider.fingerprint}, messages)
        hit = self.cache.get(key)
        if hit is not None:
            return hit
        completion = await provider.complete(messages)
        self.cache.put(key, completion)
        return completion
