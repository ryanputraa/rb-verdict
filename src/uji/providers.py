"""Where answers come from: an OpenAI-compatible chat endpoint, any command, or a fixed reply."""

from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass, field
from typing import Any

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


class Provider:
    """Base class. ``id`` names it in results; ``fingerprint`` keys the cache."""

    def __init__(self, id: str, config: dict[str, Any]):
        self.id = id
        self.config = config

    @property
    def fingerprint(self) -> dict[str, Any]:
        return {k: v for k, v in self.config.items() if k not in ("id", "api_key_env", "concurrency", "timeout")}

    async def complete(self, messages: list[Message]) -> Completion:
        raise NotImplementedError

    async def aclose(self) -> None:
        pass


class OpenAICompatible(Provider):
    """``POST {base_url}/chat/completions``: OpenAI, and the many servers that copy its API
    (Ollama, vLLM, LM Studio, llama.cpp, OpenRouter, Groq, Together...)."""

    RETRY_STATUSES = {408, 409, 429, 500, 502, 503, 504}

    def __init__(self, id: str, config: dict[str, Any], transport: httpx.AsyncBaseTransport | None = None):
        super().__init__(id, config)
        if not config.get("model"):
            raise ProviderError(f"provider {id}: model is required")
        base_url = config.get("base_url", "https://api.openai.com/v1").rstrip("/")
        headers = {"Content-Type": "application/json"}
        key_env = config.get("api_key_env", "OPENAI_API_KEY")
        key = os.environ.get(key_env)
        if key:
            headers["Authorization"] = f"Bearer {key}"
        headers.update(config.get("headers", {}))
        self.client = httpx.AsyncClient(
            base_url=base_url, headers=headers, timeout=float(config.get("timeout", 120)), transport=transport
        )
        self.retries = int(config.get("retries", 3))

    async def complete(self, messages: list[Message]) -> Completion:
        body: dict[str, Any] = {
            "model": self.config["model"],
            "messages": [{"role": m.role, "content": m.content} for m in messages],
        }
        for key in ("temperature", "max_tokens", "top_p", "seed", "stop", "response_format"):
            if key in self.config:
                body[key] = self.config[key]
        body.update(self.config.get("extra_body", {}))
        started = time.perf_counter()
        for attempt in range(self.retries + 1):
            try:
                response = await self.client.post("/chat/completions", json=body)
            except httpx.TransportError as e:
                if attempt == self.retries:
                    raise ProviderError(f"{self.id}: {type(e).__name__}: {e}") from e
                await asyncio.sleep(_backoff(attempt, None))
                continue
            if response.status_code in self.RETRY_STATUSES and attempt < self.retries:
                await asyncio.sleep(_backoff(attempt, response.headers.get("retry-after")))
                continue
            if response.status_code >= 400:
                raise ProviderError(f"{self.id}: HTTP {response.status_code}: {response.text[:300]}")
            break
        data = response.json()
        try:
            text = data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as e:
            raise ProviderError(f"{self.id}: unexpected response shape: {str(data)[:300]}") from e
        usage = data.get("usage") or {}
        return Completion(
            text=text,
            latency_ms=(time.perf_counter() - started) * 1000,
            tokens_in=usage.get("prompt_tokens"),
            tokens_out=usage.get("completion_tokens"),
            raw=data,
        )

    async def aclose(self) -> None:
        await self.client.aclose()


def _backoff(attempt: int, retry_after: str | None) -> float:
    if retry_after and retry_after.strip().isdigit():
        return min(float(retry_after), 60.0)
    return min(0.5 * 2**attempt, 30.0)


class Command(Provider):
    """Run a program with the prompt on stdin and read the answer from stdout.

    Good for testing a whole agent rather than one model call. The program also gets the prompt in
    ``UJI_PROMPT`` and the system prompt in ``UJI_SYSTEM``.
    """

    def __init__(self, id: str, config: dict[str, Any], base_dir: str | os.PathLike | None = None):
        super().__init__(id, config)
        command = config.get("command")
        if isinstance(command, str):
            command = command.split()
        if not command:
            raise ProviderError(f"provider {id}: command is required")
        self.command = [str(c) for c in command]
        self.timeout = float(config.get("timeout", 120))
        # Relative paths in the command resolve from the config file's folder, like everything else.
        base = os.fspath(base_dir) if base_dir is not None else None
        cwd = config.get("cwd")
        self.cwd = os.path.join(base, cwd) if base and cwd and not os.path.isabs(cwd) else (cwd or base)

    async def complete(self, messages: list[Message]) -> Completion:
        system = "\n\n".join(m.content for m in messages if m.role == "system")
        prompt = "\n\n".join(m.content for m in messages if m.role != "system")
        env = {**os.environ, "UJI_PROMPT": prompt, "UJI_SYSTEM": system, **self.config.get("env", {})}
        started = time.perf_counter()
        proc = await asyncio.create_subprocess_exec(
            *self.command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            cwd=self.cwd,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(prompt.encode()), self.timeout)
        except TimeoutError as e:
            proc.kill()
            await proc.wait()
            raise ProviderError(f"{self.id}: timed out after {self.timeout:g}s") from e
        if proc.returncode != 0:
            raise ProviderError(f"{self.id}: exited {proc.returncode}: {err.decode(errors='replace')[-300:]}")
        return Completion(out.decode(errors="replace").strip(), (time.perf_counter() - started) * 1000)


class Echo(Provider):
    """Replies with a fixed ``reply`` (a template over the prompt), or repeats the prompt.

    For trying a config without spending anything, and for tests.
    """

    async def complete(self, messages: list[Message]) -> Completion:
        from .template import render

        prompt = messages[-1].content if messages else ""
        reply = self.config.get("reply")
        replies = self.config.get("replies")  # {"substring in prompt": "reply"}
        text = prompt
        if replies:
            text = next((r for k, r in replies.items() if k in prompt), reply if reply is not None else prompt)
        elif reply is not None:
            text = render(reply, {"prompt": prompt})
        return Completion(text, 0.0)


TYPES = {"openai": OpenAICompatible, "command": Command, "echo": Echo}


def make_provider(
    config: dict[str, Any],
    transport: httpx.AsyncBaseTransport | None = None,
    base_dir: str | os.PathLike | None = None,
) -> Provider:
    kind = config.get("type", "openai")
    pid = config.get("id") or kind
    if kind not in TYPES:
        raise ProviderError(f"provider {pid}: unknown type {kind!r} (use {', '.join(TYPES)})")
    if kind == "openai":
        return OpenAICompatible(pid, config, transport)
    if kind == "command":
        return Command(pid, config, base_dir)
    return TYPES[kind](pid, config)
