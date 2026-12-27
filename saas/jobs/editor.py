"""The clip editor API: read what a clip was made of, queue a re-render with an edit spec, list versions.

Clips are burned-in (captions, memes, sound are in the pixels and the mix), so an edit is a server-side
re-render (app.clipper.standalone.rerender_clip) from the bundle the engine keeps beside each clip:
`<clip>_manifest.json`, `<clip>_source.mp4` and `<clip>_assets/`. The spec format is the pipeline's
(app/clipper/editor.py `_SPEC_SHAPE`, documented in CONTRACT.md); here it is size- and shape-checked and
the engine validates it fully (a spec it can't apply fails the job with code `invalid_spec`, credits back).

* `GET /api/clips/{id}/edit` -> {clip_id, version, duration_s, spec, options, words, memes {in_clip,
  available, editable}, cutaways, beats, hook, layout, logo {available, url, in_clip, showing}, active_job_id,
  limits, transcript, aspect, formats, preview, caption_style}. Any format of a clip opens: each is the same edit
  in another frame, and the editing bundle lives with the first one made (`primary_id`).
* `GET /api/clips/{id}/edit/source`: the clean source excerpt the clip was cut from, for the preview.
* `GET /api/clips/{id}/memes/{meme_id}/file`: a library meme's picture (only ids the manifest lists, only
  files inside the clip's `<stem>_assets/`).
* `POST /api/clips/{id}/render {spec, formats?}` -> 202 the queued re-render job (kind "rerender") of the clip
  opened, with `formats`: one job per format of the clip, all from the same spec (every format, or the `formats`
  listed; a translated version is a format of the clip and re-renders in its own language, `languages.py` codes in
  each format's `language`). Each is billed as any re-render: the first SAAS_RERENDER_FREE_PER_CLIP re-renders of that clip file are
  included; after that each reserves SAAS_RERENDER_CREDIT_COST credits (released if it fails). All or none are
  queued. One re-render at a time per clip, and a save counts once against the per-account limit.
* `GET /api/clips/{id}/versions` and `GET /api/clips/{id}/versions/{n}/video`. The newest version is the
  clip's file; older ones stay until the clip's retention ends.
Every lookup is scoped to the caller (no IDOR).

The watermark is never the customer's to set: `watermark_text` is dropped from every posted and stored
spec, and the worker fills it from the customer's plan when it renders (`plan_watermark`).
"""
from __future__ import annotations

import json
import math
from datetime import timedelta
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.clipper import languages

from ..auth import compat
from ..auth.deps import require_user, require_verified_user
from ..auth.errors import ApiError, ApiRoute
from ..billing import catalog, ledger
from ..common import utcnow
from ..config import settings
from ..db import get_db
from ..models.core import User
from ..models.jobs import ACTIVE_STATUSES, BrandAsset, Clip, ClipVersion, Job
from . import service, storage

router = APIRouter(route_class=ApiRoute)

SPEC_KEYS = {"cut", "trim", "captions", "hook", "logo", "memes", "sfx", "music", "broll", "watermark_text"}
# Spec keys only the server sets. A posted or stored value is dropped, never passed on.
SERVER_SPEC_KEYS = frozenset({"watermark_text"})
MAX_SPEC_BYTES = 32 * 1024
MAX_ACTIVE_PER_USER = 3
# Mirrors app/clipper/editor.py (a test keeps them in step); the engine enforces the real ones.
SPEC_LIMITS = {"max_memes": 10, "max_caption_chars": 40, "max_hook_chars": 80, "max_watermark_chars": 40,
               "min_clip_s": 3.0, "meme_duration_s": [0.5, 4.0], "logo_scale": [0.06, 0.25],
               "music_volume_db": [-30.0, -6.0], "max_cut_s": 90.0, "cut_tolerance_s": 2.0, "end_hold_s": 0.45}
# A highlights chapter title (app.longform.highlights.check_spec).
HIGHLIGHT_TITLE_MAX = 80
# The frames a clip can be rendered in (app.clipper.canvas.ASPECTS, mirrored by service.ASPECTS).
ASPECTS = service.ASPECTS


# What a library meme's file may be served as (by suffix; anything else is not served).
_MEME_TYPES = {".gif": "image/gif", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".webp": "image/webp", ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime"}


class RenderIn(BaseModel):
    spec: dict
    formats: Optional[list[str]] = None


def customer_spec(spec: Any) -> dict:
    """`spec` without the server-only keys: what is stored, shown, and handed back to the engine."""
    if not isinstance(spec, dict):
        return {}
    return {k: v for k, v in spec.items() if k not in SERVER_SPEC_KEYS}


def plan_watermark(db: Session, user: User) -> str:
    """The watermark a render for this customer carries: the brand on the free tier, none once they pay.
    Fails closed: a plan that doesn't say keeps the watermark. Always a string, so the engine never falls
    back to the watermark the clip was first made with."""
    if not catalog.features_for(db, user).get("watermark", True):
        return ""
    return " ".join(str(settings.brand_name or "").split())[: SPEC_LIMITS["max_watermark_chars"]]


def logo_wanted(manifest: dict, spec: dict) -> bool:
    """Whether a re-render gets the brand-kit logo: only when the clip already had a logo or the spec turns
    one on, and never when the spec turns it off (a clip must not gain a logo just by being re-rendered)."""
    part = spec.get("logo")
    enabled = part.get("enabled") if isinstance(part, dict) else None
    if enabled is False:
        return False
    return bool(manifest.get("logo")) or enabled is True


def primary_of(db: Session, clip: Clip) -> Clip:
    """The clip whose editing bundle every format of it shares: itself, or the first frame made (`primary_id`)."""
    if not clip.primary_id:
        return clip
    first = (db.query(Clip).filter(Clip.id == clip.primary_id, Clip.user_id == clip.user_id,
                                   Clip.deleted_at.is_(None)).one_or_none())
    if first is None:
        raise ApiError(409, "not_editable", "This format can't be edited: the clip it was made from was deleted.")
    return first


def formats_of(db: Session, primary: Clip) -> list[Clip]:
    """Every format of a clip: the first one made, then its other frames tallest first (9:16, 1:1, 4:5, 16:9), then
    each translated version (a language of its own) likewise, language by language. All render from one edit."""
    others = (db.query(Clip).filter(Clip.primary_id == primary.id, Clip.user_id == primary.user_id,
                                    Clip.deleted_at.is_(None)).all())
    order = {aspect: n for n, aspect in enumerate(ASPECTS)}
    return [primary, *sorted(others, key=lambda c: ((c.language or "") != (primary.language or ""), c.language or "",
                                                    order.get(c.aspect or "9:16", len(order)), c.id))]


def _bundle(clip: Clip) -> tuple[Path, dict]:
    """The editing bundle of `clip` (the first format: see primary_of)."""
    path = storage.resolve(clip.manifest_path)
    if path is None or not path.is_file():
        raise ApiError(409, "not_editable", "This clip can't be edited (it was made before editing existed).")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ApiError(409, "not_editable", "This clip's edit data is unreadable.")
    if not isinstance(data, dict):
        raise ApiError(409, "not_editable", "This clip's edit data is unreadable.")
    return path, data


def _manifest(clip: Clip) -> dict:
    return _bundle(clip)[1]


def _assets_dir(manifest_path: Path) -> Path:
    name = manifest_path.name
    stem = name[: -len("_manifest.json")] if name.endswith("_manifest.json") else manifest_path.stem
    return manifest_path.parent / f"{stem}_assets"


def _meme_file(manifest_path: Path, manifest: dict, meme_id: str) -> Optional[tuple[Path, str]]:
    """(file, media type) of a library meme the manifest lists, confined to the clip's assets folder."""
    for m in manifest.get("memes_available") or []:
        if not isinstance(m, dict) or m.get("id") != meme_id or not isinstance(m.get("path"), str):
            continue
        p = (manifest_path.parent / m["path"]).resolve()
        media = _MEME_TYPES.get(p.suffix.lower())
        if media and storage.within(p, _assets_dir(manifest_path)) and p.is_file():
            return p, media
    return None


def _broll_file(manifest_path: Path, manifest: dict, n: int) -> Optional[Path]:
    """The stock window cutaway `n` of the clip's edit plays, confined to the clip's assets folder (an MP4)."""
    cutaways = (manifest.get("edit") or {}).get("cutaways") if isinstance(manifest.get("edit"), dict) else None
    if not isinstance(cutaways, list) or not 0 <= n < len(cutaways) or not isinstance(cutaways[n], dict):
        return None
    rel = (cutaways[n].get("clip") or {}).get("path")
    if not isinstance(rel, str):
        return None
    path = (manifest_path.parent / rel).resolve()
    ok = path.suffix.lower() == ".mp4" and storage.within(path, _assets_dir(manifest_path)) and path.is_file()
    return path if ok else None


def _preview_file(manifest_path: Path, manifest: dict) -> Optional[Path]:
    """The light copy of the excerpt the engine keeps for the preview (inside the clip's assets folder), or None."""
    rel = manifest.get("preview")
    if not isinstance(rel, str):
        return None
    path = (manifest_path.parent / rel).resolve()
    ok = path.suffix.lower() == ".mp4" and storage.within(path, _assets_dir(manifest_path)) and path.is_file()
    return path if ok else None


def broll_view(clip: Clip, manifest_path: Path, manifest: dict) -> list[dict]:
    """The clip's stock cutaways for the preview: each one's excerpt moment (`at`, so it follows its words through a
    cut, as the engine places it), how long it plays and where its window is served."""
    out = []
    edit = manifest.get("edit") if isinstance(manifest.get("edit"), dict) else {}
    for n, c in enumerate(edit.get("cutaways") or []):
        if not isinstance(c, dict) or _broll_file(manifest_path, manifest, n) is None:
            continue
        out.append({"at": _num(c.get("at")), "seconds": _num(c.get("seconds")),
                    "url": f"/api/clips/{clip.id}/edit/broll/{n}"})
    return out


def _active_rerender(db: Session, user_id: str, clip: Clip) -> Optional[Job]:
    return (db.query(Job).filter(Job.kind == "rerender", Job.clip_id == clip.id, Job.user_id == user_id,
                                 Job.status.in_(ACTIVE_STATUSES)).order_by(Job.created_at.desc()).first())


def _rerenders_used(db: Session, clip: Clip) -> int:
    return int(db.query(func.count(Job.id)).filter(Job.kind == "rerender", Job.clip_id == clip.id,
                                                   Job.user_id == clip.user_id,
                                                   Job.status.notin_(("failed", "canceled"))).scalar() or 0)


def _next_cost(db: Session, clip: Clip) -> int:
    """What this clip file's next re-render reserves: nothing while its free re-renders last, then the credit cost."""
    paid = _rerenders_used(db, clip) >= max(0, int(settings.rerender_free_per_clip))
    return max(0, int(settings.rerender_credit_cost)) if paid else 0


def _limits(db: Session, user: User, clip: Clip, rows: Optional[list[Clip]] = None) -> dict:
    used = _rerenders_used(db, clip)
    free = max(0, int(settings.rerender_free_per_clip))
    shown = {k: v for k, v in SPEC_LIMITS.items() if k != "max_watermark_chars"}  # not the customer's to set
    out = {**shown, "free_rerenders": free, "rerenders_used": used, "free_left": max(0, free - used),
           "credit_cost_after_free": int(settings.rerender_credit_cost), "balance": ledger.balance(db, user.id)}
    # A save renders every format of the clip, each billed as its own re-render.
    out["save_cost"] = sum(_next_cost(db, row) for row in (rows or [clip]))
    return out


def _public_meme(clip: Clip, manifest_path: Path, manifest: dict, m: dict) -> dict:
    out = {k: m.get(k) for k in ("id", "title", "provider", "mood") if k in m}
    if isinstance(out.get("provider"), str):
        out["provider"] = out["provider"].lower()  # the pipeline says "Custom"; the brand kit says "custom"
    found = _meme_file(manifest_path, manifest, m["id"])
    out["thumb_url"] = f"/api/clips/{clip.id}/memes/{quote(m['id'], safe='')}/file" if found else None
    out["media_type"] = found[1] if found else None
    return out


def _num(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _ranges(indices: list[int]) -> list[list[int]]:
    out: list[list[int]] = []
    for n in indices:
        if out and n == out[-1][1] + 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return out


def transcript_view(manifest: dict) -> Optional[dict]:
    """What the page edits by text: every word of the excerpt (a word's number is its place in `words`), its
    sentences, the words the clip plays now (`cut`, as ranges), and what the page needs to work out a new cut exactly
    as the engine will (app/clipper/editor.py timed_cut and cut_timeline). None for a clip with nothing to cut by: a
    visual clip, or one made before editing kept its transcript."""
    words = manifest.get("words") if isinstance(manifest.get("words"), list) else []
    edit = manifest.get("edit") if isinstance(manifest.get("edit"), dict) else None
    if not words or edit is None:
        return None
    try:
        segments = [[_num(a), _num(b)] for a, b in edit.get("segments") or []]
    except (TypeError, ValueError):
        return None
    speed = _num(edit.get("speed"), 1.0)
    speed = speed if speed > 0 else 1.0
    # Times exactly as the manifest has them: the page recomputes a cut from them and must land where the engine does.
    out = [{"text": str(w.get("text") or ""), "start_s": _num(w.get("start")), "end_s": _num(w.get("end")), "i": None}
           for w in words if isinstance(w, dict)]
    if len(out) != len(words):
        return None
    # A caption fix the clip already has names its word by caption number: say which transcript word that is.
    captions = [c for c in manifest.get("captions") or [] if isinstance(c, dict) and isinstance(c.get("i"), int)]
    if manifest.get("caption_words") == "edit":
        by_key = {(round(w["start_s"], 3), round(w["end_s"], 3)): n for n, w in enumerate(out)}
        edit_words = edit.get("words") or []
        for c in captions:
            if 0 <= c["i"] < len(edit_words) and isinstance(edit_words[c["i"]], dict):
                ew = edit_words[c["i"]]
                n = by_key.get((round(_num(ew.get("start")), 3), round(_num(ew.get("end")), 3)))
                if n is not None:
                    out[n]["i"] = c["i"]
    else:
        for c in captions:
            if 0 <= c["i"] < len(out):
                out[c["i"]]["i"] = c["i"]
    played = [n for n, w in enumerate(out)
              if any(a - 1e-3 <= (w["start_s"] + w["end_s"]) / 2 <= b + 1e-3 for a, b in segments)]
    first_out = sum(b - a for a, b in segments) / speed
    options = manifest.get("options") if isinstance(manifest.get("options"), dict) else {}
    signals = manifest.get("signals") if isinstance(manifest.get("signals"), dict) else {}
    last = max([w["end_s"] for w in out] + [b for _, b in segments] + [0.0])
    sentences = manifest.get("sentences")
    return {
        "words": out,
        "sentences": sentences if isinstance(sentences, list) else None,
        "cut": _ranges(played),
        "segments": segments,
        "speed": speed,
        "timed": bool(manifest.get("timed")),
        "gap_s": _num(manifest.get("edit_gap_s"), 0.12) or 0.12,
        "excerpt_s": max(_num(signals.get("duration")), last + 0.1),
        # What the clip shows after its last word (the held ending, a sting): kept while the cut ends there.
        "extra_s": max(0.0, _num(manifest.get("duration_s")) - first_out),
        "max_s": round(max(first_out, min(SPEC_LIMITS["max_cut_s"], _num(options.get("max_clip_seconds"), 60.0)
                                          or 60.0)), 3),
    }


def current_edit(db: Session, rows: list[Clip]) -> dict:
    """The edit a clip's formats share: the spec of the format rendered most recently. Formats can part when one
    render of a save fails; the newest render is what the customer last asked for, so the others catch up to it (and a
    retry never takes a format back to an older edit)."""
    when = {}
    for row in rows:
        made = (db.query(ClipVersion.created_at).filter(ClipVersion.clip_id == row.id,
                                                        ClipVersion.version == int(row.version or 1)).scalar())
        when[row.id] = made
    newest = max(rows, key=lambda r: (when[r.id] is not None, when[r.id] or utcnow(), r is rows[0]))
    return customer_spec(newest.spec)


def _format_view(db: Session, row: Clip, spec: dict, opened: Clip) -> dict:
    active = _active_rerender(db, row.user_id, row)
    last = (db.query(Job.status, Job.error_message).filter(Job.kind == "rerender", Job.clip_id == row.id,
                                                          Job.user_id == row.user_id)
            .order_by(Job.created_at.desc()).first())
    return {"aspect": row.aspect or "9:16", "language": row.language or "", "language_name": languages.label(row.language),
            "clip_id": row.id, "version": int(row.version or 1),
            "opened": row.id == opened.id, "video_url": f"/api/clips/{row.id}/video",
            "download_url": f"/api/clips/{row.id}/download", "thumbnail_url": f"/api/clips/{row.id}/thumbnail",
            "active_job_id": active.id if active else None,
            # Rendered from the edit the formats share now (current_edit); `last_failed` says when a render failed.
            "in_step": customer_spec(row.spec) == spec,
            "last_failed": bool(last and last[0] == "failed" and not active),
            "cost": _next_cost(db, row)}


def highlights_view(db: Session, user: User, clip: Clip, manifest: dict) -> dict:
    """A highlights video's chapter editor: every chapter it was first made with (what `spec.chapters` lists, in
    order), the edit it has now, and the re-render's cost, as the Shorts editor gets them."""
    active = _active_rerender(db, user.id, clip)
    chapters = [{k: c.get(k) for k in ("title", "start_s", "end_s", "source_title", "source_url", "source_start_s",
                                       "source_end_s")}
                for c in manifest.get("chapters") or [] if isinstance(c, dict)]
    return {"clip_id": clip.id, "kind": "highlights", "version": clip.version,
            "duration_s": clip.duration_s, "spec": customer_spec(clip.spec), "chapters": chapters,
            "current": list(clip.chapters or []), "active_job_id": active.id if active else None,
            "limits": {**_limits(db, user, clip), "max_title_chars": HIGHLIGHT_TITLE_MAX},
            "aspect": clip.aspect or "16:9", "formats": [_format_view(db, clip, customer_spec(clip.spec), clip)]}


def _check_chapters(spec: dict, manifest: dict) -> None:
    """The shape of a chapter edit (app.longform.highlights.check_spec is the engine's full check)."""
    have = manifest.get("chapters") if isinstance(manifest.get("chapters"), list) else []
    asked = spec.get("chapters")
    if set(spec) - {"chapters"} or not isinstance(asked, list) or len(asked) != len(have):
        raise ApiError(400, "invalid_spec", f"A highlights edit is {{\"chapters\": [...]}}, one entry for each of its "
                                            f"{len(have)} chapters, in order.")
    for i, part in enumerate(asked, 1):
        title = part.get("title") if isinstance(part, dict) else None
        if not isinstance(part, dict) or not isinstance(part.get("keep", True), bool) or (
                title is not None and (not isinstance(title, str) or not 1 <= len(title.strip()) <= HIGHLIGHT_TITLE_MAX)):
            raise ApiError(400, "invalid_spec", f"Chapter {i} needs keep (true or false) and a title of 1 to "
                                                f"{HIGHLIGHT_TITLE_MAX} characters.")
    if not any(part.get("keep", True) for part in asked):
        raise ApiError(400, "invalid_spec", "Keep at least one chapter.")


def edit_view(db: Session, user: User, clip: Clip) -> dict:
    primary = primary_of(db, clip)
    manifest_path, manifest = _bundle(primary)
    if manifest.get("kind") == "highlights":
        return highlights_view(db, user, primary, manifest)
    rows = formats_of(db, primary)
    brand_memes = (db.query(BrandAsset).filter(BrandAsset.user_id == user.id, BrandAsset.kind == "meme",
                                               BrandAsset.deleted_at.is_(None), BrandAsset.meme_key.is_not(None))
                   .order_by(BrandAsset.created_at.desc()).all())
    logo = (db.query(BrandAsset.id).filter(BrandAsset.user_id == user.id, BrandAsset.kind == "logo",
                                           BrandAsset.deleted_at.is_(None)).first())
    available = [_public_meme(primary, manifest_path, manifest, m) for m in manifest.get("memes_available") or []
                 if isinstance(m, dict) and isinstance(m.get("id"), str)]
    seen = {m["id"] for m in available}
    # The engine copies the customer's own memes into the bundle too, so one id can come from both places.
    available += [{"id": a.meme_key, "title": a.original_name, "provider": "custom", "media_type": a.media_type,
                   "url": f"/api/brand/memes/{a.id}/file"} for a in brand_memes if a.meme_key not in seen]
    # One edit for every format: the one rendered last (current_edit).
    spec = current_edit(db, rows)
    in_clip = bool(manifest.get("logo"))
    logo_part = spec.get("logo") if isinstance(spec.get("logo"), dict) else {}
    showing = logo_part["enabled"] if isinstance(logo_part.get("enabled"), bool) else in_clip
    active = _active_rerender(db, user.id, clip) or next(
        (job for row in rows if (job := _active_rerender(db, user.id, row)) is not None), None)
    options = manifest.get("options") if isinstance(manifest.get("options"), dict) else {}
    style = options.get("caption_style")
    excerpt = storage.resolve(primary.source_path)
    return {
        "clip_id": clip.id,
        "version": clip.version,
        "duration_s": manifest.get("duration_s", primary.duration_s),
        "spec": spec,
        "options": options,
        "words": manifest.get("captions") or [],
        "memes": {"in_clip": manifest.get("memes") or [], "available": available,
                  "editable": manifest.get("edit") is not None},
        "cutaways": manifest.get("cutaways") or [],
        "beats": manifest.get("beats") or [],
        "hook": (manifest.get("moment") or {}).get("hook", ""),
        "layout": manifest.get("layout"),
        "language": manifest.get("language") or "",
        "language_name": languages.label(manifest.get("language")),
        # which caption-look stills show this clip's script (app/clipper/languages.py)
        "caption_preview": languages.caption_preview(manifest.get("language")),
        "logo": {"available": bool(logo or in_clip), "url": "/api/brand/logo/file" if logo else None,
                 "in_clip": in_clip, "showing": bool(showing)},
        "active_job_id": active.id if active else None,
        "limits": _limits(db, user, clip, rows),
        "transcript": transcript_view(manifest),
        "aspect": clip.aspect or "9:16",
        "formats": [_format_view(db, row, spec, clip) for row in rows],
        "caption_style": style if style in service.CAPTION_STYLES else "bold",
        "caption_styles": list(service.CAPTION_STYLES),
        # The clean source the clip was cut from (no captions, no graphics), so the page can preview any edit.
        "preview": {"url": f"/api/clips/{clip.id}/edit/source" if excerpt is not None and excerpt.is_file() else None,
                    "burned_in": bool(manifest.get("burned_in")), "broll": broll_view(clip, manifest_path, manifest)},
    }


def _check_spec(spec: Any) -> dict:
    if not isinstance(spec, dict):
        raise ApiError(400, "invalid_spec", "The edit must be an object.")
    unknown = sorted(set(spec) - SPEC_KEYS - {"chapters"})  # chapters: a highlights video's (_check_chapters)
    if unknown:
        raise ApiError(400, "invalid_spec", f"Unknown edit field: {unknown[0]}.", allowed=sorted(SPEC_KEYS))
    if len(json.dumps(spec)) > MAX_SPEC_BYTES:
        raise ApiError(413, "spec_too_large", "That edit is too large.")
    return spec


def _save_groups(db: Session, user_id: str) -> set[str]:
    """The edits rendering for this account now: one per save, however many formats it renders."""
    active = (db.query(Job.clip_id, Job.options).filter(Job.kind == "rerender", Job.user_id == user_id,
                                                        Job.status.in_(ACTIVE_STATUSES)).all())
    return {str((opts or {}).get("group") or clip_id) for clip_id, opts in active}


def queue_rerenders(db: Session, user: User, clip: Clip, spec: Any, *, via: str = "web",
                    formats: Optional[list[str]] = None) -> list[tuple[Clip, Job]]:
    """Queue one re-render per format of `clip` (each format, or those in `formats`), all from the same spec, in one
    transaction: every one is queued or none is. Each is billed as its own re-render (saas.jobs.editor docstring)."""
    spec = customer_spec(_check_spec(spec))
    primary = primary_of(db, clip)
    manifest = _bundle(primary)[1]
    if manifest.get("kind") == "highlights":
        _check_chapters(spec, manifest)
    elif "chapters" in spec:
        raise ApiError(400, "invalid_spec", "Unknown edit field: chapters.", allowed=sorted(SPEC_KEYS))
    rows = formats_of(db, primary)
    if formats is not None:
        if not isinstance(formats, list) or not formats or any(f not in ASPECTS for f in formats):
            raise ApiError(400, "invalid_formats", f"formats must list some of {', '.join(ASPECTS)}.")
        rows = [row for row in rows if (row.aspect or "9:16") in formats]
        if not rows:
            raise ApiError(400, "invalid_formats", "This clip has none of those formats.")
    if "logo" in spec and not isinstance(spec["logo"], dict):
        raise ApiError(400, "invalid_spec", "logo must be an object.")
    part = spec.get("logo") or {}
    if not manifest.get("logo") and part.get("enabled") is None and {"position", "scale"} & set(part):
        raise ApiError(400, "invalid_spec", "This clip has no logo. Set logo.enabled to true to add one.")
    if logo_wanted(manifest, spec) and not manifest.get("logo") and not (
            db.query(BrandAsset.id).filter(BrandAsset.user_id == user.id, BrandAsset.kind == "logo",
                                           BrandAsset.deleted_at.is_(None)).first()):
        raise ApiError(400, "invalid_spec", "This clip has no logo to show. Add one to your brand kit first.")
    if "cut" in spec and transcript_view(manifest) is None:
        raise ApiError(400, "invalid_spec", "This clip has no transcript to cut by.")
    source = storage.resolve(primary.source_path)
    if source is None or not source.is_file():
        raise ApiError(409, "not_editable", "This clip's source excerpt is gone, so it can't be re-rendered.")
    if user.status != "active":
        raise ApiError(403, "account_unavailable", "This account can't start jobs.")
    if user.email_verified_at is None:
        raise ApiError(403, "email_unverified", "Confirm your email address first.")
    if user.billing_hold:
        raise ApiError(403, "billing_hold", f"Your account has a billing hold. Contact {settings.support_email}.")
    every = formats_of(db, primary)
    if db.query(Job.id).filter(Job.kind == "rerender", Job.clip_id.in_([row.id for row in every]),
                               Job.user_id == user.id, Job.status.in_(ACTIVE_STATUSES)).first():
        raise ApiError(409, "rerender_in_progress", "This clip is already being re-rendered. Wait for it to finish.")
    if len(_save_groups(db, user.id)) >= MAX_ACTIVE_PER_USER:
        raise ApiError(429, "too_many_rerenders", "You have several edits rendering already. Wait for one to finish.")
    feats = catalog.features_for(db, user)
    queued: list[tuple[Clip, Job]] = []
    now = utcnow()
    try:
        for n, row in enumerate(rows):
            cost = _next_cost(db, row)
            # Created a microsecond apart, so the worker renders them in order: the format opened in the editor's frame
            # set first (the first one made), then the others.
            job = Job(user_id=user.id, kind="rerender", clip_id=row.id, rerender_claim=primary.id if n == 0 else None,
                      status="queued", stage="queued", progress=0.0,
                      created_at=now + timedelta(microseconds=n),
                      source_kind="clip", source_title=row.title, source_duration_s=row.duration_s,
                      options={"spec": spec, "group": primary.id, "aspect": row.aspect or "9:16"},
                      priority=int(feats.get("priority", 0)) + 1, watermark=bool(feats.get("watermark", True)), via=via,
                      credits_reserved=cost, funding="credits" if cost else "included")
            db.add(job)
            db.flush()
            queued.append((row, job))
        total = sum(job.credits_reserved for _, job in queued)
        for _, job in queued:
            if not job.credits_reserved:
                continue
            try:
                ledger.reserve(db, user.id, job.id, job.credits_reserved)
            except ledger.InsufficientCredits as exc:
                db.rollback()
                have = ledger.balance(db, user.id)
                paid = sum(1 for _, j in queued if j.credits_reserved)
                what = "another one costs" if len(queued) == 1 else f"rendering {plural(paid, 'format')} costs"
                raise ApiError(402, "insufficient_credits",
                               f"Your free edits for this clip are used up; {what} {total} credit(s) and you have "
                               f"{have}.", needed=total, balance=have) from None
        # #184: the cap pre-check races between different clips; recount inside the transaction before committing.
        # On Postgres READ COMMITTED a concurrent uncommitted row stays invisible until commit, same gap as job
        # creation's post-insert recount; shortcut: needs the deferred per-user row lock (B-M3) when Postgres lands.
        if len(_save_groups(db, user.id)) > MAX_ACTIVE_PER_USER:
            db.rollback()
            raise ApiError(429, "too_many_rerenders", "You have several edits rendering already. Wait for one to finish.")
        db.commit()
    except IntegrityError:
        # #65: a racing save inserted its active re-render first (uq_jobs_active_rerender); roll back before reserving.
        db.rollback()
        raise ApiError(409, "rerender_in_progress", "This clip is already being re-rendered. Wait for it to finish.") from None
    return queued


def plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def queue_rerender(db: Session, user: User, clip: Clip, spec: Any, *, via: str = "web",
                   formats: Optional[list[str]] = None) -> Job:
    """`queue_rerenders`, answering with the job of the clip asked about (or the first queued)."""
    queued = queue_rerenders(db, user, clip, spec, via=via, formats=formats)
    return next((job for row, job in queued if row.id == clip.id), queued[0][1])


def versions(db: Session, user_id: str, clip: Clip) -> list[dict]:
    rows = (db.query(ClipVersion).filter(ClipVersion.clip_id == clip.id, ClipVersion.user_id == user_id,
                                         ClipVersion.deleted_at.is_(None)).order_by(ClipVersion.version.desc()).all())
    return [{"version": v.version, "current": v.version == clip.version, "created_at": v.created_at.isoformat(),
             "duration_s": v.duration_s, "size_bytes": v.size_bytes, "spec": customer_spec(v.spec),
             "credits_charged": v.credits_charged, "job_id": v.job_id,
             "video_url": f"/api/clips/{clip.id}/versions/{v.version}/video"} for v in rows]


def purge_clip_files(clip: Clip, db: Session) -> None:
    """A clip's every version, its manifest, source excerpt and assets folder (retention / delete)."""
    for v in db.query(ClipVersion).filter(ClipVersion.clip_id == clip.id, ClipVersion.deleted_at.is_(None)).all():
        storage.remove_file(v.path)
        storage.remove_file(v.thumbnail_path)
        v.deleted_at = utcnow()
    storage.remove_file(clip.source_path)
    manifest = storage.resolve(clip.manifest_path)
    if manifest is not None:
        if manifest.name.endswith("_manifest.json"):
            storage.remove_tree(manifest.with_name(manifest.name[: -len("_manifest.json")] + "_assets"))
        storage.remove_file(clip.manifest_path)


# ---- routes ---------------------------------------------------------------------------------------

@router.get("/api/clips/{clip_id}/edit")
def get_edit(clip_id: str, user: User = Depends(require_user), db: Session = Depends(get_db)):
    return edit_view(db, user, service.get_clip(db, user.id, clip_id))


@router.post("/api/clips/{clip_id}/render", status_code=202)
def render_edit(clip_id: str, body: RenderIn, request: Request, user: User = Depends(require_verified_user),
                db: Session = Depends(get_db)):
    compat.rate_limit(request, "rerender", 30, 3600, key=f"user:{user.id}")
    clip = service.get_clip(db, user.id, clip_id)
    queued = queue_rerenders(db, user, clip, body.spec, formats=body.formats)
    job = next((job for row, job in queued if row.id == clip.id), queued[0][1])
    out = service.job_view(db, job, include_clips=False)
    out["formats"] = [{"aspect": row.aspect or "9:16", "language": row.language or "", "clip_id": row.id,
                       "job_id": j.id, "funding": j.funding, "credits_reserved": j.credits_reserved}
                      for row, j in queued]
    return out


@router.get("/api/clips/{clip_id}/edit/source")
def edit_source(clip_id: str, user: User = Depends(require_user), db: Session = Depends(get_db)):
    """The clean excerpt the clip (any format of it) was cut from: what the editor's preview plays. Its light copy when
    the bundle has one (same timing, a keyframe every half second), else the excerpt itself."""
    primary = primary_of(db, service.get_clip(db, user.id, clip_id))
    try:
        manifest_path, manifest = _bundle(primary)
        light = _preview_file(manifest_path, manifest)
    except ApiError:
        light = None
    path = light or storage.resolve(primary.source_path)
    if path is None or not path.is_file():
        raise ApiError(404, "not_found", "This clip's source excerpt is gone.")
    return FileResponse(path, media_type="video/mp4", headers={"Cache-Control": "private, max-age=3600"})


@router.get("/api/clips/{clip_id}/edit/broll/{n}")
def edit_broll(clip_id: str, n: int, user: User = Depends(require_user), db: Session = Depends(get_db)):
    """A stock cutaway's window, for the preview (only the clip's own, only from its assets folder)."""
    manifest_path, manifest = _bundle(primary_of(db, service.get_clip(db, user.id, clip_id)))
    path = _broll_file(manifest_path, manifest, n)
    if path is None:
        raise ApiError(404, "not_found", "That cutaway isn't in this clip.")
    return FileResponse(path, media_type="video/mp4", headers={"Cache-Control": "private, max-age=3600"})


@router.get("/api/clips/{clip_id}/memes/{meme_id}/file")
def meme_file(clip_id: str, meme_id: str, user: User = Depends(require_user), db: Session = Depends(get_db)):
    clip = primary_of(db, service.get_clip(db, user.id, clip_id))
    manifest_path, manifest = _bundle(clip)
    found = _meme_file(manifest_path, manifest, meme_id)
    if found is None:
        raise ApiError(404, "not_found", "That meme isn't in this clip's library.")
    path, media = found
    return FileResponse(path, media_type=media, headers={"Cache-Control": "private, max-age=3600"})


@router.get("/api/clips/{clip_id}/versions")
def get_versions(clip_id: str, user: User = Depends(require_user), db: Session = Depends(get_db)):
    clip = service.get_clip(db, user.id, clip_id)
    return {"clip_id": clip.id, "current": clip.version, "versions": versions(db, user.id, clip)}


@router.get("/api/clips/{clip_id}/versions/{version}/video")
def version_video(clip_id: str, version: int, user: User = Depends(require_user), db: Session = Depends(get_db)):
    clip = service.get_clip(db, user.id, clip_id)
    row: Optional[ClipVersion] = (db.query(ClipVersion)
                                  .filter(ClipVersion.clip_id == clip.id, ClipVersion.user_id == user.id,
                                          ClipVersion.version == version, ClipVersion.deleted_at.is_(None))
                                  .one_or_none())
    path = storage.resolve(row.path) if row else None
    if path is None or not path.is_file():
        raise ApiError(404, "not_found", "That version doesn't exist.")
    return FileResponse(path, media_type="video/mp4", headers={"Cache-Control": "private, max-age=3600"})
