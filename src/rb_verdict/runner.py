"""Run every test against every prompt and provider it applies to."""

from __future__ import annotations

import asyncio
import dataclasses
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

    @property
    def status(self) -> str:
        """``pass``, ``fail``, ``error`` or ``skip``."""
        if self.skipped:
            return "skip"
        if self.error:
            return "error"
        return "pass" if self.passed else "fail"


_CASE_FIELDS = {f.name for f in dataclasses.fields(CaseResult)}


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
        if not isinstance(data, dict) or not isinstance(data.get("results"), list):
            raise ValueError("expected an object with a results list")
        results = []
        for r in data["results"]:
            if not isinstance(r, dict):
                raise ValueError("every result should be an object")
            # Ignore fields from a newer version rather than refusing the whole file.
            results.append(CaseResult(**{k: v for k, v in r.items() if k in _CASE_FIELDS}))
        return cls(
            description=str(data.get("description") or ""),
            started_at=str(data.get("started_at") or ""),
            duration_s=float(data.get("duration_s") or 0.0),
            results=results,
            version=str(data.get("version") or "?"),
        )


def build_messages(prompt: Prompt, vars_: dict[str, Any]) -> list[Message]:
    messages = []
    if prompt.system:
        messages.append(Message("system", render(prompt.system, vars_)))
    messages.append(Message("user", render(prompt.template, vars_)))
    return messages


Plan = list[tuple[TestCase, Prompt, dict[str, Any]]]


class Runner:
    """Runs a config's test matrix.

    Each provider gets at most its ``concurrency`` requests in flight (default: the run's), and the
    whole run at most ``concurrency`` requests. Limits are held only around each request, judge
    requests included, so a slow provider never holds up the others.
    """

    def __init__(
        self,
        config: Config,
        *,
        cache: Cache | None = None,
        only_providers: list[str] | None = None,
        only_prompts: list[str] | None = None,
        name_filter: str | list[str] | None = None,
        concurrency: int | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        on_result: Callable[[CaseResult], None] | None = None,
    ):
        self.config = config
        self.cache = cache
        self.only_providers = only_providers
        self.only_prompts = only_prompts
        filters = [name_filter] if isinstance(name_filter, str) else (name_filter or [])
        self.name_filters = [f.lower() for f in filters if f]
        self.concurrency = concurrency or config.concurrency
        self.transport = transport
        self.on_result = on_result
        self._inflight: dict[str, asyncio.Future[Completion]] = {}

    def plan(self) -> Plan:
        cases = []
        for test in self.config.tests:
            if self.name_filters and not any(f in test.name.lower() for f in self.name_filters):
                continue
            for prompt in self.config.prompts:
                if test.prompts and prompt.id not in test.prompts:
                    continue
                if self.only_prompts and prompt.id not in self.only_prompts:
                    continue
                for provider in self.config.providers:
                    if test.providers and provider["id"] not in test.providers:
                        continue
                    if not test.providers and provider.get("judge_only"):  # it grades, it isn't tested
                        continue
                    if self.only_providers and provider["id"] not in self.only_providers:
                        continue
                    cases.append((test, prompt, provider))
        return cases

    def _needed(self, plan: Plan) -> list[dict[str, Any]]:
        """The providers this run talks to: those under test, and the judges their tests use."""
        ids = {p["id"] for _, _, p in plan}
        for test, _, _ in plan:
            for spec in test.asserts:
                if spec.get("type", "").removeprefix("not-") == "judge":
                    judge = spec.get("provider") or self.config.judge
                    if judge:
                        ids.add(judge)
        return [p for p in self.config.providers if p["id"] in ids]

    async def run(self) -> RunResult:
        started = time.time()
        plan = self.plan()
        providers: dict[str, Provider] = {}
        try:
            for p in self._needed(plan):
                providers[p["id"]] = make_provider(p, self.transport, self.config.base_dir)
            self._limits = {
                pid: asyncio.Semaphore(int(p.config.get("concurrency") or self.concurrency))
                for pid, p in providers.items()
            }
            self._overall = asyncio.Semaphore(self.concurrency)

            async def one(test: TestCase, prompt: Prompt, provider_cfg: dict[str, Any]) -> CaseResult:
                result = await self._case(test, prompt, providers[provider_cfg["id"]], providers)
                if self.on_result:
                    self.on_result(result)
                return result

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
            completion = await self.complete(provider, messages)
        except ProviderError as e:
            result.error = str(e)
            return result
        except Exception as e:  # keep one odd provider failure from stopping the whole run
            result.error = f"{provider.id}: {type(e).__name__}: {e}"
            return result
        result.output = completion.text
        result.latency_ms = round(completion.latency_ms, 1)
        result.tokens_in, result.tokens_out, result.cached = (
            completion.tokens_in,
            completion.tokens_out,
            completion.cached,
        )

        ctx = Context(
            vars=dict(test.vars),
            completion=completion,
            providers=providers,
            base_dir=self.config.base_dir,
            prompt=messages[-1].content,
            judge=self.config.judge,
            complete=self.complete,
        )
        values = {**test.vars, "output": completion.text}
        checks: list[Check] = []
        spec: dict[str, Any] = {}
        try:
            for spec in test.asserts:
                checks.append(await evaluate(render_deep(spec, values), completion.text, ctx))
        except (AssertionConfigError, TemplateError) as e:
            result.error = f"assertion {spec.get('type')}: {e}"
        except ProviderError as e:
            result.error = f"judge: {e}"
        except Exception as e:  # keep one odd answer from stopping the whole run
            result.error = f"assertion {spec.get('type')}: {type(e).__name__}: {e}"
        result.checks = [c.as_dict() for c in checks]
        score = weighted_score(checks)
        result.score = round(score, 4)
        if result.error:
            result.passed = False
        elif test.threshold is not None:
            result.passed = score >= test.threshold - 1e-9
        else:
            counted = [c for c in checks if c.weight > 0] or checks
            result.passed = all(c.passed for c in counted)
        return result

    async def complete(self, provider: Provider, messages: list[Message]) -> Completion:
        """Ask a provider, through the cache and the concurrency limits."""
        if self.cache is None or not provider.cacheable:
            return await self._limited(provider, messages)
        key = Cache.key({"id": provider.id, **provider.fingerprint}, messages)
        hit = self.cache.get(key)
        if hit is not None:
            return hit
        pending = self._inflight.get(key)
        if pending is not None:  # the same request is already on its way: share its answer
            return dataclasses.replace(await asyncio.shield(pending))
        future: asyncio.Future[Completion] = asyncio.get_running_loop().create_future()
        self._inflight[key] = future
        try:
            completion = await self._limited(provider, messages)
            self.cache.put(key, completion)  # inside the try, so a failed write never leaves others waiting
        except asyncio.CancelledError:
            future.cancel()
            raise
        except Exception as e:
            future.set_exception(e)
            future.exception()  # mark retrieved, so a lone failure isn't logged as unhandled
            raise
        finally:
            del self._inflight[key]
        future.set_result(completion)
        return completion

    async def _limited(self, provider: Provider, messages: list[Message]) -> Completion:
        limits = getattr(self, "_limits", {})
        overall = getattr(self, "_overall", None)
        if provider.id not in limits or overall is None:  # used outside run()
            return await provider.complete(messages)
        async with limits[provider.id], overall:
            return await provider.complete(messages)


def weighted_score(checks: list[Check]) -> float:
    """The weighted mean of the checks' scores; 1.0 with no checks.

    Checks with weight 0 are reported but don't count, here or for passing, unless every weight is 0.
    """
    if not checks:
        return 1.0
    total = sum(c.weight for c in checks)
    if total <= 0:
        return sum(c.score for c in checks) / len(checks)
    return sum(c.score * c.weight for c in checks) / total
