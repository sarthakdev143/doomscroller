"""AI capacity: a call walks a chain of models when one is at its rate limit, waits out a per-minute limit on the same
model, remembers which models are spent until their retry-after (across processes through a file), and raises AIBusy
when every model is spent, so a caller can tell "could not answer now" from "judged and found nothing".

Everything runs on a fake transport: no request leaves the machine, and no real key is used."""
from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone

import pytest

from app import balance
from app.clipper import ai, metering, moments
from app.clipper.media import MediaInfo
from app.clipper.moments import Moment
from app.config import settings

GROQ = "https://api.groq.com/openai/v1"
INFO = MediaInfo(duration=600.0, width=1280, height=720, fps=30.0, has_audio=True)


class _Response:
    def __init__(self, status, body, headers=None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}
        self.text = json.dumps(body) if not isinstance(body, str) else body

    def json(self):
        if isinstance(self._body, str):
            raise ValueError("not json")
        return self._body


def _ok(model, content='{"ok": 1}'):
    return _Response(200, {"model": model, "usage": {"prompt_tokens": 9, "completion_tokens": 3},
                           "choices": [{"message": {"content": content}, "finish_reason": "stop"}]})


def _limited(model, per="tokens per day (TPD)", wait="9m38.4s", header=None):
    message = (f"Rate limit reached for model `{model}` in organization `org_x` service tier `on_demand` on {per}: "
               f"Limit 200000, Used 196490, Requested 4849. Please try again in {wait}. Need more tokens?")
    return _Response(429, {"error": {"message": message, "type": "tokens", "code": "rate_limit_exceeded"}},
                     {"retry-after": header} if header else {})


@pytest.fixture
def groq(monkeypatch):
    """The SaaS's Groq setup: one key, gpt-oss-120b for text, qwen for pictures, no chain configured."""
    for name, value in {"clip_ai_backend": "api", "clip_ai_api_provider": "openai_compatible",
                        "clip_ai_api_base_url": GROQ, "clip_ai_api_key": "gsk_test_only",
                        "clip_ai_api_model": "openai/gpt-oss-120b", "clip_ai_api_vision_model": "qwen/qwen3.8-27b",
                        "clip_ai_api_effort": "low", "clip_ai_api_vision_effort": "none",
                        "clip_ai_api_max_tokens": 2048, "clip_ai_api_models": "", "clip_ai_api_vision_models": ""}.items():
        monkeypatch.setattr(settings, name, value)
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)  # with it, the runners' OpenCode CLI is extra capacity
    monkeypatch.setattr(ai, "opencode_path", lambda: pytest.fail("the api backend never runs a CLI"))
    monkeypatch.setattr(ai, "claude_path", lambda: pytest.fail("the api backend never runs a CLI"))
    for name in ("_low_effort_models", "_reasoning_off_models", "_reasoning_required"):
        monkeypatch.setattr(ai, name, set())
    monkeypatch.setattr(ai, "_reply_caps", {})
    monkeypatch.setattr(ai, "_image_caps", {})
    sleeps: list[float] = []
    monkeypatch.setattr(ai.time, "sleep", sleeps.append)
    return sleeps


def _transport(monkeypatch, replies):
    """`replies(model, body, headers, url)` -> _Response; every request is recorded as (model, url)."""
    sent: list[tuple[str, str]] = []

    def post(url, json=None, headers=None, timeout=None):
        sent.append((json["model"], url))
        return replies(json["model"], json, headers, url)

    monkeypatch.setattr(ai.httpx, "post", post)
    return sent


def test_groq_routes_default_to_its_current_models_after_the_configured_one(groq):
    # No free-provider key set: Groq's own free models only.
    assert [r.model for r in ai._routes(False)] == ["openai/gpt-oss-120b", "openai/gpt-oss-20b"]
    assert [r.model for r in ai._routes(True)] == ["qwen/qwen3.8-27b"]
    assert [r.small for r in ai._routes(False)] == [False, True]
    # The configured model keeps the operator's effort; the others start at their own default.
    assert [(r.effort, r.effort_chosen) for r in ai._routes(False)] == [("low", True), ("", False)]
    assert ai._routes(True)[0].effort == "none"
    assert "gsk_test_only" not in repr(ai._routes(False))  # a route never prints its key


def test_a_single_model_on_another_provider_keeps_its_old_shape(groq, monkeypatch):
    monkeypatch.setattr(settings, "clip_ai_api_base_url", "https://generativelanguage.googleapis.com/v1beta/openai")
    monkeypatch.setattr(settings, "clip_ai_api_model", "gemini-2.5-flash")
    monkeypatch.setattr(settings, "clip_ai_api_vision_model", "")
    assert [r.model for r in ai._routes(False)] == ["gemini-2.5-flash"] and ai._routes(True) == []
    assert ai.available() and not ai.can_see()


def test_a_daily_limit_moves_the_call_to_the_next_model_and_is_remembered(groq, monkeypatch):
    sent = _transport(monkeypatch, lambda model, *_: _limited(model, header="578") if model == "openai/gpt-oss-120b"
                      else _ok(model))
    with metering.metered() as meter:
        assert ai.ask_json("Pick. JSON only.") == {"ok": 1}
        assert [m for m, _ in sent] == ["openai/gpt-oss-120b", "openai/gpt-oss-20b"]
        assert groq == []  # a daily limit is never waited out on the same model
        sent.clear()
        assert ai.ask_json("Pick again.") == {"ok": 1}
        assert [m for m, _ in sent] == ["openai/gpt-oss-20b"]  # the spent model is skipped, not asked again
    llm = meter.summary()["llm"]
    assert llm["openai_compatible:openai/gpt-oss-120b"] == {"rate_limited": 1.0}  # refused, not a failed call
    assert llm["openai_compatible:openai/gpt-oss-20b"]["calls"] == 2.0
    assert llm["openai_compatible:openai/gpt-oss-20b"].get("failed", 0) == 0


def test_a_per_minute_limit_waits_and_retries_the_same_model(groq, monkeypatch):
    replies = iter([_limited("openai/gpt-oss-120b", per="tokens per minute (TPM)", wait="7.5s"),
                    _ok("openai/gpt-oss-120b")])
    sent = _transport(monkeypatch, lambda *_: next(replies))
    assert ai.ask("x") == '{"ok": 1}'
    assert [m for m, _ in sent] == ["openai/gpt-oss-120b"] * 2 and groq == [7.5]
    assert ai.busy_for() == 0.0  # nothing was marked spent


def test_a_per_minute_limit_that_outlasts_its_retries_moves_on(groq, monkeypatch):
    sent = _transport(monkeypatch, lambda model, *_: (
        _limited(model, per="requests per minute (RPM)", wait="20s") if model == "openai/gpt-oss-120b"
        else _ok(model)))
    assert ai.ask("x") == '{"ok": 1}'
    assert [m for m, _ in sent] == ["openai/gpt-oss-120b"] * 3 + ["openai/gpt-oss-20b"] and groq == [20.0, 20.0]


def test_the_wait_is_read_from_groq_and_gemini_messages():
    assert ai._limit_wait(_Response(429, "Please try again in 9m38.4s.")) == pytest.approx(578.4)
    assert ai._limit_wait(_Response(429, "Quota exceeded. Please retry in 41.3s.")) == pytest.approx(41.3)
    assert ai._limit_wait(_Response(429, '{"details": [{"retryDelay": "41s"}]}')) == 41.0
    assert ai._limit_wait(_Response(429, "Slow down.")) == 0.0


def test_every_model_spent_raises_ai_busy_with_the_shortest_wait(groq, monkeypatch):
    waits = {"openai/gpt-oss-120b": "1h2m3s", "openai/gpt-oss-20b": "9m38.4s"}
    sent = _transport(monkeypatch, lambda model, *_: _limited(model, wait=waits[model]))
    with pytest.raises(ai.AIBusy) as busy:
        ai.ask_json("Pick.")
    assert math.isclose(busy.value.retry_after_s, 578.4, abs_tol=2.0)
    assert len(sent) == 2 and groq == []
    # Known now: the next call raises without a request, and a job can check before it spends anything.
    sent.clear()
    with pytest.raises(ai.AIBusy):
        ai.ask("again")
    assert sent == [] and 570 < ai.busy_for() <= 579 and ai.capacity_wait() > 570
    with pytest.raises(ai.AIBusy):
        ai.require_capacity()


def test_a_limit_without_a_wait_or_an_outage_still_counts_as_busy(groq, monkeypatch):
    import httpx

    def down(*a, **k):
        raise httpx.ConnectError("no route")

    monkeypatch.setattr(ai.httpx, "post", down)
    with pytest.raises(ai.AIBusy) as busy:
        ai.ask("x")
    assert busy.value.retry_after_s == ai._OUTAGE_SEC


def test_another_provider_uses_its_own_key_and_is_skipped_without_one(groq, monkeypatch):
    chain = ["openai/gpt-oss-120b", {"model": "gemini-2.5-flash", "key_env": "GEMINI_API_KEY",
                                     "base_url": "https://generativelanguage.googleapis.com/v1beta/openai"},
             {"model": "x", "base_url": "https://evil.example/v1", "key_env": "SAAS_SECRET_KEY"},
             {"model": "y", "base_url": "http://plain.example/v1", "key_env": "Y_API_KEY"}]
    monkeypatch.setattr(settings, "clip_ai_api_models", json.dumps(chain))
    monkeypatch.setenv("SAAS_SECRET_KEY", "never-sent")
    monkeypatch.setenv("Y_API_KEY", "never-sent-either")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    # No Gemini key: that entry is skipped, and a SAAS_* or plain-http entry is never a route.
    assert [r.model for r in ai._routes(False)] == ["openai/gpt-oss-120b"]
    monkeypatch.setenv("GEMINI_API_KEY", "gm_test_only")
    seen = []

    def replies(model, body, headers, url):
        seen.append((model, url, headers["authorization"]))
        return _limited(model) if model == "openai/gpt-oss-120b" else _ok(model)

    _transport(monkeypatch, replies)
    assert ai.ask("x") == '{"ok": 1}'
    assert seen[1] == ("gemini-2.5-flash", "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
                       "Bearer gm_test_only")
    assert "never-sent" not in json.dumps(seen)


def test_a_refused_key_skips_the_other_models_behind_it_but_not_another_provider(groq, monkeypatch):
    chain = ["openai/gpt-oss-120b", "openai/gpt-oss-20b", {"model": "gemini-2.5-flash", "key_env": "GEMINI_API_KEY",
             "base_url": "https://generativelanguage.googleapis.com/v1beta/openai"}]
    monkeypatch.setattr(settings, "clip_ai_api_models", json.dumps(chain))
    monkeypatch.setenv("GEMINI_API_KEY", "gm_test_only")
    sent = _transport(monkeypatch, lambda model, *_: _ok(model) if model.startswith("gemini")
                      else _Response(401, {"error": {"message": "Invalid API Key"}}))
    assert ai.ask("x") == '{"ok": 1}'
    assert [m for m, _ in sent] == ["openai/gpt-oss-120b", "gemini-2.5-flash"]


def test_comma_separated_models_are_a_chain_on_the_configured_endpoint(groq, monkeypatch):
    monkeypatch.setattr(settings, "clip_ai_api_models", "openai/gpt-oss-20b, openai/gpt-oss-120b")
    routes = ai._routes(False)
    assert [r.model for r in routes] == ["openai/gpt-oss-20b", "openai/gpt-oss-120b"]
    assert routes[1].effort == "low" and routes[0].effort_chosen is False  # the configured model keeps its effort


ACCOUNT = "0123456789abcdef0123456789abcdef"
CLOUDFLARE = f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT}/ai/v1"


@pytest.fixture
def free(groq, monkeypatch):
    """Every free provider's key set, as the owner pastes them into .env.saas."""
    for name in ("GEMINI_API_KEY", "CLOUDFLARE_AI_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.setenv(name, f"{name.lower()}_test_only")
    monkeypatch.setattr(settings, "clip_ai_cloudflare_account_id", ACCOUNT)
    return groq


def test_free_providers_follow_groq_each_once_its_key_is_set(free, monkeypatch):
    assert [r.model for r in ai._routes(False)] == [
        "openai/gpt-oss-120b", "openai/gpt-oss-20b", "gemini-3.6-flash", "gemini-3.5-flash-lite",
        "@cf/openai/gpt-oss-120b", "@cf/google/gemma-4-26b-a4b-it", "nvidia/nemotron-3-ultra-550b-a55b:free"]
    assert [r.model for r in ai._routes(True)] == [
        "qwen/qwen3.8-27b", "gemini-3.6-flash", "gemini-3.5-flash-lite", "@cf/google/gemma-4-26b-a4b-it",
        "google/gemma-4-31b-it:free"]
    cloudflare = [r for r in ai._routes(False) if r.model.startswith("@cf/")]
    assert {r.base for r in cloudflare} == {CLOUDFLARE} and {r.key_env for r in cloudflare} == {"CLOUDFLARE_AI_API_KEY"}
    # No key, or Cloudflare without its account ID (or with one that is not one): that provider is simply left out.
    monkeypatch.delenv("OPENROUTER_API_KEY")
    monkeypatch.setattr(settings, "clip_ai_cloudflare_account_id", "https://evil.example/")
    assert not [r for r in ai._routes(False) if r.model.startswith("@cf/") or r.model.endswith(":free")]
    monkeypatch.setattr(settings, "clip_ai_cloudflare_account_id", "")
    assert [r.model for r in ai._routes(True)] == ["qwen/qwen3.8-27b", "gemini-3.6-flash", "gemini-3.5-flash-lite"]


def test_a_configured_chain_replaces_the_defaults_and_may_use_the_cloudflare_account(free, monkeypatch):
    chain = ["openai/gpt-oss-120b", {"model": "@cf/openai/gpt-oss-20b", "base_url": ai.CLOUDFLARE_BASE,
                                     "key_env": "CLOUDFLARE_AI_API_KEY", "size": "small"}]
    monkeypatch.setattr(settings, "clip_ai_api_models", json.dumps(chain))
    routes = ai._routes(False)
    assert [(r.model, r.base, r.small) for r in routes] == [("openai/gpt-oss-120b", GROQ, False),
                                                           ("@cf/openai/gpt-oss-20b", CLOUDFLARE, True)]


def test_a_small_task_takes_each_providers_small_model_first_and_never_leaves_groq_sooner(free, monkeypatch):
    sent = _transport(monkeypatch, lambda model, *_: _ok(model))
    assert ai.ask_json("Rewrite these hooks.", size=ai.SMALL) == {"ok": 1}
    assert ai.ask_json("Pick the moments.") == {"ok": 1}
    assert [m for m, _ in sent] == ["openai/gpt-oss-20b", "openai/gpt-oss-120b"]
    assert [r.model for r in ai._sized(ai._routes(False), ai.SMALL)] == [
        "openai/gpt-oss-20b", "openai/gpt-oss-120b", "gemini-3.5-flash-lite", "gemini-3.6-flash",
        "@cf/google/gemma-4-26b-a4b-it", "@cf/openai/gpt-oss-120b", "nvidia/nemotron-3-ultra-550b-a55b:free"]


def test_a_call_rotates_across_providers_each_on_its_own_endpoint_and_key(free, monkeypatch):
    import time

    reset_ms = str(int((time.time() + 5 * 3600) * 1000))

    def replies(model, body, headers, url):
        if model.startswith("openai/") or model.startswith("gemini-"):
            return _limited(model)  # Groq and Gemini spent for the day
        if model.startswith("@cf/"):
            return _Response(402, {"errors": [{"message": "This model requires a paid plan."}]})
        return _ok(model)

    seen: list[tuple[str, str, str]] = []
    _transport(monkeypatch, lambda model, body, headers, url: seen.append((model, url, headers["authorization"]))
               or replies(model, body, headers, url))
    assert ai.ask_json("Pick.") == {"ok": 1}
    # A full-size call walks the large models of every provider; the small ones are not needed while one answers.
    assert [m for m, _, _ in seen] == [
        "openai/gpt-oss-120b", "gemini-3.6-flash", "@cf/openai/gpt-oss-120b", "nvidia/nemotron-3-ultra-550b-a55b:free"]
    assert seen[1][1:] == (f"{ai.GEMINI_BASE}/chat/completions", "Bearer gemini_api_key_test_only")
    assert seen[2][1:] == (f"{CLOUDFLARE}/chat/completions", "Bearer cloudflare_ai_api_key_test_only")
    assert seen[-1][1:] == (f"{ai.OPENROUTER_BASE}/chat/completions", "Bearer openrouter_api_key_test_only")
    # OpenRouter's free daily cap names no wait in its words, only in X-RateLimit-Reset: the route rests until then.
    _transport(monkeypatch, lambda model, *_: _Response(
        429, {"error": {"message": "Rate limit exceeded: free-models-per-day", "code": 429}},
        {"x-ratelimit-reset": reset_ms}))
    with pytest.raises(ai.AIBusy) as busy:
        ai.ask_json("Pick again.")
    assert math.isclose(busy.value.retry_after_s, 578.4, abs_tol=2.0)  # the first to free is Groq's
    openrouter = next(r for r in ai._routes(False) if r.model.endswith(":free"))
    assert 5 * 3600 - 60 < balance.wait(ai._key_pool(openrouter), [openrouter.keys]) <= 5 * 3600


def test_full_size_calls_spread_over_the_large_models_only_with_the_chain_order_as_the_weight(free, monkeypatch):
    sent = _transport(monkeypatch, lambda model, *_: _ok(model))
    for _ in range(100):
        assert ai.ask("x") == '{"ok": 1}'
    counts = {model: [m for m, _ in sent].count(model) for model in dict.fromkeys(m for m, _ in sent)}
    small = {r.model for r in ai._routes(False) if r.small}
    large = [r.model for r in ai._routes(False) if not r.small]
    assert small == {"openai/gpt-oss-20b", "gemini-3.5-flash-lite", "@cf/google/gemma-4-26b-a4b-it"}
    assert not set(counts) & small  # balancing never lowers quality
    assert set(counts) == set(large)  # every large route carries some, none drains first
    assert [counts[m] for m in large] == sorted(counts.values(), reverse=True)  # better routes carry more


def test_a_full_call_falls_back_to_a_small_model_only_when_every_large_one_rests(free, monkeypatch):
    large = {r.model for r in ai._routes(False) if not r.small}
    sent = _transport(monkeypatch, lambda model, *_: _limited(model) if model in large else _ok(model))
    assert ai.ask("x") == '{"ok": 1}'
    assert [m for m, _ in sent][:4] == ["openai/gpt-oss-120b", "gemini-3.6-flash", "@cf/openai/gpt-oss-120b",
                                        "nvidia/nemotron-3-ultra-550b-a55b:free"]  # every large route first
    assert sent[-1][0] in {r.model for r in ai._routes(False) if r.small} and len(sent) == 5
    # A SMALL task keeps balancing over the small models.
    sent.clear()
    for _ in range(6):
        ai.ask("x", size=ai.SMALL)
    assert sorted({m for m, _ in sent}) == ["@cf/google/gemma-4-26b-a4b-it", "gemini-3.5-flash-lite",
                                            "openai/gpt-oss-20b"]


def test_a_models_keys_share_its_calls_and_a_limit_rests_only_that_key(groq, monkeypatch):
    monkeypatch.setattr(settings, "clip_ai_api_key", "gsk_a,gsk_b")
    monkeypatch.setattr(settings, "clip_ai_api_models", "openai/gpt-oss-120b")
    keys: list[str] = []
    limited = {"gsk_a": False}

    def replies(model, body, headers, url):
        key = headers["authorization"].split()[-1]
        keys.append(key)
        return _limited(model, wait="10m") if limited.get(key) else _ok(model)

    _transport(monkeypatch, replies)
    for _ in range(4):
        ai.ask("x")
    assert sorted(keys) == ["gsk_a", "gsk_a", "gsk_b", "gsk_b"]
    keys.clear()
    limited["gsk_a"] = True
    for _ in range(3):
        assert ai.ask("x") == '{"ok": 1}'  # the other key answers: the model is not busy
    assert keys.count("gsk_a") == 1 and keys.count("gsk_b") == 3 and ai.busy_for() == 0.0
    limited["gsk_b"] = True
    with pytest.raises(ai.AIBusy) as busy:
        ai.ask("x")
    assert 590 < busy.value.retry_after_s <= 600 and 590 < ai.busy_for() <= 600


def test_a_refused_key_goes_last_but_never_makes_the_ai_busy(groq, monkeypatch):
    monkeypatch.setattr(settings, "clip_ai_api_models", "openai/gpt-oss-120b")
    _transport(monkeypatch, lambda *_: _Response(401, {"error": {"message": "Invalid API Key"}}))
    assert ai.ask("x") is None and ai.busy_for() == 0.0
    sent = _transport(monkeypatch, lambda model, *_: _ok(model))
    assert ai.ask("x") == '{"ok": 1}' and len(sent) == 1  # a fixed lone key works on the next call


def test_a_named_daily_limit_without_a_wait_rests_the_route_an_hour(groq, monkeypatch):
    _transport(monkeypatch, lambda model, *_: _Response(
        429, {"errors": [{"message": "You have used up your daily free allocation of 10,000 neurons."}]}))
    with pytest.raises(ai.AIBusy) as busy:
        ai.ask("x")
    assert busy.value.retry_after_s == ai._DAILY_DEFAULT_SEC


def test_a_model_the_account_cannot_use_is_skipped_without_refusing_the_key(groq, monkeypatch, tmp_path):
    from PIL import Image

    monkeypatch.setattr(settings, "clip_ai_api_vision_models", "qwen/qwen3.8-27b, meta-models/muse-spark-open")

    def replies(model, *_):
        if model == "qwen/qwen3.8-27b":
            return _limited(model, wait="3m")
        return _Response(404, {"error": {"message": "The model `meta-models/muse-spark-open` does not exist or you do "
                                                    "not have access to it.", "code": "model_not_found"}})

    sent = _transport(monkeypatch, replies)
    frame = tmp_path / "f.jpg"
    Image.new("RGB", (8, 8)).save(frame)
    with pytest.raises(ai.AIBusy) as busy:
        ai.ask_json("Judge.", files=[str(frame)])
    assert math.isclose(busy.value.retry_after_s, 180.0, abs_tol=2.0)  # the dead model is not "busy"
    assert balance.wait("ai-refused:CLIP_AI_API_KEY", ["gsk_test_only"]) == 0  # the key was never refused
    sent.clear()
    with pytest.raises(ai.AIBusy):
        ai.ask_json("Judge again.", files=[str(frame)])
    assert sent == []  # neither is asked again: one is spent, the other unavailable to this account


def test_capacity_is_shared_with_other_processes_through_the_file(groq, monkeypatch, tmp_path):
    shared = tmp_path / "shared" / "balance.json"
    monkeypatch.setattr(settings, "balance_state_file", str(shared))
    _transport(monkeypatch, lambda model, *_: _limited(model, wait="10m"))
    with pytest.raises(ai.AIBusy):
        ai.ask("x")
    assert "gsk_test_only" not in shared.read_text(encoding="utf-8")
    # Another worker process: nothing in memory, so it learns from the file, before spending a request.
    balance.reset()
    monkeypatch.setattr(ai.httpx, "post", lambda *a, **k: pytest.fail("the file already says every model is spent"))
    assert 590 < ai.busy_for() <= 600
    with pytest.raises(ai.AIBusy):
        ai.ask("x")


def test_only_the_wait_for_the_kind_of_call_matters(groq, monkeypatch, tmp_path):
    # Every text model spent; a job still cannot start (it needs text), and capacity_wait says how long.
    _transport(monkeypatch, lambda model, *_: _limited(model, wait="5m"))
    with pytest.raises(ai.AIBusy):
        ai.ask("x")
    # (t + 300) - t can come back a hair over 300 in floats on a coarse Windows clock.
    assert ai.busy_for(vision=True) == 0.0 and 290 < ai.capacity_wait() <= 300 + 1e-6


def test_callers_with_no_queue_get_no_answer_as_before(groq, monkeypatch):
    _transport(monkeypatch, lambda model, *_: _limited(model))
    assert ai.ask_json_or_none("Plan a compilation.") is None


def test_the_cli_backend_is_busy_only_when_every_installed_cli_is_resting(monkeypatch):
    monkeypatch.setattr(settings, "clip_ai_backend", "cli")
    monkeypatch.setattr(settings, "opencode_model", "opencode-go/a,opencode-go/b")
    monkeypatch.setattr(ai, "opencode_path", lambda: "opencode")
    monkeypatch.setattr(ai, "claude_path", lambda: None)
    monkeypatch.setattr(ai, "_ask_cli", lambda *a, **k: None)
    now = ai.time.monotonic()
    monkeypatch.setitem(ai._model_down_until, "opencode-go/a", now + 600)
    assert ai.ask("x") is None  # one model still free: a plain failure, as before
    monkeypatch.setitem(ai._model_down_until, "opencode-go/b", now + 300)
    with pytest.raises(ai.AIBusy) as busy:
        ai.ask("x")
    assert 290 < busy.value.retry_after_s <= 300 + 1e-6  # float error on a coarse clock (failed on Windows CI)


# ---- the pickers: "could not answer" is never "judged and found nothing" -------------------------------------------

def _signals(duration=600.0):
    return type("S", (), {"duration": duration})()


@pytest.fixture
def seeing(monkeypatch):
    monkeypatch.setattr(ai, "available", lambda: True)
    monkeypatch.setattr(ai, "can_see", lambda: True)
    monkeypatch.setattr(moments, "rank_windows",
                        lambda *a, **k: [Moment(10.0, 30.0, kind="visual"), Moment(60.0, 80.0, kind="visual")])


def test_pick_visual_on_a_busy_ai_raises_instead_of_returning_no_moments(seeing, monkeypatch):
    def busy(*a, **k):
        raise ai.AIBusy(578.0)

    monkeypatch.setattr(moments, "_ai_rank_visual", busy)
    with pytest.raises(ai.AIBusy):
        moments.pick_visual("v.mp4", INFO, _signals(), count=2, title="Talk", min_score=75.0)


def test_pick_visual_tells_no_answer_from_a_verdict(seeing, monkeypatch):
    monkeypatch.setattr(moments, "_ai_rank_visual", lambda *a, **k: None)
    with pytest.raises(ai.AIUnavailable):
        moments.pick_visual("v.mp4", INFO, _signals(), count=2, title="Talk", min_score=75.0)
    monkeypatch.setattr(moments, "_ai_rank_visual", lambda *a, **k: {"clips": []})
    assert moments.pick_visual("v.mp4", INFO, _signals(), count=2, title="Talk", min_score=75.0) == []


def test_pick_speech_on_a_busy_ai_raises_instead_of_falling_through(monkeypatch):
    from app.clipper.transcribe import Word
    words = [Word(text=("Word." if i % 8 == 7 else "word"), start=i * 0.4, end=i * 0.4 + 0.3) for i in range(200)]
    monkeypatch.setattr(ai, "available", lambda: True)

    def busy(*a, **k):
        raise ai.AIBusy(60.0)

    monkeypatch.setattr(ai, "ask_json", busy)
    with pytest.raises(ai.AIBusy):
        moments.pick_speech(words, _signals(80.0), count=2, min_sec=15, max_sec=30, min_score=75.0)
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: None)
    with pytest.raises(ai.AIUnavailable):
        moments.pick_speech(words, _signals(80.0), count=2, min_sec=15, max_sec=30, min_score=75.0)


# ---- the owner's clip queue waits too --------------------------------------------------------------------------------

def test_the_owner_queue_puts_a_job_back_until_the_ai_frees(monkeypatch):
    from app.clipper import job as clip_job
    from app.db import init_db, session_scope
    from app.models import ClipJob

    init_db()
    with session_scope() as db:
        db.query(ClipJob).delete()
        row = ClipJob(source="https://youtu.be/x", count=2)
        db.add(row)
        db.flush()
        job_id = row.id
    monkeypatch.setattr(clip_job, "clip_source", lambda *a, **k: {"ok": False, "error": "waiting for AI capacity",
                                                                    "clips": [], "warnings": [], "ai_wait_s": 600.0})
    assert clip_job.clip_queue_job() == {"processed": 0, "failed": 0, "waiting_for_ai": 1}
    with session_scope() as db:
        row = db.get(ClipJob, job_id)
        assert row.status == "queued" and row.stage == "waiting for AI capacity" and row.attempts == 0
        not_before = row.not_before if row.not_before.tzinfo else row.not_before.replace(tzinfo=timezone.utc)
        assert 590 < (not_before - datetime.now(timezone.utc)).total_seconds() <= 600
        assert row.result["ai_wait_since"] and row.error is None
    # Not taken again before its time.
    monkeypatch.setattr(clip_job, "clip_source", lambda *a, **k: pytest.fail("a waiting job is not run early"))
    assert clip_job.clip_queue_job() == {"processed": 0, "failed": 0}
    # Past the wait limit it ends as a failure that says why, instead of waiting forever.
    with session_scope() as db:
        row = db.get(ClipJob, job_id)
        row.not_before = datetime.now(timezone.utc) - timedelta(seconds=1)
        row.result = {**row.result, "ai_wait_since": (datetime.now(timezone.utc) - timedelta(hours=7)).isoformat()}
    monkeypatch.setattr(clip_job, "clip_source", lambda *a, **k: {"ok": False, "error": "waiting", "clips": [],
                                                                    "warnings": [], "ai_wait_s": 600.0})
    clip_job.clip_queue_job()
    with session_scope() as db:
        row = db.get(ClipJob, job_id)
        assert row.status == "failed" and "capacity" in row.error
