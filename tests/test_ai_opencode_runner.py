"""The render runners' OpenCode CLI: extra AI capacity after the API routes, on the free models of the account behind
OPENCODE_API_KEY. Fakes only: no CLI runs and no request leaves the machine."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from app.clipper import ai
from app.config import settings

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = (ROOT / "render" / "gha" / "render.yml").read_text(encoding="utf-8")
GROQ = "https://api.groq.com/openai/v1"


def _workflow_env(name: str) -> str:
    match = re.search(rf'^\s+{name}: "([^"]*)"$', WORKFLOW, re.MULTILINE)
    assert match, name
    return match.group(1)


def _steps() -> list[str]:
    return re.split(r"\n      - ", WORKFLOW.split("\n    steps:\n", 1)[1])


def test_the_cli_is_installed_and_tried_only_when_the_key_exists():
    check = next(s for s in _steps() if "name: OpenCode key?" in s)
    assert "OPENCODE_API_KEY: ${{ secrets.OPENCODE_API_KEY }}" in check
    assert 'if [ -n "$OPENCODE_API_KEY" ]; then echo "on=true" >> "$GITHUB_OUTPUT"; fi' in check
    gated = [s for s in _steps() if "OpenCode" in s.split("\n", 1)[0] and "OpenCode key?" not in s]
    assert len(gated) == 4  # cache, install, PATH, smoke
    for step in gated:
        assert "steps.opencode.outputs.on == 'true'" in step, step.split("\n", 1)[0]
    smoke = next(s for s in gated if "smoke" in s)
    assert "inputs.mode == 'selftest'" in smoke and "continue-on-error: true" in smoke
    assert re.fullmatch(r"\d+\.\d+\.\d+", _workflow_env("OPENCODE_CLI_VERSION"))  # pinned, so the cache key holds


def test_the_free_models_strongest_first_and_vision_on_the_vl_model():
    models = _workflow_env("OPENCODE_MODEL").split(",")
    assert models == ["opencode/deepseek-v4.1-flash-free", "opencode/mimo-v2.6-flash-free",
                      "opencode/nemotron-3.5-super-vl-free", "opencode/hy4-flash-free",
                      "opencode/nemotron-3.5-lightning-free", "opencode/flint-40b-free", "opencode/iceman-free",
                      "opencode/seaglass-alpha-free", "opencode/tidepool-alpha-free"]
    assert not any("jev" in m for m in models)  # a decision model, not a chat model
    assert _workflow_env("OPENCODE_VISION_MODEL") == "opencode/nemotron-3.5-super-vl-free"


def _fake_cli(monkeypatch, answer):
    """`answer(model, command)` -> CompletedProcess; every model tried is recorded."""
    tried: list[str] = []

    def run(command, **kwargs):
        model = command[command.index("--model") + 1]
        tried.append(model)
        return answer(model, command)

    monkeypatch.setattr(ai, "opencode_path", lambda: "opencode")
    monkeypatch.setattr(ai, "_command_prefix", lambda b: [b])
    monkeypatch.setattr(ai.subprocess, "run", run)
    monkeypatch.setattr(ai, "_model_down_until", {})
    monkeypatch.setattr(ai, "_warned", set())
    return tried


def _said(command, text):
    return subprocess.CompletedProcess(command, 0, stdout='{"type":"text","part":{"text":"%s"}}' % text, stderr="")


def test_a_refused_or_ended_free_model_rests_for_the_day_and_warns_once(monkeypatch, caplog):
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)  # the owner's logged-in CLI: no keys to balance
    monkeypatch.setattr(settings, "opencode_model", "opencode/gone-free,opencode/limited-free,opencode/ok-free")

    def answer(model, command):
        if model == "opencode/gone-free":
            return subprocess.CompletedProcess(command, 1, stdout='{"type":"error","error":{"message":"HTTP 403 Forbidden"}}',
                                               stderr="")
        if model == "opencode/limited-free":
            return subprocess.CompletedProcess(command, 1, stdout="", stderr="429 Too Many Requests")
        return _said(command, "ok")

    tried = _fake_cli(monkeypatch, answer)
    now = ai.time.monotonic()
    with caplog.at_level("WARNING"):
        assert ai._ask_opencode("x") == "ok"
        assert tried == ["opencode/gone-free", "opencode/limited-free", "opencode/ok-free"]
        assert ai._model_down_until["opencode/gone-free"] - now >= ai._MODEL_RETIRE_SEC - 5
        assert 0 < ai._model_down_until["opencode/limited-free"] - now <= ai._OPENCODE_REST_SEC + 5
        tried.clear()
        assert ai._ask_opencode("x") == "ok"
    assert tried == ["opencode/ok-free"]
    assert caplog.text.count("no longer offered") == 1

    ended = "The free promotion for this model has ended."
    assert ai._RETIRE_ERROR_RE.search(ended) and ai._RETIRE_ERROR_RE.search("Model unavailable")
    assert not ai._RETIRE_ERROR_RE.search("429 Too Many Requests")


def test_several_keys_take_turns_and_a_refused_key_rests_alone(monkeypatch, tmp_path, caplog):
    keys = ["oc_key_one_SECRET", "oc_key_two_SECRET", "oc_key_three_SECRET"]
    monkeypatch.setenv("OPENCODE_API_KEY", ",".join(keys))
    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    monkeypatch.setattr(settings, "opencode_model", "opencode/a-free,opencode/b-free")
    monkeypatch.setattr(ai.tempfile, "gettempdir", lambda: str(tmp_path))
    seen: list[tuple[str, str, str]] = []

    def run(command, **kwargs):
        env = kwargs["env"]
        model = command[command.index("--model") + 1]
        seen.append((model, env["OPENCODE_API_KEY"], env["OPENCODE_DB"]))
        if env["OPENCODE_API_KEY"] == keys[1]:
            return subprocess.CompletedProcess(command, 1, stdout="", stderr=f"429 Too Many Requests for {keys[1]}")
        return _said(command, "ok")

    _fake_cli(monkeypatch, lambda m, c: None)
    monkeypatch.setattr(ai.subprocess, "run", run)
    with caplog.at_level("INFO"):
        for _ in range(4):
            assert ai._ask_opencode("x") == "ok"
    used = [k for _, k, _ in seen]
    # one key per call, least used first: 1, then 2 (refused, so 3 takes that call), then 1 and 3 share the rest
    assert used == [keys[0], keys[1], keys[2], keys[0], keys[2]]
    assert {m for m, _, _ in seen} == {"opencode/a-free"}  # a key's limit is not the model's
    assert all(db.startswith(str(tmp_path)) for _, _, db in seen)  # no saved login can outrank the key
    assert "key 2 of 3" in caplog.text and not any(k in caplog.text for k in keys)

    # Refused (403) on every key: each model is out for the day, and no key is blamed for a model's refusal.
    monkeypatch.setattr(ai.subprocess, "run", lambda c, **k: subprocess.CompletedProcess(c, 1, stdout="", stderr="HTTP 403"))
    assert ai._ask_opencode("x") is None
    for model in ("opencode/a-free", "opencode/b-free"):
        assert ai._model_down_until.get(model, 0) > ai.time.monotonic() + 3600
    assert ai._ask_opencode("x") is None
    assert ai.balance.pick(ai.OPENCODE_POOL, keys) is not None


def test_a_model_limit_rests_the_pair_and_moves_on_while_a_bad_key_rests_the_key(monkeypatch, tmp_path):
    keys = ["oc_key_one_SECRET", "oc_key_two_SECRET"]
    monkeypatch.setenv("OPENCODE_API_KEY", ",".join(keys))
    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    monkeypatch.setattr(settings, "opencode_model", "opencode/a-free,opencode/b-free")
    monkeypatch.setattr(ai.tempfile, "gettempdir", lambda: str(tmp_path))
    limit = ('{"type":"error","error":{"message":"Free usage limit reached. Connect a provider or subscribe to OpenCode '
             'Go to keep going, or switch models.","status":429}}')
    seen: list[tuple[str, str]] = []

    def run(command, **kwargs):
        model, key = command[command.index("--model") + 1], kwargs["env"]["OPENCODE_API_KEY"]
        seen.append((model, key))
        if model == "opencode/a-free":
            return subprocess.CompletedProcess(command, 1, stdout=limit, stderr="")
        if key == keys[1]:
            return subprocess.CompletedProcess(command, 1, stdout="", stderr="401 Unauthorized")
        return _said(command, "ok")

    _fake_cli(monkeypatch, lambda m, c: None)
    monkeypatch.setattr(ai.subprocess, "run", run)
    assert ai._ask_opencode("x") == "ok"
    # a's limit on both keys moves the call on to b, where key 1 answers
    assert seen == [("opencode/a-free", keys[0]), ("opencode/a-free", keys[1]), ("opencode/b-free", keys[0])]
    assert "opencode/a-free" not in ai._model_down_until  # only the (key, a) pairs rest
    assert ai.balance.pick(ai._pair_pool("opencode/a-free"), keys) is None
    assert ai.balance.pick(ai.OPENCODE_POOL, keys) == keys[1]  # neither key is blamed: key 2 is least used

    seen.clear()
    assert ai._ask_opencode("x") == "ok"
    # a's pairs still rest; on b key 2 is least used, gets a 401 and is out for every model; key 1 answers
    assert seen == [("opencode/b-free", keys[1]), ("opencode/b-free", keys[0])]
    # the 401 rests key 2 in the refused pool (tried last, never busy), not the capacity pool key 1 answers from
    assert ai.balance.wait(ai._OPENCODE_REFUSED_POOL, [keys[1]]) > 3600 and ai.balance.wait(ai.OPENCODE_POOL, keys) == 0


@pytest.fixture
def api_chain(monkeypatch):
    """The runner's api backend on Groq, every API route spent, and the OpenCode CLI installed."""
    for name, value in {"clip_ai_backend": "api", "clip_ai_api_provider": "openai_compatible",
                        "clip_ai_api_base_url": GROQ, "clip_ai_api_key": "gsk_test_only",
                        "clip_ai_api_model": "openai/gpt-oss-120b", "clip_ai_api_vision_model": "qwen/qwen3.8-27b",
                        "clip_ai_api_models": "openai/gpt-oss-120b", "clip_ai_api_vision_models": "qwen/qwen3.8-27b",
                        "opencode_model": "opencode/deepseek-v4.1-flash-free,opencode/mimo-v2.6-flash-free",
                        "opencode_vision_model": "opencode/nemotron-3.5-super-vl-free"}.items():
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(ai, "claude_path", lambda: None)
    monkeypatch.setattr(ai, "_ask_api", lambda *a, **k: (_ for _ in ()).throw(ai.AIBusy(600.0)))


def test_the_api_backend_overflows_into_opencode_only_with_the_key(api_chain, monkeypatch, tmp_path):
    tried = _fake_cli(monkeypatch, lambda model, command: _said(command, model))
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
    with pytest.raises(ai.AIBusy):
        ai.ask("x")
    assert tried == []  # no key: the API chain alone, as before

    monkeypatch.setenv("OPENCODE_API_KEY", "oc_test_only")
    assert ai.available() and ai.can_see()
    assert ai.ask("x") == "opencode/deepseek-v4.1-flash-free"
    frame = tmp_path / "f.jpg"
    frame.write_bytes(b"jpg")
    assert ai.ask("x", files=[str(frame)]) == "opencode/nemotron-3.5-super-vl-free"  # pictures go to the VL model

    monkeypatch.setattr(ai, "_ask_api", lambda *a, **k: "from groq")
    tried.clear()
    assert ai.ask("x") == "from groq" and tried == []  # an API answer never reaches OpenCode


def test_every_route_resting_still_raises_busy_with_the_first_to_free(api_chain, monkeypatch):
    monkeypatch.setenv("OPENCODE_API_KEY", "oc_test_only")
    _fake_cli(monkeypatch, lambda model, command: pytest.fail("a resting model is not tried"))
    now = ai.time.monotonic()
    ai._model_down_until.update({"opencode/deepseek-v4.1-flash-free": now + 300,
                                 "opencode/mimo-v2.6-flash-free": now + 900})
    with pytest.raises(ai.AIBusy) as busy:
        ai.ask("x")
    assert 290 < busy.value.retry_after_s <= 300 + 1e-6


def test_refused_opencode_keys_never_park_a_job_as_busy(api_chain, monkeypatch):
    """Regression (2026-12-26): every OpenCode key 401'd and balance.wait(OPENCODE_POOL) read the 24h key
    retirements as capacity, so ask() raised AIBusy(86400) and the caller parked the job for an hour.
    Refused keys are misconfiguration, not a limit: they rest in their own pool, tried last."""
    keys = ["oc_key_one_SECRET", "oc_key_two_SECRET"]
    monkeypatch.setenv("OPENCODE_API_KEY", ",".join(keys))
    monkeypatch.setattr(ai, "_ask_api", lambda *a, **k: None)
    err = '{"type":"error","error":{"message":"invalid x-api-key","status":401}}'
    _fake_cli(monkeypatch, lambda m, c: subprocess.CompletedProcess(c, 1, stdout=err, stderr=""))
    assert ai.ask("x") is None
    assert ai.balance.wait(ai.OPENCODE_POOL, keys) == 0
    assert ai.balance.wait(ai._OPENCODE_REFUSED_POOL, keys) > 3600
