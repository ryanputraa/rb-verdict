import json
import sys

import httpx
import pytest

from uji.providers import Command, Echo, Message, ProviderError, make_provider


def chat_reply(text, **usage):
    return {"choices": [{"message": {"role": "assistant", "content": text}}], "usage": usage}


async def test_openai_compatible(monkeypatch):
    monkeypatch.setenv("LOCAL_KEY", "secret")
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=chat_reply("Halo!", prompt_tokens=12, completion_tokens=3))

    p = make_provider(
        {
            "id": "local",
            "type": "openai",
            "base_url": "http://localhost:11434/v1/",
            "model": "llama3.2",
            "temperature": 0,
            "api_key_env": "LOCAL_KEY",
            "extra_body": {"keep_alive": "5m"},
        },
        httpx.MockTransport(handler),
    )
    out = await p.complete([Message("system", "Be brief."), Message("user", "Hi")])
    await p.aclose()
    assert out.text == "Halo!" and out.tokens_in == 12 and out.tokens_out == 3
    assert seen["url"] == "http://localhost:11434/v1/chat/completions"
    assert seen["auth"] == "Bearer secret"
    assert seen["body"] == {
        "model": "llama3.2",
        "messages": [{"role": "system", "content": "Be brief."}, {"role": "user", "content": "Hi"}],
        "temperature": 0,
        "keep_alive": "5m",
    }
    assert "api_key_env" not in p.fingerprint


async def test_openai_retries_then_reports():
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) < 3:
            return httpx.Response(429, headers={"retry-after": "0"})
        return httpx.Response(200, json=chat_reply("ok"))

    p = make_provider({"type": "openai", "model": "m"}, httpx.MockTransport(handler))
    assert (await p.complete([Message("user", "x")])).text == "ok"
    assert len(calls) == 3

    bad = make_provider(
        {"type": "openai", "model": "m", "retries": 0},
        httpx.MockTransport(lambda r: httpx.Response(401, text="bad key")),
    )
    with pytest.raises(ProviderError, match="HTTP 401: bad key"):
        await bad.complete([Message("user", "x")])
    odd = make_provider({"type": "openai", "model": "m"}, httpx.MockTransport(lambda r: httpx.Response(200, json={})))
    with pytest.raises(ProviderError, match="unexpected response"):
        await odd.complete([Message("user", "x")])


async def test_command_provider(tmp_path):
    script = tmp_path / "agent.py"
    script.write_text(
        "import os, sys\nprompt = sys.stdin.read()\n"
        "print(f\"[{os.environ['UJI_SYSTEM']}] {prompt.upper()} {os.environ.get('EXTRA', '')}\")\n"
    )
    p = Command("agent", {"command": [sys.executable, str(script)], "env": {"EXTRA": "!"}})
    out = await p.complete([Message("system", "sys"), Message("user", "halo")])
    assert out.text == "[sys] HALO !"

    failing = Command("f", {"command": [sys.executable, "-c", "import sys; sys.exit('boom')"]})
    with pytest.raises(ProviderError, match="exited 1: boom"):
        await failing.complete([Message("user", "x")])
    slow = Command("s", {"command": [sys.executable, "-c", "import time; time.sleep(5)"], "timeout": 0.2})
    with pytest.raises(ProviderError, match="timed out"):
        await slow.complete([Message("user", "x")])


async def test_echo():
    assert (await Echo("e", {}).complete([Message("user", "hi")])).text == "hi"
    assert (await Echo("e", {"reply": "you said {{prompt}}"}).complete([Message("user", "hi")])).text == "you said hi"


def test_bad_provider_configs():
    with pytest.raises(ProviderError, match="unknown type"):
        make_provider({"type": "carrier-pigeon"})
    with pytest.raises(ProviderError, match="model is required"):
        make_provider({"type": "openai"})
    with pytest.raises(ProviderError, match="command is required"):
        make_provider({"type": "command"})


async def test_command_runs_from_the_config_folder(tmp_path):
    (tmp_path / "bot.py").write_text("print('from the config folder')")
    p = make_provider({"type": "command", "command": [sys.executable, "bot.py"]}, base_dir=tmp_path)
    assert (await p.complete([Message("user", "x")])).text == "from the config folder"
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "bot.py").write_text("print('sub')")
    p = make_provider({"type": "command", "command": [sys.executable, "bot.py"], "cwd": "sub"}, base_dir=tmp_path)
    assert (await p.complete([Message("user", "x")])).text == "sub"
