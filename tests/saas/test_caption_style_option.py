"""The caption style a customer picks: one option, validated by the job API, carried to the engine, offered over MCP."""
from __future__ import annotations

import re
import sys
import types
from pathlib import Path

import pytest

from saas.auth.errors import ApiError
from saas.jobs import service

ROOT = Path(__file__).resolve().parents[2]


def test_the_saas_list_mirrors_the_engines_styles():
    from app.clipper import caption_styles

    assert service.CAPTION_STYLES == caption_styles.NAMES
    assert service.JobOptions().caption_style == caption_styles.DEFAULT == "bold"


@pytest.mark.parametrize("name", service.CAPTION_STYLES)
def test_every_style_is_a_valid_job_option(name):
    assert service.parse_options({"caption_style": name}).caption_style == name


@pytest.mark.parametrize("bad", ["comic", "", "BOLD", 3, None])
def test_an_unknown_style_is_a_400(bad):
    with pytest.raises(ApiError) as caught:
        service.parse_options({"caption_style": bad})
    assert caught.value.status == 400 and caught.value.code == "invalid_options"


def test_the_engine_hands_the_style_to_the_clipper(tmp_path, monkeypatch):
    import app.clipper as clipper_pkg

    from saas.jobs.engine import ClipperEngine

    seen = {}

    def clip_to_directory(source, out_dir, **kw):
        seen.update(kw)
        return {"source": {"title": "t", "duration_s": 61}, "clips": []}

    fake = types.ModuleType("app.clipper.standalone")
    fake.clip_to_directory = clip_to_directory
    fake.ClipError = RuntimeError
    monkeypatch.setitem(sys.modules, "app.clipper.standalone", fake)
    monkeypatch.setattr(clipper_pkg, "standalone", fake, raising=False)
    run = dict(source="/x/in.mp4", out_dir=tmp_path, brand_name=None, watermark_text=None, recent_memes=(),
               on_stage=lambda s, p: None)
    ClipperEngine().run(options={"caption_style": "karaoke"}, **run)
    assert seen["caption_style"] == "karaoke"
    ClipperEngine().run(options={}, **run)
    assert seen["caption_style"] == "bold", "a job from before styles existed keeps the house look"


def test_mcp_create_clips_offers_exactly_the_styles():
    source = (ROOT / "saas" / "mcp" / "server.py").read_text(encoding="utf-8")
    offered = re.search(r'caption_style: Annotated\[Literal\[([^\]]+)\]', source)
    assert offered, "create_clips takes a caption_style"
    assert tuple(re.findall(r'"(\w+)"', offered.group(1))) == service.CAPTION_STYLES
    assert '"caption_style": caption_style' in source


def test_the_contract_documents_the_option():
    contract = (ROOT / "docs" / "saas" / "CONTRACT.md").read_text(encoding="utf-8")
    assert "caption_style" in contract
    assert all(name in contract for name in service.CAPTION_STYLES)


def test_the_new_job_picker_offers_every_style_with_its_rendered_samples():
    page = (ROOT / "saas" / "web" / "templates" / "app" / "new.html").read_text(encoding="utf-8")
    offered = re.findall(r'name="caption_style" value="(\w+)"', page)
    assert tuple(offered) == service.CAPTION_STYLES
    assert re.search(r'name="caption_style" value="bold"[^>]*checked', page), "the house look is the default"
    media = ROOT / "saas" / "web" / "static" / "media" / "caption-styles"
    for name in service.CAPTION_STYLES:
        for lang in ("en", "hi"):
            # The still in the picker and the animated band in the preview, both drawn by libass on Actions.
            assert (media / f"{name}-{lang}-still.webp").is_file() and (media / f"{name}-{lang}.webp").is_file()
    script = (ROOT / "saas" / "web" / "static" / "js" / "app-new.js").read_text(encoding="utf-8")
    assert "caption_style: f.caption_style.value" in script


class _Api:
    """Just enough of the runner's app API for one render: the spec, downloads, uploads and the result."""

    def __init__(self, spec):
        self.spec, self.result = spec, None

    def json(self, method, path, json=None, **kw):
        if path == "/spec":
            return self.spec
        if path == "/result":
            self.result = json
            return {"status": "done"}
        return {}

    def download(self, url, dest, size):
        Path(dest).write_bytes(b"video")

    def upload(self, path, name, part):
        return {"name": name}


def _runner():
    import importlib.util

    spec = importlib.util.spec_from_file_location("caption_run_job", ROOT / "render" / "gha" / "run_job.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _spec(options, capabilities):
    return {"protocol": 3, "job_id": "job_1", "options": options, "watermark_text": None, "recent_memes": [],
            "source": {"url": "/source", "size": 5, "name": "source.mp4", "meta": {"title": "t"}}, "assets": [],
            "capabilities": capabilities, "limits": {}, "heartbeat_s": 3600}


def test_a_remote_render_draws_the_chosen_style(tmp_path):
    import io

    rj, seen = _runner(), {}

    def clip(source, out_dir, **kw):
        seen.update(kw)
        return {"source": {}, "clips": []}

    api = _Api(_spec({"clips": 1, "caption_style": "karaoke", "language": "hi"}, {"caption_style_karaoke": True}))
    have = {"caption_style_karaoke": True}
    assert rj.render(api, rj.Say(io.StringIO()), tmp_path, clipper=clip, capabilities=lambda: have) == 0
    assert seen["caption_style"] == "karaoke" and seen["language"] == "hi"
    api = _Api(_spec({"clips": 1}, {}))
    rj.render(api, rj.Say(io.StringIO()), tmp_path / "b", clipper=clip, capabilities=lambda: {})
    assert seen["caption_style"] == "bold", "a job from before styles existed keeps the house look"


def test_a_runner_on_older_code_refuses_rather_than_drawing_the_wrong_look(tmp_path):
    """The laptop names every style it can draw and its Hindi word timing; a runner checked out before them lacks
    those names, so the hand-off fails as infrastructure and the job renders on the laptop."""
    import io

    from app.clipper import caption_styles, standalone
    from app.config import settings

    caps = standalone.capabilities()
    assert all(caps[f"caption_style_{name}"] for name in caption_styles.NAMES)
    assert caps["sarvam_word_timing"] == caps["sarvam"] == bool(str(settings.sarvam_api_key or "").strip())
    rj = _runner()
    older = {k: v for k, v in caps.items() if not k.startswith("caption_style_")}
    api = _Api(_spec({"clips": 1, "caption_style": "pop"}, caps))
    with pytest.raises(rj.Infra) as refused:
        rj.render(api, rj.Say(io.StringIO()), tmp_path, clipper=lambda *a, **k: {}, capabilities=lambda: older)
    assert refused.value.args and "caption_style_pop" in str(refused.value)


def test_a_job_requires_only_its_own_look_and_hindi_timing_when_it_may_be_hindi():
    from app.clipper import standalone
    from saas.render.dispatcher import needed_capabilities as required

    caps = {**standalone.capabilities(), "sarvam": True, "sarvam_word_timing": True}
    karaoke = required(caps, {"caption_style": "karaoke", "language": "auto"})
    assert [k for k in karaoke if k.startswith("caption_style_")] == ["caption_style_karaoke"]
    assert karaoke["sarvam_word_timing"] is True and karaoke["sarvam"] is True
    plain = required(caps, {"language": "en"})
    assert not any(k.startswith("caption_style_") for k in plain), "bold is drawn alike by every runner"
    assert "sarvam_word_timing" not in plain and plain["sarvam"] is True
    assert not any(k.startswith("caption_style_") for k in required(caps, {"caption_style": "pop", "captions": False}))
    assert not any(required(None, None).values()), "nothing is asked of a runner for a job that asks nothing"
