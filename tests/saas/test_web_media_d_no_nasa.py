"""No NASA footage is left in direction D's shipped media.

The MrBeast film and Shorts replaced the NASA ones in saas/web/static/media/d/ (docs/saas/landing-d-sources.md). A
leftover NASA file is not harmless: the live app's sign-in pages showed a NASA still as their background after the
swap began. So every file there, and every manifest, is checked against the NASA media as it shipped (each file's
content hash, as its own film.json and shorts.json recorded them, and the NASA Shorts' ids and words).
"""
import hashlib
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MEDIA = ROOT / "saas" / "web" / "static" / "media" / "d"

# The NASA media's first 10 hex digits of sha256, as its film.json and shorts.json recorded them (commit 1251387).
NASA_FILES = {
    "desk-k.bin": "40b957ef13", "desk-1.bin": "42eabd9813", "desk-2.bin": "e9264699d4", "desk-3.bin": "99661ed5af",
    "desk-n.bin": "ed93c4fe08", "desk-s1.jpg": "9d46f7b644", "desk-s2.jpg": "57747775ca", "desk-s3.jpg": "214b2ff99b",
    "phone-k.bin": "c7994935ba", "phone-1.bin": "eaad7d015b", "phone-2.bin": "74eeac71b1", "phone-3.bin": "917f5c48ae",
    "phone-n.bin": "a7f9be3ef0", "phone-s1.jpg": "397358415a", "phone-s2.jpg": "f0c40258c0", "phone-s3.jpg": "8cd83ffda9",
    "short-clip_01_20_50.mp4": "51d2011e61", "short-clip_01_20_50.jpg": "202a2be0d5",
    "short-clip_02_64_85.mp4": "a6582d522b", "short-clip_02_64_85.jpg": "829fe8193b",
    "short-neptune_clip_01_0_29.mp4": "9a4b58c648", "short-neptune_clip_01_0_29.jpg": "bac4433008",
}
NASA_IDS = ("clip_01_20_50", "clip_02_64_85", "neptune_clip_01_0_29")
# Words only the NASA footage's manifests carried: its sources, its credits and its Shorts' titles.
NASA_WORDS = re.compile(r"\bnasa\b|black ?holes?|neptune|sciencecasts|301_blackholes|302_eyeonneptune|"
                        r"event horizon|images(?:-assets)?\.nasa\.gov", re.IGNORECASE)


def _files():
    if not MEDIA.is_dir() or not any(MEDIA.iterdir()):
        pytest.skip("D's media is not committed")
    return sorted(p for p in MEDIA.iterdir() if p.is_file())


def test_no_shipped_file_is_a_nasa_file():
    nasa = set(NASA_FILES.values())
    for path in _files():
        digest = hashlib.sha256(path.read_bytes()).hexdigest()[:10]
        assert digest not in nasa, f"{path.name} is the NASA media's {next(k for k, v in NASA_FILES.items() if v == digest)}"


def test_no_file_name_is_a_nasa_name():
    for path in _files():
        assert not any(i in path.name for i in NASA_IDS), path.name
        assert not NASA_WORDS.search(path.name), path.name


def test_no_manifest_points_at_nasa_media_or_words():
    _files()
    for name in ("film.json", "shorts.json"):
        path = MEDIA / name
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        found = NASA_WORDS.search(text)
        assert not found, f"{name} mentions {found.group(0)!r}"
        for i in NASA_IDS:
            assert i not in text, f"{name} names the NASA Short {i}"
        for digest in NASA_FILES.values():
            assert digest not in text, f"{name} lists a NASA file's hash {digest}"


def test_every_shipped_file_is_one_the_manifests_list():
    """Nothing stray: a file no manifest names (a leftover, a scratch image) is not part of the footage."""
    files = {p.name for p in _files()}
    film = json.loads((MEDIA / "film.json").read_text(encoding="utf-8"))
    listed = {"film.json", "shorts.json"}
    for cam in film["cams"].values():
        listed |= {item["file"] for item in cam["packs"] + [cam["light"]] + cam["stills"]}
    shorts_file = MEDIA / "shorts.json"
    if shorts_file.is_file():
        for s in json.loads(shorts_file.read_text(encoding="utf-8"))["shorts"]:
            listed |= {s["file"], s["poster"]}
    assert files == listed, {"unlisted": sorted(files - listed), "missing": sorted(listed - files)}
