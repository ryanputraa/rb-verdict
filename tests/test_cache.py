import pytest

from rb_verdict.cache import Cache
from rb_verdict.providers import Completion, Message, make_provider

MESSAGES = [Message("system", "Be brief."), Message("user", "Halo")]


def key(provider=None, messages=MESSAGES, **settings):
    p = make_provider(provider or {"id": "p", "type": "openai", "model": "m", "temperature": 0, **settings})
    return Cache.key({"id": p.id, **p.fingerprint}, messages)


@pytest.mark.parametrize(
    "change",
    [
        {"model": "other"},
        {"temperature": 0.7},
        {"max_tokens": 50},
        {"seed": 1},
        {"base_url": "http://localhost:11434/v1"},
        {"extra_body": {"keep_alive": "5m"}},
        {"response_format": {"type": "json_object"}},
        {"headers": {"X-Route": "eu"}},
    ],
)
def test_key_changes_with_anything_that_changes_the_answer(change):
    assert key(**change) != key()


def test_key_changes_with_the_messages():
    assert key(messages=[Message("system", "Be kind."), MESSAGES[1]]) != key()
    assert key(messages=[MESSAGES[1]]) != key()
    assert key(messages=[Message("user", "Be brief.\n\nHalo")]) != key(
        messages=[Message("system", "Be brief."), Message("user", "Halo")]
    )


def test_key_ignores_secrets_and_settings_that_dont_change_answers(monkeypatch):
    base = key()
    monkeypatch.setenv("OPENAI_API_KEY", "sk-one")
    assert key() == base
    monkeypatch.setenv("OPENAI_API_KEY", "sk-two")
    assert key() == base
    assert key(timeout=5, retries=0, concurrency=1, api_key_env="OTHER_KEY") == base
    assert key(headers={"Authorization": "Bearer sk-x"}) == key(headers={"Authorization": "Bearer sk-y"})


def test_round_trip(tmp_path):
    with Cache(tmp_path / "nested" / "cache.db") as cache:
        k = key()
        assert cache.get(k) is None
        cache.put(k, Completion("Halo juga", 120.5, 7, 3))
        hit = cache.get(k)
        assert hit is not None and hit.cached
        assert (hit.text, hit.latency_ms, hit.tokens_in, hit.tokens_out) == ("Halo juga", 120.5, 7, 3)
        assert cache.clear() == 1


def test_odd_values_in_settings_still_make_a_key():
    import datetime

    assert key(extra_body={"when": datetime.date(2026, 1, 1)})
