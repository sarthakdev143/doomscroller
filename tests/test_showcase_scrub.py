"""scripts/showcase/scrub_artifacts.py: what a private source's public workflow artifact may hold.

The repository is public, so its Actions artifacts are too. For a ``private_source`` (the MrBeast footage, used
with permission), only the finished Shorts and pictures taken from them may leave the runner: the vetting pack
(``vet/sheet_*.jpg`` is a frame every 2 s of the whole source) and the working-copy checks are frame grabs of the
source itself.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SHOWCASE = ROOT / "scripts" / "showcase"


@pytest.fixture()
def scrub(monkeypatch):
    monkeypatch.syspath_prepend(str(SHOWCASE))
    for name in ("CLIP_AI_API_KEY", "CLIP_STT_API_KEY", "DEEPGRAM_API_KEY", "PIXABAY_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    spec = importlib.util.spec_from_file_location("showcase_scrub_artifacts", SHOWCASE / "scrub_artifacts.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    yield module
    sys.modules.pop("showcase_scrub_artifacts", None)


def _upload(tmp_path: Path) -> Path:
    up = tmp_path / "mrbeast_6c"
    files = {
        "vet/sheet_01.jpg": b"\xff\xd8source frames",
        "vet/corner_top_left_01.jpg": b"\xff\xd8source corner",
        "vet/credit_band_01.jpg": b"\xff\xd8source band",
        "vet/vet_report.json": b'{"source_id": "mrbeast_6c"}',
        "checks/join_1.jpg": b"\xff\xd8working copy",
        "checks/first_frames.png": b"\x89PNG working copy",
        "checks/language.json": b'{"verdict": "en"}',
        "cover.webp": b"RIFF stray picture",
        "clips/clip_01_42_84.jpg": b"\xff\xd8poster",
        "clips/clip_01_42_84_manifest.json": b"{}",
        "judge/clip_01_42_84_sheet.jpg": b"\xff\xd8rendered clip",
        "judge/judge.json": b"{}",
        "result.json": b"{}",
    }
    for rel, data in files.items():
        path = up / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return up


def _left(up: Path) -> set[str]:
    return {p.relative_to(up).as_posix() for p in up.rglob("*") if p.is_file()}


def test_private_source_keeps_no_frame_grab_of_the_source(scrub, tmp_path, capsys):
    up = _upload(tmp_path)
    assert scrub.main([str(up), "--private"]) == 0
    assert _left(up) == {
        "vet/vet_report.json", "checks/language.json", "clips/clip_01_42_84.jpg", "clips/clip_01_42_84_manifest.json",
        "judge/clip_01_42_84_sheet.jpg", "judge/judge.json", "result.json",
    }
    assert "private source: 6 frame grabs of the source removed" in capsys.readouterr().out


def test_public_source_keeps_its_vetting_pack(scrub, tmp_path):
    up = _upload(tmp_path)
    assert scrub.main([str(up)]) == 0
    assert {"vet/sheet_01.jpg", "checks/join_1.jpg", "cover.webp"} <= _left(up)


def test_private_flag_may_come_before_the_folder(scrub, tmp_path):
    up = _upload(tmp_path)
    assert scrub.main(["--private", str(up)]) == 0
    assert "vet/sheet_01.jpg" not in _left(up)


def test_the_showcase_workflow_passes_private_to_the_scrub_of_a_private_source():
    workflow = (ROOT / ".github" / "workflows" / "showcase.yml").read_text(encoding="utf-8")
    job = workflow.split("\n  refine:", 1)[0]
    scrub_step = job.split("- name: Scrub and leak-check artifacts", 1)[1].split("- name: Upload artifacts", 1)[0]
    assert "PRIVATE: ${{ steps.plan.outputs.private }}" in scrub_step
    assert 'if [ "$PRIVATE" = "true" ]; then private="--private"; fi' in scrub_step
    assert "scrub_artifacts.py" in scrub_step and "$private" in scrub_step
