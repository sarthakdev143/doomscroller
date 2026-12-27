"""Publish-ready packages: everything a customer needs to post one clip by hand.

We never post on a customer's behalf. Each finished clip gets:
* JSON (`GET /api/clips/{id}/package`): title, description, hashtags, per-platform copy already cut
  to each platform's limits (YouTube Shorts, Instagram Reels, TikTok), file links and suggested
  posting times in the customer's time zone (schedule.py, rules-v1).
* a zip (`GET /api/clips/{id}/package.zip`): the MP4, the thumbnail, package.json and one ready-to-paste
  text file per platform plus a README with the posting times.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import zipfile
from pathlib import Path
from typing import Optional

from app.clipper import languages

from ..config import settings
from ..models.jobs import Clip
from . import schedule, storage

YT_TITLE_MAX = 100
YT_DESC_MAX = 5000
YT_TAGS_MAX_CHARS = 500
IG_CAPTION_MAX = 2200
IG_HASHTAGS_MAX = 30
TT_CAPTION_MAX = 2200
TT_HASHTAGS_MAX = 8


def _hashtags(clip: Clip) -> list[str]:
    tags = []
    for t in clip.hashtags or []:
        t = languages.hashtag(t)
        if t and f"#{t}" not in tags:
            tags.append(f"#{t}")
    return tags


def _cut(text: str, limit: int) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def platform_copy(clip: Clip) -> dict:
    title = (clip.title or "").strip() or "New clip"
    desc = (clip.description or "").strip()
    tags = _hashtags(clip)
    yt_tags = [t for t in tags if t.lower() != "#shorts"]
    yt_line = " ".join(["#Shorts"] + yt_tags[:4])
    keywords, used = [], 0
    for t in yt_tags:
        word = t[1:]
        if used + len(word) + 1 > YT_TAGS_MAX_CHARS or len(keywords) >= 15:
            break
        keywords.append(word)
        used += len(word) + 1
    ig_tags = " ".join(tags[:IG_HASHTAGS_MAX])
    tt_tags = " ".join(tags[:TT_HASHTAGS_MAX])
    return {
        "youtube_shorts": {"title": _cut(title, YT_TITLE_MAX),
                           "description": _cut(f"{desc}\n\n{yt_line}".strip(), YT_DESC_MAX),
                           "tags": keywords},
        "instagram_reels": {"caption": _cut(f"{title}\n\n{desc}\n\n{ig_tags}".strip(), IG_CAPTION_MAX)},
        "tiktok": {"caption": _cut(f"{title} {tt_tags}".strip(), TT_CAPTION_MAX)},
    }


def _stamp(seconds: float) -> str:
    sec = max(0, int(round(float(seconds or 0))))
    h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def highlights_copy(clip: Clip) -> dict:
    """A highlights video's YouTube copy: the description, then its chapters as timestamps (the first at 0:00, which
    YouTube needs to show them), then every source it draws on, then the hashtags."""
    tags = [t for t in _hashtags(clip) if t.lower() != "#shorts"]
    chapters = [c for c in clip.chapters or [] if isinstance(c, dict)]
    lines = [f"{_stamp(0 if i == 0 else c.get('start_s'))} {c.get('title') or 'Chapter'}" for i, c in enumerate(chapters)]
    sources, seen = [], set()
    for c in chapters:
        key = c.get("source_url") or c.get("source_title")
        if key and key not in seen:
            seen.add(key)
            sources.append(" ".join(p for p in (c.get("source_title"), c.get("source_url")) if p))
    parts = [(clip.description or "").strip(), "Chapters\n" + "\n".join(lines) if lines else "",
             "Clips from\n" + "\n".join(sources) if sources else "", " ".join(tags[:3])]
    keywords, used = [], 0
    for t in tags:
        if used + len(t) > YT_TAGS_MAX_CHARS or len(keywords) >= 15:
            break
        keywords.append(t[1:])
        used += len(t)
    return {"youtube": {"title": _cut((clip.title or "").strip() or "Highlights", YT_TITLE_MAX),
                        "description": _cut("\n\n".join(p for p in parts if p), YT_DESC_MAX), "tags": keywords}}


def _links(clip: Clip, signed: bool) -> dict:
    thumb = storage.resolve(clip.thumbnail_path)
    has_thumb = thumb is not None and thumb.is_file()
    if signed:
        video, exp = storage.signed_file_url(clip.id, "video")
        links = {"video_url": video, "download_url": storage.signed_file_url(clip.id, "download")[0]}
        if has_thumb:
            links["thumbnail_url"] = storage.signed_file_url(clip.id, "thumbnail")[0]
        links.update({"zip_url": storage.signed_file_url(clip.id, "package")[0], "links_expire_at": exp})
        return links
    links = {"video_url": f"/api/clips/{clip.id}/video", "download_url": f"/api/clips/{clip.id}/download"}
    if has_thumb:
        links["thumbnail_url"] = f"/api/clips/{clip.id}/thumbnail"
    links["zip_url"] = f"/api/clips/{clip.id}/package.zip"
    return links


_FRAMES = {"9:16": "1080x1920 MP4 (9:16)", "1:1": "1080x1080 MP4 (1:1)", "4:5": "1080x1350 MP4 (4:5)",
           "16:9": "1920x1080 MP4 (16:9)"}


def _format(clip: Clip) -> str:
    return _FRAMES.get(clip.aspect or "9:16", _FRAMES["9:16"])


def build(clip: Clip, tz: Optional[str], *, signed: bool = False) -> dict:
    copy = platform_copy(clip) if clip.chapters is None else highlights_copy(clip)
    times = schedule.suggest(tz, offset=max(0, int(clip.idx or 0)))
    platforms = {}
    for name, body in copy.items():
        # A highlights video is a regular YouTube upload; rules-v1 has one YouTube table, the Shorts one.
        rules = times["platforms"]["youtube_shorts" if name == "youtube" else name]
        platforms[name] = {**body, "label": "YouTube" if name == "youtube" else rules["label"],
                           "suggested_times": rules["times"]}
    return {"clip_id": clip.id, "job_id": clip.job_id, "title": clip.title, "description": clip.description,
            "hashtags": _hashtags(clip), "duration_s": clip.duration_s, "format": _format(clip),
            # The copy's language (a translated version's own): what YouTube's defaultLanguage is set to.
            "language": clip.language or "", "language_name": languages.label(clip.language),
            "timezone": times["timezone"], "schedule_model": times["model"], "schedule_note": times["note"],
            "platforms": platforms, "files": _links(clip, signed),
            "posting": _posting_line()}


def _posting_line() -> str:
    from ..publish import service as publish_service

    if publish_service.public_platforms():
        return "Post it from the clip's page, or download the MP4 and paste the copy for each platform."
    return "We don't post for you: download the MP4 and paste the copy for each platform."


def _safe_stem(clip: Clip) -> str:
    stem = re.sub(r"[^A-Za-z0-9 _-]+", "", clip.title or "").strip().replace(" ", "_")[:60]
    return stem or f"clip_{clip.idx + 1}"


def build_zip(clip: Clip, tz: Optional[str]) -> Path:
    """Write the package zip to a temp file and return its path (the caller deletes it)."""
    video = storage.resolve(clip.path)
    if video is None or not video.is_file() or video.stat().st_size <= 0:
        raise FileNotFoundError(clip.id)
    thumb = storage.resolve(clip.thumbnail_path)
    pkg = build(clip, tz)
    stem = _safe_stem(clip)
    fd, name = tempfile.mkstemp(prefix="pkg_", suffix=".zip", dir=str(storage.tmp_dir()))
    os.close(fd)
    path = Path(name)
    lines = [f"{settings.brand_name} publish package", "", f"Clip: {clip.title}", f"Time zone: {pkg['timezone']}",
             "", "Suggested posting times (rules-v1):"]
    for p in pkg["platforms"].values():
        lines.append(f"  {p['label']}: " + "; ".join(t["local"] for t in p["suggested_times"]))
    lines += ["", pkg["schedule_note"], "", pkg["posting"]]
    with zipfile.ZipFile(path, "w") as z:
        z.write(video, f"{stem}.mp4", compress_type=zipfile.ZIP_STORED)  # already compressed
        if thumb is not None and thumb.is_file():
            z.write(thumb, f"{stem}_thumbnail.jpg", compress_type=zipfile.ZIP_STORED)
        z.writestr("package.json", json.dumps(pkg, indent=2, ensure_ascii=False), compress_type=zipfile.ZIP_DEFLATED)
        for name, p in pkg["platforms"].items():
            text = (f"TITLE\n{p['title']}\n\nDESCRIPTION\n{p['description']}\n\nTAGS\n{', '.join(p['tags'])}\n"
                    if "title" in p else p["caption"] + "\n")
            z.writestr(f"{name}.txt", text, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("README.txt", "\n".join(lines) + "\n", compress_type=zipfile.ZIP_DEFLATED)
    return path


def zip_name(clip: Clip) -> str:
    return f"{_safe_stem(clip)}_package.zip"
