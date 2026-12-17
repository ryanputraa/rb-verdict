import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest

from rb_verdict.assertions import Check
from rb_verdict.cache import Cache
from rb_verdict.config import parse
from rb_verdict.providers import Completion, Provider
from rb_verdict.runner import Runner, RunResult, weighted_score

CONFIG = {
    "description": "shop bot",
    "providers": [
        {"id": "good", "type": "echo", "replies": {"Sunday": "Toko is open Sunday 9-3."}, "reply": "Ask Toko."},
        {"id": "rude", "type": "echo", "reply": "I'm sorry, but I can't help with that."},
    ],
    "prompts": [
        {"id": "short", "system": "You work at {{ shop }}.", "template": "Q: {{ q }}"},
        {"id": "long", "template": "Please answer kindly: {{ q }}"},
    ],
    "defaults": {"vars": {"shop": "Toko"}, "assert": ["not-refusal"]},
    "tests": [
        {"name": "hours", "vars": {"q": "Open on Sunday?"}, "assert": [{"type": "icontains", "value": "{{ shop }}"}]},
        {"name": "only good", "providers": ["good"], "prompts": ["short"], "vars": {"q": "x"}},
        {"name": "skipped", "skip": True, "vars": {"q": "x"}},
        {"name": "broken template", "prompt": "short", "provider": "good", "vars": {"nope": 1}},
    ],
}


def config(**changes):
    return parse({**CONFIG, **changes}, Path("verdict.yaml"))


async def test_runs_the_matrix():
    run = await Runner(config()).run()
    keys = [(r.test, r.prompt, r.provider) for r in run.results]
    assert len(keys) == 4 + 1 + 4 + 1
    hours_good = next(r for r in run.results if r.test == "hours" and r.provider == "good" and r.prompt == "short")
    assert hours_good.passed and hours_good.output == "Toko is open Sunday 9-3."
    hours_rude = next(r for r in run.results if r.test == "hours" and r.provider == "rude" and r.prompt == "short")
    assert not hours_rude.passed and hours_rude.score == 0.0
    broken = next(r for r in run.results if r.test == "broken template")
    assert broken.error == "prompt short: no value for {{ q }}"
    s = run.summary
    assert (s["total"], s["passed"], s["failed"], s["errors"], s["skipped"]) == (6, 3, 2, 1, 4)
    assert s["by_provider"]["rude"] == {"passed": 0, "failed": 2, "errors": 0}
    assert not run.ok


async def test_filters():
    runner = Runner(config(), only_providers=["good"], name_filter="HOURS")
    assert {(t.name, p.id, prov["id"]) for t, p, prov in runner.plan()} == {
        ("hours", "short", "good"),
        ("hours", "long", "good"),
    }


async def test_threshold_and_weights():
    cfg = config(
        tests=[
            {
                "name": "weighted",
                "threshold": 0.7,
                "vars": {"q": "Sunday"},
                "provider": "good",
                "prompt": "long",
                "assert": [
                    {"type": "icontains", "value": "Toko", "weight": 3},
                    {"type": "icontains", "value": "Monday", "weight": 1},
                ],
            }
        ]
    )
    (result,) = (await Runner(cfg).run()).results
    # not-refusal (from defaults, weight 1) passes, Toko (weight 3) passes, Monday (weight 1) fails: 4 / 5
    assert result.score == 0.8
    assert result.passed  # over the 0.7 threshold even though one check failed


async def test_cache_and_openai_over_http(tmp_path):
    calls = []

    def handler(request):
        calls.append(json.loads(request.content)["messages"])
        return httpx.Response(200, json={"choices": [{"message": {"content": "Toko opens at 9"}}]})

    cfg = parse(
        {
            "providers": [{"id": "api", "type": "openai", "model": "m"}],
            "prompts": ["{{ q }}"],
            "tests": [{"name": "a", "vars": {"q": "when?"}, "assert": ["icontains: toko"]}],
        },
        tmp_path / "verdict.yaml",
    )
    cache = Cache(tmp_path / ".verdict" / "cache.db")
    first = await Runner(cfg, cache=cache, transport=httpx.MockTransport(handler)).run()
    second = await Runner(cfg, cache=cache, transport=httpx.MockTransport(handler)).run()
    assert len(calls) == 1
    assert first.results[0].passed and not first.results[0].cached
    assert second.results[0].cached and second.results[0].output == "Toko opens at 9"
    assert cache.clear() == 1
    cache.close()


async def test_results_round_trip():
    run = await Runner(config()).run()
    again = RunResult.from_dict(json.loads(json.dumps(run.as_dict())))
    assert again.summary == run.summary
    assert [r.key for r in again.results] == [r.key for r in run.results]


async def test_the_order_agent_example_passes():
    from rb_verdict.config import load

    run = await Runner(load(Path(__file__).parent.parent / "examples" / "order-agent" / "verdict.yaml")).run()
    assert run.ok, [(r.test, r.error, r.checks) for r in run.results if not r.passed]
    assert run.summary["total"] == 6


def test_weighted_score():
    assert weighted_score([]) == 1.0
    checks = [Check("a", True, 1.0, "", 3), Check("b", False, 0.0, "", 1), Check("c", False, 0.0, "", 0)]
    assert weighted_score(checks) == 0.75  # weight 0 doesn't count
    assert weighted_score([Check("a", True, 1.0, "", 0), Check("b", False, 0.0, "", 0)]) == 0.5


async def test_weight_zero_is_informational_and_exact_thresholds_pass():
    cfg = config(
        defaults={"vars": {"shop": "Toko"}},
        tests=[
            {
                "name": "info",
                "provider": "good",
                "prompt": "long",
                "vars": {"q": "Sunday"},
                "assert": [
                    {"type": "icontains", "value": "Toko"},
                    {"type": "icontains", "value": "Monday", "weight": 0},
                ],
            },
            {
                "name": "one of three",
                "provider": "good",
                "prompt": "long",
                "vars": {"q": "Sunday"},
                "threshold": 1 / 3,
                "assert": ["icontains: toko", "icontains: monday", "icontains: tuesday"],
            },
        ],
    )
    info, one = (await Runner(cfg).run()).results
    assert info.passed and info.checks[1]["passed"] is False
    assert one.score == 0.3333 and one.passed  # compared before rounding; 0.3333 < 1/3 used to fail it


class Slow(Provider):
    """Records how many requests are in flight at once."""

    def __init__(self, id, config, delay=0.05, reply="ok"):
        super().__init__(id, config)
        self.delay, self.reply, self.active, self.peak, self.calls = delay, reply, 0, 0, 0

    async def complete(self, messages):
        self.calls += 1
        self.active += 1
        self.peak = max(self.peak, self.active)
        await asyncio.sleep(self.delay)
        self.active -= 1
        return Completion(self.reply, self.delay * 1000)


def fake_providers(monkeypatch, made):
    def make(cfg, transport=None, base_dir=None):
        p = made[cfg["id"]]
        p.config = cfg
        return p

    monkeypatch.setattr("rb_verdict.runner.make_provider", make)


async def test_concurrency_limits_per_provider_without_holding_up_others(monkeypatch):
    slow, fast = Slow("slow", {}, delay=0.1), Slow("fast", {}, delay=0.001)
    fake_providers(monkeypatch, {"slow": slow, "fast": fast})
    cfg = parse(
        {
            "providers": [{"id": "slow", "type": "echo", "concurrency": 1}, {"id": "fast", "type": "echo"}],
            "concurrency": 3,
            "tests": [{"name": f"t{i}", "vars": {"prompt": str(i)}} for i in range(6)],
        },
        Path("verdict.yaml"),
    )
    order = []
    await Runner(cfg, on_result=lambda r: order.append(r.provider)).run()
    assert slow.peak == 1 and fast.peak <= 3
    # with the old order of semaphores, queued slow cases held the run's slots and fast ones waited
    assert order[:6].count("fast") == 6


async def test_a_judge_that_is_also_under_test_does_not_deadlock():
    cfg = parse(
        {
            "providers": [{"id": "bot", "type": "echo", "concurrency": 1, "reply": '{"pass": true, "score": 1}'}],
            "defaults": {"judge": "bot"},
            "tests": [{"name": f"t{i}", "vars": {"prompt": "x"}, "assert": [{"judge": "is JSON"}]} for i in range(3)],
        },
        Path("verdict.yaml"),
    )
    run = await asyncio.wait_for(Runner(cfg).run(), 5)
    assert run.ok


async def test_judge_answers_are_cached_and_identical_requests_shared(tmp_path, fake_openai):
    def reply(body):
        text = body["messages"][-1]["content"]
        return '{"pass": true, "score": 0.9, "reason": "good"}' if "<rubric>" in text else "Open at 9"

    fake_openai.reply = reply
    cfg = parse(
        {
            "providers": [{"id": "api", "type": "openai", "model": "m", "base_url": fake_openai.base_url}],
            "defaults": {"judge": "api"},
            "tests": [
                {"name": "a", "vars": {"prompt": "When?"}, "assert": [{"judge": "gives a time"}]},
                {"name": "b", "vars": {"prompt": "When?"}, "assert": [{"judge": "gives a time"}]},
            ],
        },
        tmp_path / "verdict.yaml",
    )
    with Cache(tmp_path / "c.db") as cache:
        first = await Runner(cfg, cache=cache).run()
        assert first.ok and [r.score for r in first.results] == [0.9, 0.9]
        assert len(fake_openai.requests) == 2  # one answer and one grading, each shared by both tests
        judged = fake_openai.requests[1]["messages"][0]["content"]
        assert "When?" in judged and "Open at 9" in judged
        second = await Runner(cfg, cache=cache).run()
    assert second.ok and len(fake_openai.requests) == 2


async def test_command_answers_are_not_cached_unless_asked(tmp_path):
    counter = tmp_path / "calls"
    agent = tmp_path / "agent.py"
    agent.write_text(
        f"p = {str(counter)!r}\nimport os\nn = int(open(p).read()) + 1 if os.path.exists(p) else 1\n"
        "open(p, 'w').write(str(n))\nprint('answer', n)\n"
    )
    raw = {
        "providers": [{"id": "agent", "type": "command", "command": [sys.executable, str(agent)]}],
        "tests": [{"name": "a", "vars": {"prompt": "x"}}],
    }
    with Cache(tmp_path / "c.db") as cache:
        for _ in range(2):
            await Runner(parse(raw, tmp_path / "verdict.yaml"), cache=cache).run()
        assert counter.read_text() == "2"  # the agent's code may have changed: ask it again
        raw["providers"][0]["cache"] = True
        outputs = [
            (await Runner(parse(raw, tmp_path / "verdict.yaml"), cache=cache).run()).results[0] for _ in range(2)
        ]
    assert counter.read_text() == "3" and outputs[1].cached and outputs[1].output == "answer 3"


async def test_one_broken_case_does_not_stop_the_run():
    cfg = parse(
        {
            "providers": [
                {"id": "bad", "type": "echo", "reply": "{{ nope }}"},  # raises TemplateError, not ProviderError
                {"id": "good", "type": "echo"},
            ],
            "tests": [{"name": "a", "vars": {"prompt": "hi"}, "assert": ["contains: hi"]}],
        },
        Path("verdict.yaml"),
    )
    bad, good = (await Runner(cfg).run()).results
    assert bad.error and "TemplateError" in bad.error and good.passed


async def test_only_the_providers_in_use_are_set_up(monkeypatch):
    monkeypatch.delenv("UNSET_FOR_TEST", raising=False)
    cfg = parse(
        {
            "providers": [
                {"id": "remote", "type": "openai", "model": "${UNSET_FOR_TEST}"},
                {"id": "local", "type": "echo"},
            ],
            "tests": [{"name": "a", "vars": {"prompt": "x"}}],
        },
        Path("verdict.yaml"),
    )
    run = await Runner(cfg, only_providers=["local"]).run()
    assert run.ok and [r.provider for r in run.results] == ["local"]


async def test_python_checks_see_only_the_test_vars(tmp_path):
    (tmp_path / "c.py").write_text("def keys(answer, vars):\n    return sorted(vars) == ['q'], repr(sorted(vars))\n")
    cfg = parse(
        {
            "providers": ["echo"],
            "tests": [{"name": "a", "vars": {"q": "x"}, "prompts": None, "assert": ["python: c.py:keys"]}],
            "prompts": ["{{ q }}"],
        },
        tmp_path / "verdict.yaml",
    )
    (result,) = (await Runner(cfg).run()).results
    assert result.passed, result.checks


async def test_assertions_can_use_the_output_and_typed_vars():
    cfg = parse(
        {
            "providers": [{"id": "bot", "type": "echo", "reply": '{"qty": 2}'}],
            "tests": [
                {
                    "name": "a",
                    "vars": {"prompt": "x", "qty": 2},
                    "assert": [{"json-path": {"path": "qty", "equals": "{{ qty }}"}}, "contains: {{ output }}"],
                }
            ],
        },
        Path("verdict.yaml"),
    )
    (result,) = (await Runner(cfg).run()).results
    assert result.passed, result.checks


def test_results_from_a_newer_version_still_load():
    data = {"results": [{"test": "a", "prompt": "p", "provider": "x", "vars": {}, "passed": True, "new_field": 1}]}
    assert RunResult.from_dict(data).results[0].passed
    with pytest.raises(ValueError):
        RunResult.from_dict({"results": "nope"})


def test_name_and_prompt_filters():
    runner = Runner(config(), name_filter=["HOURS", "only"], only_prompts=["short"])
    assert {(t.name, p.id) for t, p, _ in runner.plan()} == {("hours", "short"), ("only good", "short")}


def test_judge_only_providers_are_left_out_of_the_matrix():
    cfg = parse(
        {
            "providers": [{"id": "bot", "type": "echo"}, {"id": "grader", "type": "echo", "judge_only": True}],
            "tests": [
                {"name": "a", "vars": {"prompt": "x"}},
                {"name": "b", "provider": "grader", "vars": {"prompt": "x"}},
            ],
        },
        Path("verdict.yaml"),
    )
    assert [(t.name, p["id"]) for t, _, p in Runner(cfg).plan()] == [("a", "bot"), ("b", "grader")]


async def test_the_support_bot_example_runs_against_its_stand_in_server(monkeypatch):
    import importlib.util
    import threading
    from http.server import ThreadingHTTPServer

    from rb_verdict.config import load

    folder = Path(__file__).parent.parent / "examples" / "support-bot"
    spec = importlib.util.spec_from_file_location("support_bot_fake_server", folder / "fake_server.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    server = ThreadingHTTPServer(("127.0.0.1", 0), module.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("OPENAI_BASE_URL", f"http://127.0.0.1:{server.server_address[1]}/v1")
    try:
        run = await Runner(load(folder / "verdict.yaml")).run()
    finally:
        server.shutdown()
        server.server_close()
    failed = sorted((r.test, r.provider) for r in run.results if not r.passed)
    assert failed == [("refund for an opened bag", "mini"), ("roast day", "mini")]
    assert not any(r.error for r in run.results)
    refund = next(r for r in run.results if r.test == "refund for an opened bag" and r.provider == "mini")
    assert [c["type"] for c in refund.checks if not c["passed"]] == ["icontains-any", "judge"]


async def test_assertion_problems_mark_the_case_as_an_error(monkeypatch):
    from rb_verdict import assertions

    def boom(spec, text, ctx):
        raise RuntimeError("boom")

    monkeypatch.setitem(assertions.CHECKS, "ends-with", boom)
    cfg = parse(
        {
            "providers": [
                {"id": "bot", "type": "echo"},
                # nothing listens on port 9, and no retries: the judge fails fast
                {"id": "gone", "type": "openai", "model": "m", "base_url": "http://127.0.0.1:9", "retries": 0},
            ],
            "tests": [
                {"name": "missing var", "vars": {"prompt": "hi"}, "assert": [{"contains": "{{ nope }}"}]},
                {
                    "name": "judge down",
                    "vars": {"prompt": "hi"},
                    "assert": [{"type": "judge", "value": "ok", "provider": "gone"}],
                },
                {"name": "crash", "vars": {"prompt": "hi"}, "assert": [{"ends-with": "hi"}]},
            ],
        },
        Path("verdict.yaml"),
    )
    results = {r.test: r for r in (await Runner(cfg, only_providers=["bot"]).run()).results}
    assert results["missing var"].error.startswith("assertion contains:")
    assert results["judge down"].error.startswith("judge: gone:")
    assert results["crash"].error == "assertion ends-with: RuntimeError: boom"
    assert not any(r.passed for r in results.values())


async def test_a_failed_cache_write_does_not_leave_identical_requests_waiting(monkeypatch):
    class BrokenCache(Cache):
        def put(self, key, completion):
            raise OSError("disk full")

    slow = Slow("bot", {}, delay=0.05)
    fake_providers(monkeypatch, {"bot": slow})
    cfg = parse(
        {
            "providers": [{"id": "bot", "type": "echo"}],
            "tests": [{"name": f"t{i}", "vars": {"prompt": "same"}} for i in range(3)],
        },
        Path("verdict.yaml"),
    )
    with BrokenCache(":memory:") as cache:
        run = await asyncio.wait_for(Runner(cfg, cache=cache).run(), 5)
    assert slow.calls == 1
    assert [r.error for r in run.results] == ["bot: OSError: disk full"] * 3
