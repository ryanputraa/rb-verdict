import json
import sys

import httpx
import pytest

from rb_verdict.providers import Command, Echo, Message, ProviderError, make_provider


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
    with pytest.raises(ProviderError, match="HTTP 401.*: bad key"):
        await bad.complete([Message("user", "x")])
    odd = make_provider({"type": "openai", "model": "m"}, httpx.MockTransport(lambda r: httpx.Response(200, json={})))
    with pytest.raises(ProviderError, match="unexpected response"):
        await odd.complete([Message("user", "x")])


async def test_command_provider(tmp_path):
    script = tmp_path / "agent.py"
    script.write_text(
        "import os, sys\nprompt = sys.stdin.read()\n"
        "print(f\"[{os.environ['VERDICT_SYSTEM']}] {prompt.upper()} {os.environ.get('EXTRA', '')}\")\n"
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


async def test_base_url_comes_from_the_config_then_openai_base_url(monkeypatch):
    urls = []
    transport = httpx.MockTransport(lambda r: urls.append(str(r.url)) or httpx.Response(200, json=chat_reply("x")))
    monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:9/reverb/")
    p = make_provider({"type": "openai", "model": "m"}, transport)
    await p.complete([Message("user", "x")])
    p = make_provider({"type": "openai", "model": "m", "base_url": "http://local/v1"}, transport)
    await p.complete([Message("user", "x")])
    assert urls == ["http://127.0.0.1:9/reverb/chat/completions", "http://local/v1/chat/completions"]
    monkeypatch.delenv("OPENAI_BASE_URL")
    assert make_provider({"type": "openai", "model": "m"}).fingerprint["base_url"] == "https://api.openai.com/v1"


async def test_environment_variables_in_settings(monkeypatch):
    monkeypatch.setenv("MODEL", "qwen2.5")
    monkeypatch.setenv("TEAM_TOKEN", "t0k3n")
    monkeypatch.delenv("PORT", raising=False)
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["header"] = request.headers.get("x-team")
        seen["model"] = json.loads(request.content)["model"]
        return httpx.Response(200, json=chat_reply("x"))

    p = make_provider(
        {
            "type": "openai",
            "model": "${MODEL}",
            "base_url": "http://localhost:${PORT:-11434}/v1",
            "headers": {"X-Team": "Bearer ${TEAM_TOKEN}"},
        },
        httpx.MockTransport(handler),
    )
    await p.complete([Message("user", "x")])
    assert seen == {"url": "http://localhost:11434/v1/chat/completions", "header": "Bearer t0k3n", "model": "qwen2.5"}
    with pytest.raises(ProviderError, match=r"\$\{NOPE\} is not set"):
        make_provider({"type": "openai", "model": "${NOPE}"})


def test_fingerprint_has_what_changes_answers_and_no_secrets(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    p = make_provider(
        {
            "id": "a",
            "type": "openai",
            "model": "m",
            "temperature": 0.2,
            "timeout": 5,
            "retries": 1,
            "concurrency": 2,
            "headers": {"Authorization": "Bearer sk-other", "X-Api-Key": "k", "X-Route": "eu"},
        }
    )
    fp = p.fingerprint
    assert fp == {
        "type": "openai",
        "model": "m",
        "temperature": 0.2,
        "headers": {"X-Route": "eu"},
        "base_url": "https://api.openai.com/v1",
    }
    assert "sk-" not in json.dumps(fp)
    cmd = make_provider({"type": "command", "command": "bot", "env": {"MODE": "fast", "API_TOKEN": "x"}})
    assert cmd.fingerprint["env"] == {"MODE": "fast"}


async def test_odd_responses_are_provider_errors():
    def provider(response):
        return make_provider({"type": "openai", "model": "m", "retries": 0}, httpx.MockTransport(lambda r: response))

    with pytest.raises(ProviderError, match="not JSON"):
        await provider(httpx.Response(200, text="<html>gateway</html>")).complete([Message("user", "x")])
    with pytest.raises(ProviderError, match="unexpected response shape"):
        await provider(httpx.Response(200, json={"choices": []})).complete([Message("user", "x")])
    with pytest.raises(ProviderError, match="unexpected response shape"):
        await provider(httpx.Response(200, json=[1])).complete([Message("user", "x")])
    parts = {"choices": [{"message": {"content": [{"type": "text", "text": "Ha"}, {"type": "text", "text": "lo"}]}}]}
    assert (await provider(httpx.Response(200, json=parts)).complete([Message("user", "x")])).text == "Halo"
    refusal = {"choices": [{"message": {"content": None, "refusal": "I can't help with that."}}]}
    assert (await provider(httpx.Response(200, json=refusal)).complete([Message("user", "x")])).text.startswith("I can")
    usage = {"choices": [{"message": {"content": "x"}}], "usage": {"prompt_tokens": "3", "completion_tokens": None}}
    out = await provider(httpx.Response(200, json=usage)).complete([Message("user", "x")])
    assert out.tokens_in is None and out.tokens_out is None


async def test_retries_network_errors_and_latency_leaves_out_the_wait(monkeypatch):
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ConnectError("refused")
        if len(calls) == 2:
            return httpx.Response(503, headers={"retry-after": "0.3"})
        return httpx.Response(200, json=chat_reply("ok"))

    p = make_provider({"type": "openai", "model": "m"}, httpx.MockTransport(handler))
    monkeypatch.setattr("rb_verdict.providers._backoff", lambda attempt, retry_after: 0.3 if retry_after else 0.0)
    out = await p.complete([Message("user", "x")])
    assert out.text == "ok" and len(calls) == 3
    assert out.latency_ms < 250  # the 0.3 s Retry-After wait isn't the model's latency

    down = make_provider({"type": "openai", "model": "m", "retries": 1}, httpx.MockTransport(handler))
    calls.clear()
    calls.append(1)  # so the next call is the first failure... then make every call fail
    always = make_provider(
        {"type": "openai", "model": "m", "retries": 1},
        httpx.MockTransport(lambda r: (_ for _ in ()).throw(httpx.ConnectError("refused"))),
    )
    with pytest.raises(ProviderError, match="ConnectError: refused"):
        await always.complete([Message("user", "x")])
    await down.aclose()


def test_backoff_reads_retry_after():
    from rb_verdict.providers import _backoff

    assert _backoff(0, "2") == 2.0
    assert _backoff(0, "1.5") == 1.5
    assert _backoff(0, "999") == 60.0
    assert _backoff(0, "Wed, 21 Oct 2015 07:28:00 GMT") == 0.0  # in the past
    assert _backoff(3, "soon") == 4.0
    assert _backoff(0, None) == 0.5


async def test_command_failures_are_provider_errors(tmp_path):
    missing = make_provider({"type": "command", "command": ["definitely-not-a-program-verdict"]})
    with pytest.raises(ProviderError, match="can't run 'definitely-not-a-program-verdict'"):
        await missing.complete([Message("user", "x")])
    # numbers in env used to raise TypeError from the subprocess module
    numbers = make_provider(
        {"type": "command", "command": [sys.executable, "-c", "import os; print(os.environ['N'])"], "env": {"N": 3}}
    )
    assert (await numbers.complete([Message("user", "x")])).text == "3"
    quiet = make_provider({"type": "command", "command": [sys.executable, "-c", "raise SystemExit(3)"]})
    with pytest.raises(ProviderError, match="exited 3$"):
        await quiet.complete([Message("user", "x")])


async def test_command_string_is_split_like_a_shell_without_a_shell(tmp_path):
    script = tmp_path / "my agent.py"
    script.write_text("import sys; print(sys.argv[1:], sys.stdin.read())")
    p = make_provider({"type": "command", "command": f'"{sys.executable}" "{script}" --name "Toko Kopi"'})
    out = await p.complete([Message("user", "$(touch pwned); `id` && rm -rf ~")])
    assert out.text == "['--name', 'Toko Kopi'] $(touch pwned); `id` && rm -rf ~"
    assert not (tmp_path / "pwned").exists() and not __import__("pathlib").Path("pwned").exists()


async def test_command_gets_messages_and_big_prompts_only_on_stdin():
    code = (
        "import json, os, sys\n"
        "data = sys.stdin.read()\n"
        "msgs = json.loads(os.environ.get('VERDICT_MESSAGES', '[]'))\n"
        "print(len(data), [m['role'] for m in msgs], 'VERDICT_PROMPT' in os.environ)\n"
    )
    p = make_provider({"type": "command", "command": [sys.executable, "-c", code]})
    out = await p.complete([Message("system", "s"), Message("user", "hi")])
    assert out.text == "2 ['system', 'user'] True"
    big = "x" * 200_000  # over the limit for one environment variable
    out = await p.complete([Message("user", big)])
    assert out.text == "200000 [] False"


async def test_command_timeout_stops_its_children_too(tmp_path):
    marker = tmp_path / "child-still-ran"
    (tmp_path / "child.py").write_text(f"import time\ntime.sleep(1)\nopen({str(marker)!r}, 'w').close()\n")
    (tmp_path / "parent.py").write_text(
        "import pathlib, subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, str(pathlib.Path(__file__).with_name('child.py'))])\n"
        "time.sleep(30)\n"
    )
    p = make_provider({"type": "command", "command": [sys.executable, str(tmp_path / "parent.py")], "timeout": 0.5})
    with pytest.raises(ProviderError, match="timed out after 0.5s"):
        await p.complete([Message("user", "x")])
    await __import__("asyncio").sleep(1.5)
    assert not marker.exists()


def test_which_providers_are_cached():
    assert make_provider({"type": "openai", "model": "m"}).cacheable
    assert not make_provider({"type": "openai", "model": "m", "cache": False}).cacheable
    assert not make_provider({"type": "command", "command": "x"}).cacheable
    assert make_provider({"type": "command", "command": "x", "cache": True}).cacheable
    assert not make_provider({"type": "echo"}).cacheable


async def test_echo_replies():
    e = Echo("e", {"replies": {"Sunday": "Open", 7: "seven"}, "reply": "Asked: {{ prompt }}"})
    assert (await e.complete([Message("user", "Sunday?")])).text == "Open"
    assert (await e.complete([Message("user", "day 7")])).text == "seven"
    assert (await e.complete([Message("user", "Monday?")])).text == "Asked: Monday?"
    assert (await e.complete([])).text == "Asked: "
