"""scripts/gha_render_setup.py against a fake `gh`: creates a missing repo, pushes the kit only when it differs,
sends every secret on stdin (never on a command line, never printed), builds RENDER_ENV without secrets, SAAS_*
values or local paths, and dispatches a selftest whose ticket opens with that repo's key."""
from __future__ import annotations

import base64
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SECRET = "sk-very-secret-value-123"


@pytest.fixture()
def setup_mod():
    spec = importlib.util.spec_from_file_location("gha_render_setup", ROOT / "scripts" / "gha_render_setup.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeGh:
    def __init__(self, existing=()):
        self.repos = {r: {"default_branch": "main", "private": False} for r in existing}
        self.files: dict[tuple[str, str], bytes] = {}
        self.secrets: dict[tuple[str, str], str] = {}
        self.variables: dict[tuple[str, str], str] = {}
        self.calls: list[list[str]] = []
        self.dispatched: list[dict] = []

    def __call__(self, cmd, input=None, **kw):
        assert cmd[0] == "gh"
        args = cmd[1:]
        self.calls.append(list(args))
        ok = lambda out="": subprocess.CompletedProcess(cmd, 0, out, "")  # noqa: E731
        if args[:2] == ["auth", "status"]:
            return ok()
        if args[0] == "api":
            method, path = args[2], args[3]
            fields = dict(a.split("=", 1) for a in args[5::2]) if len(args) > 4 else {}
            if path.startswith("repos/") and path.count("/") == 2:
                repo = path[6:]
                if repo in self.repos:
                    return ok(json.dumps(self.repos[repo]))
                return subprocess.CompletedProcess(cmd, 1, "", "HTTP 404: Not Found")
            if "/contents/" in path:
                repo, rest = path[6:].split("/contents/")
                name = rest.split("?")[0]
                if method == "PUT":
                    self.files[(repo, name)] = base64.b64decode(fields["content"])
                    return ok("{}")
                if (repo, name) in self.files:
                    return ok(json.dumps({"sha": "s1", "content": base64.b64encode(self.files[(repo, name)]).decode()}))
                return subprocess.CompletedProcess(cmd, 1, "", "HTTP 404: Not Found")
        if args[:2] == ["repo", "create"]:
            self.repos[args[2]] = {"default_branch": "main", "private": "--private" in args}
            return ok()
        if args[:2] == ["secret", "set"]:
            self.secrets[(args[4], args[2])] = input
            return ok()
        if args[:2] == ["variable", "set"]:
            self.variables[(args[4], args[2])] = input
            return ok()
        if args[:2] == ["workflow", "run"]:
            fields = dict(a.split("=", 1) for a in args[8::2])
            self.dispatched.append({"repo": args[4], **fields})
            return ok()
        if args[:2] == ["run", "list"]:
            runs = [{"databaseId": 1, "displayTitle": f"render {d['corr']}", "status": "completed",
                     "conclusion": "success", "url": "https://github.com/x"} for d in self.dispatched]
            return ok(json.dumps(runs))
        raise AssertionError(f"unexpected gh call {args}")


def _env(tmp_path, monkeypatch):
    env = tmp_path / ".env.saas"
    env.write_text("\n".join([
        "SAAS_SECRET_KEY=test-secret-key-not-for-production-0123456789", "SAAS_PUBLIC_URL=https://app.example", "SAAS_GHA_TARGETS=acct/render-1",
        "SAAS_GHA_CODE_REPO=owner/doomscroller", f"SAAS_GHA_CODE_REF={'b' * 40}",
        f"DEEPGRAM_API_KEY={SECRET}", f"CLIP_AI_API_KEY={SECRET}-2", "CLIP_AI_BACKEND=api",
        "CLIP_AI_API_MODEL=openai/gpt-oss-120b", "CLIP_AI_API_MAX_TOKENS=2048", "CLIP_MUSIC_DIR=C:/Users/owner/music",
        "MYSTERY_TOKEN=abc", "SOME_COOKIE_JAR=x",
        "GROWTH_ENABLED=true", ""]), encoding="utf-8")
    monkeypatch.setenv("SAAS_ENV_FILE", str(env))
    for name in ("SAAS_GHA_TARGETS", "SAAS_GHA_CODE_REPO", "SAAS_GHA_CODE_REF", "SAAS_RENDER_APP_URL", "SAAS_PUBLIC_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("time.sleep", lambda s: None)
    return env


def test_setup_creates_pushes_sets_secrets_on_stdin_and_selftests(setup_mod, tmp_path, monkeypatch, capsys):
    from saas.render import tokens

    _env(tmp_path, monkeypatch)
    gh = FakeGh()
    rc = setup_mod.main(["--visibility", "public", "--ping"], runner=gh)
    out = capsys.readouterr().out
    assert rc == 0, out
    repo = "acct/render-1"
    assert gh.repos[repo]["private"] is False
    assert gh.files[(repo, ".github/workflows/render.yml")] == (ROOT / "render" / "gha" / "render.yml").read_bytes()
    assert (repo, "README.md") in gh.files
    assert gh.secrets[(repo, "DEEPGRAM_API_KEY")] == SECRET and gh.secrets[(repo, "CLIP_AI_API_KEY")] == f"{SECRET}-2"
    assert gh.secrets[(repo, "RENDER_TICKET_KEY")] == tokens.ticket_key_secret(repo)
    assert gh.variables[(repo, "RENDER_CODE_REPO")] == "owner/doomscroller"
    render_env = gh.variables[(repo, "RENDER_ENV")]
    assert "CLIP_AI_BACKEND=api" in render_env and "CLIP_AI_API_MODEL=openai/gpt-oss-120b" in render_env
    assert "CLIP_AI_API_MAX_TOKENS=2048" in render_env  # a number, not a secret: Groq needs the cap
    for absent in ("SAAS_", "GROWTH_", "CLIP_MUSIC_DIR", "MYSTERY_TOKEN", "SOME_COOKIE_JAR", SECRET):
        assert absent not in render_env
    for call in gh.calls:  # never a secret on a command line
        assert not any(SECRET in a for a in call)
    assert SECRET not in out and "MYSTERY_TOKEN" in out  # named as not sent, value never shown
    sent = gh.dispatched[0]
    assert sent["code_ref"] == "b" * 40 and sent["mode"] == "selftest"
    opened = tokens.open_ticket(repo, sent["ticket"])
    assert opened["m"] == "selftest" and opened["u"] == "https://app.example" and tokens.selftest_token_valid(opened["t"])
    assert "SAAS_RENDER_BACKEND=gha" in out and "SAAS_GHA_CODE_REF=" + "b" * 40 in out


def test_setup_is_idempotent_and_needs_a_visibility_to_create(setup_mod, tmp_path, monkeypatch, capsys):
    _env(tmp_path, monkeypatch)
    with pytest.raises(SystemExit) as err:
        setup_mod.main(["--no-verify"], runner=FakeGh())
    assert "--visibility" in str(err.value)
    gh = FakeGh(existing=["acct/render-1"])
    assert setup_mod.main(["--no-verify"], runner=gh) == 0
    puts = [c for c in gh.calls if c[:3] == ["api", "-X", "PUT"]]
    assert len(puts) == 2
    gh.calls.clear()
    assert setup_mod.main(["--no-verify", "--no-secrets"], runner=gh) == 0
    assert not [c for c in gh.calls if c[:3] == ["api", "-X", "PUT"]]  # nothing changed, nothing written
    assert "up to date" in capsys.readouterr().out


def test_the_secrets_set_are_exactly_the_keys_the_render_step_reads(setup_mod):
    """A key only one side names is a provider the runners never get (or a secret set for nothing)."""
    import re

    from app.clipper import ai

    workflow = (ROOT / "render" / "gha" / "render.yml").read_text(encoding="utf-8")
    passed = set(re.findall(r"^\s+([A-Z][A-Z0-9_]*): \$\{\{ secrets\.\1 \}\}$", workflow, re.MULTILINE))
    assert passed - {"RENDER_TICKET_KEY"} == set(setup_mod.SECRET_NAMES)
    # Every free provider the AI chain may use by default reaches the runners.
    assert {r["key_env"] for r in (*ai.FREE_TEXT_ROUTES, *ai.FREE_VISION_ROUTES)} <= set(setup_mod.SECRET_NAMES)


def test_the_cloudflare_account_id_reaches_the_runners_as_a_setting(setup_mod):
    secrets, render_env, skipped = setup_mod.split_env({"CLIP_AI_CLOUDFLARE_ACCOUNT_ID": "a" * 32,
                                                        "CLOUDFLARE_AI_API_KEY": SECRET})
    assert f"CLIP_AI_CLOUDFLARE_ACCOUNT_ID={'a' * 32}" in render_env and SECRET not in render_env
    assert secrets == {"CLOUDFLARE_AI_API_KEY": SECRET} and skipped == []


def test_several_keys_in_one_secret_reach_the_runners_unchanged(setup_mod):
    keys = {"GEMINI_API_KEY": "gm_a,gm_b", "DEEPGRAM_API_KEY": "dg_a, dg_b", "PIXABAY_API_KEY": "px_a;px_b"}
    secrets, render_env, _ = setup_mod.split_env(keys)
    assert secrets == keys and "gm_a" not in render_env  # balanced on the runner (app/balance.py), never split here


def test_dry_run_writes_nothing(setup_mod, tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    gh = FakeGh()
    assert setup_mod.main(["--visibility", "private", "--dry-run"], runner=gh) == 0
    assert not gh.repos and not gh.files and not gh.secrets and not gh.dispatched
