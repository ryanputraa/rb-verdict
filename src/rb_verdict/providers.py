"""Where answers come from: an OpenAI-compatible chat endpoint, any command, or a fixed reply."""

from __future__ import annotations

import asyncio
import email.utils
import json
import os
import re
import shlex
import signal
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, ClassVar

import httpx


class ProviderError(RuntimeError):
    pass


@dataclass
class Message:
    role: str
    content: str


@dataclass
class Completion:
    text: str
    latency_ms: float
    tokens_in: int | None = None
    tokens_out: int | None = None
    cached: bool = False
    raw: dict[str, Any] = field(default_factory=dict)


_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
_SECRET_NAME = re.compile(r"auth|key|token|secret|password|passwd|cookie|credential", re.I)


def expand_env(value: Any, where: str, environ: Mapping[str, str] | None = None) -> Any:
    """Replace ``${VAR}`` and ``${VAR:-default}`` in every string of a provider's settings."""
    env = os.environ if environ is None else environ
    if isinstance(value, str):

        def sub(match: re.Match[str]) -> str:
            name, default = match.group(1), match.group(2)
            if name in env and (env[name] or default is None):
                return env[name]
            if default is not None:
                return default
            raise ProviderError(f"{where}: ${{{name}}} is not set")

        return _ENV_REF.sub(sub, value)
    if isinstance(value, list):
        return [expand_env(v, where, env) for v in value]
    if isinstance(value, dict):
        return {k: expand_env(v, where, env) for k, v in value.items()}
    return value


class Provider:
    """Base class. ``id`` names it in results; ``fingerprint`` keys the cache."""

    #: Settings every provider takes.
    COMMON: ClassVar[set[str]] = {"id", "type", "concurrency", "cache", "judge_only"}
    #: Settings this kind of provider takes, checked when the config loads.
    SETTINGS: ClassVar[set[str]] = COMMON
    #: Settings that don't change the answer, so they stay out of the cache key.
    NOT_IN_KEY: ClassVar[set[str]] = {"id", "concurrency", "cache", "judge_only", "timeout", "retries", "api_key_env"}
    #: Whether answers are cached unless the config says ``cache: false``.
    CACHE_BY_DEFAULT: ClassVar[bool] = True

    def __init__(self, id: str, config: dict[str, Any]):
        self.id = id
        self.config = config

    @property
    def cacheable(self) -> bool:
        return bool(self.config.get("cache", self.CACHE_BY_DEFAULT))

    @property
    def fingerprint(self) -> dict[str, Any]:
        """Every setting that can change the answer, and none that hold a secret."""
        out: dict[str, Any] = {}
        for key, value in self.config.items():
            if key in self.NOT_IN_KEY:
                continue
            if key in ("headers", "env") and isinstance(value, dict):
                value = {k: v for k, v in value.items() if not _SECRET_NAME.search(str(k))}
            out[key] = value
        return out

    async def complete(self, messages: list[Message]) -> Completion:
        raise NotImplementedError

    async def aclose(self) -> None:
        pass


class OpenAICompatible(Provider):
    """``POST {base_url}/chat/completions``: OpenAI, and the many servers that copy its API
    (Ollama, vLLM, LM Studio, llama.cpp, OpenRouter, Groq, Together...)."""

    BODY = (
        "temperature",
        "max_tokens",
        "max_completion_tokens",
        "top_p",
        "seed",
        "stop",
        "response_format",
        "frequency_penalty",
        "presence_penalty",
        "logit_bias",
        "reasoning_effort",
        "user",
    )
    SETTINGS: ClassVar[set[str]] = Provider.COMMON | {
        "model",
        "base_url",
        "api_key_env",
        "headers",
        "extra_body",
        "timeout",
        "retries",
        *BODY,
    }
    RETRY_STATUSES = {408, 409, 429, 500, 502, 503, 504}

    def __init__(self, id: str, config: dict[str, Any], transport: httpx.AsyncBaseTransport | None = None):
        super().__init__(id, config)
        if not config.get("model"):
            raise ProviderError(f"provider {id}: model is required")
        # Like the official clients: an explicit base_url, else $OPENAI_BASE_URL, else OpenAI.
        # That is also how `reverb run -- verdict run` points Verdict at its recordings.
        base_url = config.get("base_url") or os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1"
        self.base_url = str(base_url).rstrip("/")
        headers = {"Content-Type": "application/json"}
        self.key_env = str(config.get("api_key_env", "OPENAI_API_KEY"))
        key = os.environ.get(self.key_env)
        if key:
            headers["Authorization"] = f"Bearer {key}"
        for name, value in (config.get("headers") or {}).items():
            headers[str(name)] = str(value)
        self.has_key = any(k.lower() in ("authorization", "api-key", "x-api-key") for k in headers)
        try:
            timeout = float(config.get("timeout", 120))
            self.retries = int(config.get("retries", 3))
        except (TypeError, ValueError) as e:
            raise ProviderError(f"provider {id}: timeout and retries should be numbers") from e
        self.client = httpx.AsyncClient(base_url=self.base_url, headers=headers, timeout=timeout, transport=transport)

    @property
    def fingerprint(self) -> dict[str, Any]:
        return {**super().fingerprint, "base_url": self.base_url}

    def body(self, messages: list[Message]) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.config["model"],
            "messages": [{"role": m.role, "content": m.content} for m in messages],
        }
        for key in self.BODY:
            if key in self.config:
                body[key] = self.config[key]
        body.update(self.config.get("extra_body") or {})
        return body

    async def complete(self, messages: list[Message]) -> Completion:
        body = self.body(messages)
        for attempt in range(self.retries + 1):
            started = time.perf_counter()  # latency of the answer, not of the retries before it
            try:
                response = await self.client.post("/chat/completions", json=body)
            except httpx.TransportError as e:
                if attempt == self.retries:
                    raise ProviderError(f"{self.id}: {type(e).__name__}: {e or 'no details'}") from e
                await asyncio.sleep(_backoff(attempt, None))
                continue
            except httpx.HTTPError as e:
                raise ProviderError(f"{self.id}: {type(e).__name__}: {e}") from e
            latency_ms = (time.perf_counter() - started) * 1000
            if response.status_code in self.RETRY_STATUSES and attempt < self.retries:
                await asyncio.sleep(_backoff(attempt, response.headers.get("retry-after")))
                continue
            if response.status_code >= 400:
                hint = ""
                if response.status_code == 401 and not self.has_key:
                    hint = f" (no API key was sent: set ${self.key_env} or api_key_env)"
                raise ProviderError(f"{self.id}: HTTP {response.status_code}{hint}: {response.text[:300]}")
            break
        try:
            data = response.json()
        except ValueError as e:
            raise ProviderError(f"{self.id}: the response is not JSON: {response.text[:300]!r}") from e
        try:
            message = data["choices"][0]["message"]
            text = _content_text(message.get("content"))
            if not text and isinstance(message.get("refusal"), str):
                text = message["refusal"]
        except (KeyError, IndexError, TypeError, AttributeError) as e:
            raise ProviderError(f"{self.id}: unexpected response shape: {str(data)[:300]}") from e
        usage = data.get("usage") if isinstance(data, dict) else None
        usage = usage if isinstance(usage, dict) else {}
        return Completion(
            text=text,
            latency_ms=latency_ms,
            tokens_in=_int_or_none(usage.get("prompt_tokens")),
            tokens_out=_int_or_none(usage.get("completion_tokens")),
            raw=data,
        )

    async def aclose(self) -> None:
        await self.client.aclose()


def _content_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):  # content parts: [{"type": "text", "text": "..."}]
        return "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in content)
    raise TypeError(f"content is {type(content).__name__}")


def _int_or_none(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _backoff(attempt: int, retry_after: str | None) -> float:
    if retry_after:
        try:
            return max(0.0, min(float(retry_after), 60.0))
        except ValueError:
            try:
                when = email.utils.parsedate_to_datetime(retry_after)
            except (TypeError, ValueError, IndexError):
                when = None
            if when is not None and when.tzinfo is not None:
                return max(0.0, min(when.timestamp() - time.time(), 60.0))
    return min(0.5 * 2**attempt, 30.0)


class Command(Provider):
    """Run a program with the prompt on stdin and read the answer from stdout.

    Good for testing a whole agent rather than one model call. The program also gets the prompt in
    ``VERDICT_PROMPT``, the system prompt in ``VERDICT_SYSTEM`` and every message as JSON in
    ``VERDICT_MESSAGES`` (each left out when it's too big for an environment variable).

    The command is run directly, never through a shell, so nothing in a test or an answer can
    inject shell syntax. Answers aren't cached unless the provider sets ``cache: true``, because the
    program can change without its command line changing.
    """

    SETTINGS: ClassVar[set[str]] = Provider.COMMON | {"command", "cwd", "env", "timeout"}
    CACHE_BY_DEFAULT = False
    ENV_LIMIT = 64 * 1024  # Linux refuses a single variable over 128 KiB

    def __init__(self, id: str, config: dict[str, Any], base_dir: str | os.PathLike[str] | None = None):
        super().__init__(id, config)
        command = config.get("command")
        if isinstance(command, str):
            command = shlex.split(command)
        if not command:
            raise ProviderError(f"provider {id}: command is required")
        if not isinstance(command, list):
            raise ProviderError(f"provider {id}: command should be a list or a string")
        self.command = [str(c) for c in command]
        try:
            self.timeout = float(config.get("timeout", 120))
        except (TypeError, ValueError) as e:
            raise ProviderError(f"provider {id}: timeout should be a number") from e
        env = config.get("env") or {}
        if not isinstance(env, dict):
            raise ProviderError(f"provider {id}: env should be a mapping")
        self.env = {str(k): "" if v is None else str(v) for k, v in env.items()}
        # Relative paths in the command resolve from the config file's folder, like everything else.
        base = os.fspath(base_dir) if base_dir is not None else None
        cwd = config.get("cwd")
        self.cwd = os.path.join(base, cwd) if base and cwd and not os.path.isabs(cwd) else (cwd or base)

    async def complete(self, messages: list[Message]) -> Completion:
        system = "\n\n".join(m.content for m in messages if m.role == "system")
        prompt = "\n\n".join(m.content for m in messages if m.role != "system")
        extra = {
            "VERDICT_PROMPT": prompt,
            "VERDICT_SYSTEM": system,
            "VERDICT_MESSAGES": json.dumps(
                [{"role": m.role, "content": m.content} for m in messages], ensure_ascii=False
            ),
        }
        env = {**os.environ, **{k: v for k, v in extra.items() if len(v.encode()) < self.ENV_LIMIT}, **self.env}
        started = time.perf_counter()
        try:
            proc = await asyncio.create_subprocess_exec(
                *self.command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                cwd=self.cwd,
                start_new_session=True,  # its own process group, so a timeout stops its children too
            )
        except OSError as e:
            raise ProviderError(f"{self.id}: can't run {self.command[0]!r}: {e.strerror or e}") from e
        try:
            out, err = await asyncio.wait_for(proc.communicate(prompt.encode()), self.timeout)
        except TimeoutError as e:
            _kill(proc)
            await proc.wait()
            raise ProviderError(f"{self.id}: timed out after {self.timeout:g}s") from e
        except asyncio.CancelledError:
            _kill(proc)
            raise
        if proc.returncode != 0:
            tail = err.decode(errors="replace").strip()[-300:]
            raise ProviderError(f"{self.id}: exited {proc.returncode}" + (f": {tail}" if tail else ""))
        return Completion(out.decode(errors="replace").strip(), (time.perf_counter() - started) * 1000)


def _kill(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    try:
        if hasattr(os, "killpg"):
            os.killpg(proc.pid, signal.SIGKILL)
        else:  # pragma: no cover - Windows
            proc.kill()
    except ProcessLookupError:
        pass


class Echo(Provider):
    """Replies with a fixed ``reply`` (a template over the prompt), or repeats the prompt.

    ``replies`` maps a substring of the prompt to a reply, for a scripted conversation. For trying
    a config without spending anything, and for tests. Never cached: it's free.
    """

    SETTINGS: ClassVar[set[str]] = Provider.COMMON | {"reply", "replies"}
    CACHE_BY_DEFAULT = False

    async def complete(self, messages: list[Message]) -> Completion:
        from .template import render

        prompt = messages[-1].content if messages else ""
        reply = self.config.get("reply")
        replies = self.config.get("replies")  # {"substring in prompt": "reply"}
        text = prompt
        if replies:
            text = next((str(r) for k, r in replies.items() if str(k) in prompt), None) or (
                render(str(reply), {"prompt": prompt}) if reply is not None else prompt
            )
        elif reply is not None:
            text = render(str(reply), {"prompt": prompt})
        return Completion(text, 0.0)


TYPES: dict[str, type[Provider]] = {"openai": OpenAICompatible, "command": Command, "echo": Echo}


def make_provider(
    config: dict[str, Any],
    transport: httpx.AsyncBaseTransport | None = None,
    base_dir: str | os.PathLike[str] | None = None,
) -> Provider:
    kind = config.get("type", "openai")
    pid = str(config.get("id") or kind)
    if kind not in TYPES:
        raise ProviderError(f"provider {pid}: unknown type {kind!r} (use {', '.join(TYPES)})")
    config = expand_env(config, f"provider {pid}")
    if kind == "openai":
        return OpenAICompatible(pid, config, transport)
    if kind == "command":
        return Command(pid, config, base_dir)
    return TYPES[kind](pid, config)
