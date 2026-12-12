import json
from pathlib import Path

import httpx

from uji.cache import Cache
from uji.config import parse
from uji.runner import Runner, RunResult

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
    return parse({**CONFIG, **changes}, Path("uji.yaml"))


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
        tmp_path / "uji.yaml",
    )
    cache = Cache(tmp_path / ".uji" / "cache.db")
    first = await Runner(cfg, cache=cache, transport=httpx.MockTransport(handler)).run()
    second = await Runner(cfg, cache=cache, transport=httpx.MockTransport(handler)).run()
    assert len(calls) == 1
    assert first.results[0].passed and not first.results[0].cached
    assert second.results[0].cached and second.results[0].output == "Toko opens at 9"
    assert cache.clear() == 1


async def test_results_round_trip():
    run = await Runner(config()).run()
    again = RunResult.from_dict(json.loads(json.dumps(run.as_dict())))
    assert again.summary == run.summary
    assert [r.key for r in again.results] == [r.key for r in run.results]


async def test_the_order_agent_example_passes():
    from uji.config import load

    run = await Runner(load(Path(__file__).parent.parent / "examples" / "order-agent" / "uji.yaml")).run()
    assert run.ok, [(r.test, r.error, r.checks) for r in run.results if not r.passed]
    assert run.summary["total"] == 6
