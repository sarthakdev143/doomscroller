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
