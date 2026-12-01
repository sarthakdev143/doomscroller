"""The SaaS surfaces that read the language registry (app/clipper/languages.py): the job API, the render capability, the
site's facts, and that no surface keeps a list of its own. The engine side is tests/test_languages.py."""
from __future__ import annotations

from pathlib import Path

import pytest

from app.clipper import languages

ROOT = Path(__file__).resolve().parents[2]


# ---- the SaaS surfaces -----------------------------------------------------------------------------------------

def test_the_api_takes_exactly_the_registry_codes():
    from saas.auth.errors import ApiError
    from saas.jobs import service

    assert service.parse_options({"language": "ta"}).language == "ta"
    assert service.parse_options({}).language == "auto"
    with pytest.raises(ApiError) as err:
        service.parse_options({"language": "ja"})
    assert err.value.code == "invalid_options" and "language" in err.value.message
    from saas.web import content

    assert content.job_limits()["language"] == ["auto", *languages.CODES]


def test_every_surface_reads_the_registry():
    """No second list: each surface names the registry, not its own copy."""
    read = {path: (ROOT / path).read_text(encoding="utf-8") for path in (
        "saas/jobs/service.py", "saas/mcp/server.py", "saas/web/app_pages.py", "saas/web/templates/app/new.html",
        "saas/jobs/editor.py", "saas/jobs/package.py", "saas/web/redesign.py", "app/clipper/standalone.py",
        "app/clipper/transcribe.py", "app/clipper/moments.py", "app/clipper/whisper_stt.py")}
    assert 'LanguageCode = Literal[("auto", *languages.CODES)]' in read["saas/jobs/service.py"]
    assert "service.LanguageCode" in read["saas/mcp/server.py"]
    assert "languages=languages.LANGUAGES" in read["saas/web/app_pages.py"]
    assert "{%- for lang in languages %}" in read["saas/web/templates/app/new.html"]
    assert "languages.caption_preview(" in read["saas/jobs/editor.py"]
    assert "languages.hashtag(" in read["saas/jobs/package.py"]
    assert "from app.clipper import languages" in read["saas/web/redesign.py"]
    assert "languages.CODES" in read["app/clipper/standalone.py"]
    assert "languages.BY_CODE[hint].stt" in read["app/clipper/transcribe.py"]
    assert "languages.get(language)" in read["app/clipper/moments.py"]
    assert "for lang in LANGUAGES" in read["app/clipper/whisper_stt.py"]
    for path, text in read.items():
        assert '"auto", "en", "hi"' not in text, f"{path} keeps its own language list"


def test_a_runner_needs_only_the_language_keys_a_job_can_use():
    from app.clipper import standalone
    from saas.render.dispatcher import needed_capabilities

    have = {k: v for k, v in standalone.capabilities().items() if k.startswith("language_")}
    assert set(have) == {f"language_{c}" for c in languages.CODES}
    assert not [k for k in needed_capabilities(have, {"language": "en"}) if k.startswith("language_")]
    assert not [k for k in needed_capabilities(have, {"language": "hi"}) if k.startswith("language_")]
    assert [k for k in needed_capabilities(have, {"language": "ta"}) if k.startswith("language_")] == ["language_ta"]
    assert len([k for k in needed_capabilities(have, {"language": "auto"}) if k.startswith("language_")]) == len(have)


def test_the_site_counts_the_registry():
    from saas.web import redesign

    facts = redesign.language_facts()
    assert facts["count"] == len(languages.LANGUAGES) and facts["names"][:2] == ["English", "Hindi"]
    assert "Tamil" in facts["line_text"] and "English" not in facts["line_text"]
