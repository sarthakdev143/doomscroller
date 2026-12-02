"""Job and clip logic shared by the web API, the public API v1 and the MCP server.

Every query takes the caller's user id and filters on it, so an id from another account is simply
"not found" (no IDOR, no existence oracle).

How many Shorts: `clips` is a number or "auto" (as many as the video holds). There is no plan cap; the video's
length and its strong moments decide, and the only limit is the abuse guard `clip_ceiling` (one Short per
SAAS_SECONDS_PER_SHORT_GUARD seconds of source). Credits: the job reserves what it needs to start (one Short at
its longest, `job_quote`'s `credits`) inside the same transaction as the job row; the worker tops the hold up before
each further Short (saas.jobs.budget) and settles on the real output, or releases it all.
"""
from __future__ import annotations

import logging
import math
import re
from datetime import timedelta
from typing import Annotated, Literal, Optional, Union

from pydantic import BaseModel, BeforeValidator, Field, ValidationError, field_validator, model_validator
from sqlalchemy import func, or_, update
from sqlalchemy.orm import Session

from app.clipper import languages

from ..auth.errors import ApiError
from ..billing import catalog, ledger
from ..common import utcnow
from ..config import settings
from ..models.core import User
from ..models.jobs import ACTIVE_STATUSES, AI_WAIT_STAGE, FINAL_STATUSES, Clip, Job, Upload
from . import probe, ssrf, storage

log = logging.getLogger("saas.jobs")

PROMPT_MAX_CHARS = 200
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f]")
ASPECTS = ("9:16", "1:1", "4:5", "16:9")


# The engine's caption looks (app/clipper/caption_styles.py). Mirrored, not imported, so this module loads without
# the engine; tests/saas/test_caption_style_option.py keeps the two in step.
CAPTION_STYLES = ("bold", "minimal", "karaoke", "pop", "boxed", "twotone")
CaptionStyleName = Literal["bold", "minimal", "karaoke", "pop", "boxed", "twotone"]
# The spoken language: "auto" (detected), or one the engine captions (app/clipper/languages.py, stdlib only).
LanguageCode = Literal[("auto", *languages.CODES)]
CaptionLanguageCode = Literal[languages.CODES]
# More caption languages a job may add to the speech's own (app/clipper/translate.py MAX_EXTRA; that module loads the
# engine, so the number is mirrored and tests/saas/test_translated_captions.py keeps the two in step).
MAX_CAPTION_LANGUAGES = 3


def clip_count(value):
    """`clips` as the API takes it: a whole number of Shorts (1 or more), or "auto". Raises ValueError otherwise."""
    if isinstance(value, str) and value.strip().lower() == "auto":
        return "auto"
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError('must be a whole number of Shorts or "auto"')
    if value < 1:
        raise ValueError("must be at least 1")
    return value


# How many Shorts: a number, or "auto" for as many as the video holds. No upper limit: clip_ceiling bounds it by
# the video's length (the abuse guard), and the moments worth posting decide the rest.
ClipCount = Annotated[Union[Literal["auto"], Annotated[int, Field(ge=1)]], BeforeValidator(clip_count)]


class JobOptions(BaseModel):
    model_config = {"extra": "forbid"}

    clips: ClipCount = 3
    language: LanguageCode = "auto"
    layout: Literal["framed", "fill"] = "framed"
    captions: bool = True
    caption_style: CaptionStyleName = "bold"
    broll: bool = True
    memes: bool = True
    sfx: bool = True
    music: bool = False
    max_clip_seconds: int = Field(default=60, ge=15, le=90)
    logo: bool = True  # use the brand-kit logo, if one is uploaded
    custom_memes: bool = True  # offer the brand-kit memes before the library ones
    # What the clips should be about ("the part about pricing", "funny moments"): the engine searches for it and
    # returns only what matches. None for our best picks.
    prompt: Optional[str] = Field(default=None, max_length=PROMPT_MAX_CHARS)
    # The frames to render each clip in, first one first: "9:16" (Shorts, Reels, TikTok), "1:1", "4:5", "16:9".
    # One value or a list; stored as a list.
    aspect: list[Literal["9:16", "1:1", "4:5", "16:9"]] = Field(default_factory=lambda: ["9:16"],
                                                                min_length=1, max_length=4)
    # Each Short again with its captions, hook and metadata translated into these registry languages, in every frame
    # (the speech's own language is the Short itself). Free, like extra frames: never billed or counted as Shorts.
    caption_languages: list[CaptionLanguageCode] = Field(default_factory=list, max_length=MAX_CAPTION_LANGUAGES)
    # What the job makes: Shorts, or one long highlights video (docs/saas/highlights.md) of `minutes` (3, 5 or 10,
    # default 5; only for highlights). A highlights video has no captions, so no caption_languages either.
    output: Literal["shorts", "highlights"] = "shorts"
    minutes: Optional[Literal[3, 5, 10]] = None

    @field_validator("caption_languages", mode="before")
    @classmethod
    def _language_list(cls, value):
        items = [value] if isinstance(value, str) else value
        if not isinstance(items, (list, tuple)):
            raise ValueError("must be a list of language codes")
        return list(dict.fromkeys(str(v).strip().lower() for v in items))

    @model_validator(mode="after")
    def _highlights_minutes(self):
        if self.output == "highlights":
            if self.caption_languages:
                raise ValueError('caption_languages is for Shorts only: a highlights video has no captions')
            self.minutes = self.minutes or 5
        elif self.minutes is not None:
            raise ValueError('minutes is for output "highlights" only')
        return self

    @field_validator("prompt", mode="before")
    @classmethod
    def _plain_prompt(cls, value):
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("must be text")
        text = re.sub(r"\s+", " ", _CONTROL_CHARS.sub(" ", value)).strip()
        return text or None

    @field_validator("aspect", mode="before")
    @classmethod
    def _aspect_list(cls, value):
        items = [value] if isinstance(value, str) else value
        if not isinstance(items, (list, tuple)):
            raise ValueError('must be "9:16", "1:1", "4:5" or "16:9", or a list of them')
        listed = list(dict.fromkeys(str(v).strip() for v in items))
        # 9:16, when asked for, is the clip itself (the one the editor opens), as app.clipper.canvas.aspects orders.
        return sorted(listed, key=lambda a: a != "9:16")


def parse_options(raw: Optional[dict]) -> JobOptions:
    try:
        return JobOptions(**(raw or {}))
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {}
        field = ".".join(str(p) for p in first.get("loc", ())) or "options"
        raise ApiError(400, "invalid_options", f"Invalid option {field}: {first.get('msg', 'invalid')}.")
    except TypeError:
        raise ApiError(400, "invalid_options", "Options must be an object.")


def credits_for(duration_s: float) -> int:
    """Source credits: whole minutes of source video, rounded up (at least 1)."""
    return max(1, math.ceil(float(duration_s) / 60.0))


def finished_credits(finished_s: float) -> int:
    """The second term of the charge: N x ceil(finished minutes); 0 when the rule is off."""
    n = int(settings.finished_minute_multiplier)
    if n <= 0 or finished_s <= 0:
        return 0
    return n * math.ceil(float(finished_s) / 60.0)


def charge_for(source_s: float, finished_s: float) -> tuple[int, str]:
    """(credits, basis): max(ceil(source minutes), N x ceil(finished minutes)), and which term won."""
    src, fin = credits_for(source_s), finished_credits(finished_s)
    return (fin, "finished") if fin > src else (src, "source")


def clip_ceiling(source_s: float) -> int:
    """The abuse guard, not a product cap: at most one Short per SAAS_SECONDS_PER_SHORT_GUARD seconds of source (and
    always at least one). Shorts never overlap and run 15 s or more, so a real video rarely reaches it."""
    per = max(1, int(settings.seconds_per_short_guard))
    try:
        return max(1, int(float(source_s) // per))
    except (TypeError, ValueError):
        return 1


def wanted_clips(clips, source_s: float) -> int:
    """The most Shorts a job may make: the number asked for, or for "auto" the guard; never above the guard."""
    ceiling = clip_ceiling(source_s)
    if clips == "auto":
        return ceiling
    try:
        return max(1, min(int(clips), ceiling))
    except (TypeError, ValueError):
        return min(3, ceiling)


def job_quote(source_s: float, clips, max_clip_seconds: int) -> dict:
    """The price range of a job, under charge_for:
    * `credits`: what it reserves to start, the job with one Short at its longest (for a video of three minutes or
      more, its length in minutes). Every job that delivers a Short costs at least this.
    * `credits_max`: the most it can cost, every Short it may make (`clips_max`) at its longest.
    Settlement charges the real finished length, never more than the holds the worker took for it."""
    want = wanted_clips(clips, source_s)
    first = min(float(max_clip_seconds), max(1.0, float(source_s)))
    credits, basis = charge_for(source_s, first)
    most, most_basis = charge_for(source_s, want * int(max_clip_seconds))
    return {"credits": credits, "basis": basis, "credits_source": credits_for(source_s),
            "credits_max": most, "basis_max": most_basis,
            "credits_finished_max": finished_credits(want * int(max_clip_seconds)), "clips_max": want,
            # what a client needs to re-price other options itself, with charge_for's own numbers
            "multiplier": int(settings.finished_minute_multiplier),
            "seconds_per_short_guard": int(settings.seconds_per_short_guard)}


# Long highlights (docs/saas/highlights.md). Mirrors app.longform.highlights.MINUTES / MAX_SOURCES (a test keeps them
# in step), so this module loads without the engine.
HIGHLIGHT_MINUTES = (3, 5, 10)
MAX_HIGHLIGHT_LINKS = 10


def highlights_ratio() -> int:
    """How many times the target length the source must run: the finished-minute multiplier (at least 1), so the
    source term of charge_for always wins and the quote is exactly the charge."""
    return max(1, int(settings.finished_minute_multiplier))


def highlights_quote(source_s: float, minutes: int) -> dict:
    """A highlights job's price: charge_for(source, the target length), which is its source minutes whenever the
    source is long enough (check_highlights_source). The same fields as job_quote, low and high equal: exact."""
    credits, basis = charge_for(source_s, int(minutes) * 60)
    return {"credits": credits, "basis": basis, "credits_source": credits_for(source_s), "credits_max": credits,
            "basis_max": basis, "credits_finished_max": finished_credits(int(minutes) * 60), "clips_max": 1,
            "multiplier": int(settings.finished_minute_multiplier),
            "seconds_per_short_guard": int(settings.seconds_per_short_guard),
            "output": "highlights", "minutes": int(minutes), "min_source_s": highlights_ratio() * int(minutes) * 60}


def check_highlights_source(source_s: float, minutes: int) -> None:
    need = highlights_ratio() * int(minutes) * 60
    if float(source_s) < need:
        raise ApiError(400, "source_too_short",
                       f"Highlights of {minutes} minutes need at least {need // 60} minutes of video. Pick a shorter "
                       "cut, or add more links.", min_source_s=need)


def highlights_terms() -> dict:
    """What /pricing, the catalog and CONTRACT.md say about highlights, from the numbers the code uses."""
    n = highlights_ratio()
    return {"minutes": list(HIGHLIGHT_MINUTES), "min_source_ratio": n, "max_links": MAX_HIGHLIGHT_LINKS,
            "rule": ("A highlights video costs the minutes of video you send, exactly as quoted"
                     + (f": it runs at most 1/{n} of them, so {n} times its length never passes them." if n > 1
                        else "."))}


def shorts_covered(source_s: float, max_clip_seconds: int, minutes: int, *, limit: int) -> int:
    """How many Shorts at their longest (max_clip_seconds, or the whole video if shorter: what the worker holds for
    each) `minutes` credits pay for, at most `limit`; 0 when not even one."""
    longest = min(float(max_clip_seconds), max(1.0, float(source_s)))
    out = 0
    for k in range(1, max(0, int(limit)) + 1):
        if charge_for(source_s, k * longest)[0] > minutes:
            break
        out = k
    return out


def funding_for(db: Session, user_id: str, quote: dict, max_clip_seconds: int, source_s: float) -> dict:
    """ledger.reserve's funding order, worked out ahead for an estimate:
    {"funding": "free" | "credits" | None, "covers": Shorts that funding pays for at their longest}."""
    bal = ledger.balance(db, user_id)
    free_m, free_s = ledger.free_balance(db, user_id)
    want, low, most = quote["clips_max"], quote["credits"], quote["credits_max"]
    if free_m >= most and free_s >= want:
        return {"funding": "free", "covers": want}
    if bal >= low:
        return {"funding": "credits", "covers": shorts_covered(source_s, max_clip_seconds, bal, limit=want)}
    if free_m >= low and free_s >= 1:
        return {"funding": "free",
                "covers": shorts_covered(source_s, max_clip_seconds, free_m, limit=min(want, free_s))}
    return {"funding": None, "covers": 0}


# ---- estimate -------------------------------------------------------------------------------------

def _short_hint(free_m: int, free_s: int, credits: int) -> str:
    if not (free_m or free_s):
        return ""
    return (f" Your free tier has {free_m} minutes and {free_s} Shorts left, which doesn't cover the "
            f"{credits} minutes this video needs to start.")


def probe_links(links: list[str]) -> list[dict]:
    """Each link of a highlights job checked and probed as a single link is, in order; the same page twice, or the
    same video re-uploaded (same title and length to the second), is 400 `duplicate_source`."""
    if not 1 <= len(links) <= MAX_HIGHLIGHT_LINKS:
        raise ApiError(400, "invalid_source", f"Send 1 to {MAX_HIGHLIGHT_LINKS} links.")
    out, seen = [], set()
    for n, link in enumerate(links, 1):
        if not isinstance(link, str) or not link.strip() or len(link) > 2000:
            raise ApiError(400, "invalid_source", f"Link {n} is not a link.")
        safe = ssrf.validate_url(link.strip())
        meta = probe.ytdlp_metadata(safe)
        keys = {("page", str(meta.get("webpage_url") or safe).rstrip("/").lower()),
                ("video", str(meta.get("title") or "").strip().lower(), int(float(meta["duration_s"])))}
        if keys & seen:
            raise ApiError(400, "duplicate_source", f"Link {n} is the same video as an earlier one.", link=n)
        seen |= keys
        out.append({**meta, "url": safe})
    return out


def estimate_url(db: Session, user: Optional[User], url: Optional[str], *, clips=3, max_clip_seconds: int = 60,
                 output: str = "shorts", minutes: Optional[int] = None, urls: Optional[list[str]] = None) -> dict:
    """The price range. `credits` is what the job needs to start and costs at least (for a video of three minutes or
    more, its length); `credits_max` is the most it can cost, every Short it may make (`clips_max`) at its longest.
    Past a third of the video's length, each further minute of Shorts costs `multiplier` credits. With an account:
    its balance, which pool funds the job (ledger.reserve's order) and how many Shorts that pays for (`covers`).
    A highlights estimate (`output="highlights"`, one `url` or several `urls`) is exact: `credits` == `credits_max`."""
    highlights = output == "highlights"
    if highlights:
        if minutes not in HIGHLIGHT_MINUTES:
            minutes = 5
        metas = probe_links(list(urls) if urls else [url])
        meta = {"title": metas[0]["title"] if len(metas) == 1 else f"{metas[0]['title']} and {len(metas) - 1} more",
                "duration_s": round(sum(float(m["duration_s"]) for m in metas), 2),
                "thumbnail": metas[0]["thumbnail"], "extractor": metas[0].get("extractor")}
        quote = highlights_quote(meta["duration_s"], minutes)
    else:
        meta = probe.ytdlp_metadata(url)
        quote = job_quote(meta["duration_s"], clips, max_clip_seconds)
    credits = quote["credits"]
    out = {"ok": True, "title": meta["title"], "duration_s": meta["duration_s"], "thumbnail": meta["thumbnail"],
           **quote, "clips": clips, "max_clip_seconds": max_clip_seconds, "source": meta.get("extractor")}
    if highlights:
        out["clips"] = 1
        out["sources"] = [{"url": m["url"], "title": m["title"], "duration_s": m["duration_s"]} for m in metas]
        try:
            check_highlights_source(meta["duration_s"], minutes)
        except ApiError as exc:
            out.update(ok=False, reason=exc.code, message=exc.message)
    if user is not None:
        feats = catalog.features_for(db, user)
        max_s = int(feats.get("max_source_minutes", 30)) * 60
        bal = ledger.balance(db, user.id)
        free_m, free_s = ledger.free_balance(db, user.id)
        out["balance"] = bal
        out["free"] = {"minutes": free_m, "shorts": free_s}
        fund = funding_for(db, user.id, quote, max_clip_seconds, meta["duration_s"])
        out["funding"] = fund["funding"] or "credits"
        out["covers"] = fund["covers"]  # Shorts the funding pays for at their longest (shorter ones cost less)
        if not out["ok"]:
            pass  # the source can't make this cut: that reason stands
        elif meta["duration_s"] > max_s:
            out.update(ok=False, reason="source_too_long",
                       message=f"Videos can be up to {max_s // 60} minutes on your plan."
                       if not highlights else f"Highlights can draw on up to {max_s // 60} minutes of video on "
                                              "your plan.")
        elif fund["funding"] is None:
            out.update(ok=False, reason="insufficient_credits",
                       message=f"This video needs {credits} credits to start; you have {bal}."
                               f"{_short_hint(free_m, free_s, credits)}")
    return out


# ---- create ---------------------------------------------------------------------------------------

def _check_caps(db: Session, user: User, feats: dict, options: JobOptions) -> None:
    if user.status != "active":
        raise ApiError(403, "account_unavailable", "This account can't start jobs.")
    if user.email_verified_at is None:
        raise ApiError(403, "email_unverified", "Confirm your email address first.")
    if user.billing_hold:
        raise ApiError(403, "billing_hold", f"Your account has a billing hold. Contact {settings.support_email}.")
    active = db.query(func.count(Job.id)).filter(Job.user_id == user.id, Job.kind == "clip",
                                                 Job.status.in_(ACTIVE_STATUSES)).scalar()
    if active >= int(feats.get("concurrency", 1)):
        raise ApiError(429, "too_many_active_jobs",
                       f"You can run {feats.get('concurrency')} job(s) at once. Wait for one to finish.")
    since = utcnow() - timedelta(hours=24)
    today = db.query(func.count(Job.id)).filter(Job.user_id == user.id, Job.kind == "clip",
                                                Job.created_at >= since).scalar()
    if today >= int(feats.get("daily_jobs", 3)):
        raise ApiError(429, "daily_limit", f"Your plan allows {feats.get('daily_jobs')} jobs per day.")


def create_job(db: Session, user: User, *, source_url: Optional[str] = None, upload_id: Optional[str] = None,
               options: Optional[dict] = None, via: str = "web", api_key_id: Optional[str] = None,
               source_urls: Optional[list[str]] = None) -> Job:
    if sum(1 for s in (source_url, upload_id, source_urls) if s) != 1:
        raise ApiError(400, "invalid_source", "Send exactly one of source_url, source_urls or upload_id.")
    opts = parse_options(options)
    highlights = opts.output == "highlights"
    if source_urls is not None and not highlights:
        raise ApiError(400, "invalid_source", 'Several links make one video only with options.output "highlights".')
    feats = catalog.features_for(db, user)
    _check_caps(db, user, feats, opts)
    max_s = int(feats.get("max_source_minutes", 30)) * 60

    job = Job(user_id=user.id, status="queued", stage="queued", progress=0.0, options=opts.model_dump(),
              priority=int(feats.get("priority", 0)), watermark=bool(feats.get("watermark", True)), via=via,
              api_key_id=api_key_id)
    if source_urls is not None and len(source_urls) == 1:
        source_url, source_urls = source_urls[0], None
    if source_urls:
        metas = probe_links(list(source_urls))
        duration = round(sum(float(m["duration_s"]) for m in metas), 2)
        job.source_kind = "url"
        job.source_url = metas[0]["url"]
        job.source_urls = [{"url": m["url"], "title": m["title"], "duration_s": m["duration_s"],
                            "thumbnail": m["thumbnail"]} for m in metas]
        job.source_title = f"{metas[0]['title']} and {len(metas) - 1} more"[:300]
        job.source_thumbnail = metas[0]["thumbnail"]
    elif source_url:
        safe = ssrf.validate_url(source_url)
        meta = probe.ytdlp_metadata(safe)
        duration = meta["duration_s"]
        job.source_kind = "url"
        job.source_url = safe
        job.source_title = meta["title"]
        job.source_thumbnail = meta["thumbnail"]
    else:
        up = (db.query(Upload).filter(Upload.id == upload_id, Upload.user_id == user.id, Upload.deleted_at.is_(None))
              .one_or_none())
        if up is None or (up.expires_at is not None and up.expires_at <= utcnow()):
            raise ApiError(404, "not_found", "Upload not found.")
        if up.job_id is not None:
            raise ApiError(409, "upload_used", "That upload already has a job.")
        duration = up.duration_s  # the stored, ffprobe-measured duration; never client input
        job.source_kind = "upload"
        job.upload_id = up.id
        job.source_title = up.original_name
    if duration > max_s:
        raise ApiError(400, "source_too_long", f"Videos can be up to {max_s // 60} minutes on your plan." if not
                       highlights else f"Highlights can draw on up to {max_s // 60} minutes of video on your plan.")
    job.source_duration_s = float(duration)
    if highlights:  # exact: the whole job is held now, and charged as quoted when the video is made
        check_highlights_source(duration, opts.minutes)
        quote = highlights_quote(duration, opts.minutes)
    else:
        quote = job_quote(duration, opts.clips, opts.max_clip_seconds)
    credits = quote["credits"]  # the job with its first Short; the worker holds more before each further one
    job.credits_reserved = credits
    job.charge_basis = quote["basis"]
    db.add(job)
    db.flush()
    if upload_id:
        res = db.execute(update(Upload).where(Upload.id == upload_id, Upload.user_id == user.id,
                                              Upload.job_id.is_(None)).values(job_id=job.id))
        if res.rowcount != 1:
            db.rollback()
            raise ApiError(409, "upload_used", "That upload already has a job.")
    free_m, free_s = ledger.free_balance(db, user.id)
    try:
        entry = ledger.reserve(db, user.id, job.id, credits, shorts=1,
                               cover=(quote["credits_max"], quote["clips_max"]))
    except ledger.InsufficientCredits as exc:
        db.rollback()
        raise ApiError(402, "insufficient_credits",
                       f"This video needs {exc.needed} credits to start; you have {exc.available}."
                       f"{_short_hint(free_m, free_s, credits)}",
                       needed=exc.needed, balance=exc.available, free_minutes=free_m, free_shorts=free_s)
    if (entry.meta or {}).get("source") == "free":
        job.funding = "free"
        job.shorts_reserved = 1
    db.commit()
    return job


# ---- read -----------------------------------------------------------------------------------------

def get_job(db: Session, user_id: str, job_id: str) -> Job:
    job = db.query(Job).filter(Job.id == job_id, Job.user_id == user_id).one_or_none()
    if job is None:
        raise ApiError(404, "not_found", "Job not found.")
    return job


def list_jobs(db: Session, user_id: str, *, status: Optional[str] = None, limit: int = 20,
              before: Optional[str] = None, kind: Optional[str] = "clip") -> list[Job]:
    q = db.query(Job).filter(Job.user_id == user_id)
    if kind:
        q = q.filter(Job.kind == kind)
    if status:
        q = q.filter(Job.status == status)
    if before:
        anchor = db.query(Job.created_at).filter(Job.id == before, Job.user_id == user_id).first()
        if anchor:
            q = q.filter(Job.created_at < anchor[0])
    return q.order_by(Job.created_at.desc()).limit(max(1, min(int(limit), 100))).all()


def shown_score(clip: Clip) -> tuple[Optional[int], str, Optional[dict]]:
    """(score 0-100, one-line reason, measured parts) as customers see them. A clip made before the shown score
    existed carries only the picker's own number, which is not that score, so it shows none."""
    parts = clip.score_parts if isinstance(clip.score_parts, dict) else None
    if not parts or all(v is None for k, v in parts.items() if k != "relevance"):
        return None, "", parts
    return int(round(float(clip.score or 0))), clip.score_reason or "", parts


def clip_view(clip: Clip, *, signed: bool = False) -> dict:
    score, reason, parts = shown_score(clip)
    out = {"id": clip.id, "job_id": clip.job_id, "index": clip.idx, "title": clip.title,
           "description": clip.description, "hashtags": list(clip.hashtags or []), "duration_s": clip.duration_s,
           "start_s": clip.start_s, "end_s": clip.end_s, "score": score, "score_reason": reason,
           "score_parts": parts, "aspect": clip.aspect or "9:16", "primary_id": clip.primary_id,
           "language": clip.language, "language_name": languages.label(clip.language), "size_bytes": clip.size_bytes, "created_at": clip.created_at.isoformat()}
    if clip.chapters is not None:  # a highlights video
        out["chapters"] = list(clip.chapters)
    if signed:
        out["video_url"], exp = storage.signed_file_url(clip.id, "video")
        out["download_url"], _ = storage.signed_file_url(clip.id, "download")
        out["thumbnail_url"], _ = storage.signed_file_url(clip.id, "thumbnail")
        out["links_expire_at"] = exp
    else:
        out["video_url"] = f"/api/clips/{clip.id}/video"
        out["download_url"] = f"/api/clips/{clip.id}/download"
        out["thumbnail_url"] = f"/api/clips/{clip.id}/thumbnail"
    return out


def job_view(db: Session, job: Job, *, include_clips: bool = True, signed: bool = False) -> dict:
    out = {"id": job.id, "kind": job.kind, "clip_id": job.clip_id, "status": job.status, "stage": job.stage, "progress": round(float(job.progress or 0), 3),
           "output": str((job.options or {}).get("output") or "shorts"),
           "source": {"kind": job.source_kind, "url": job.source_url, "upload_id": job.upload_id,
                      "title": job.source_title, "duration_s": job.source_duration_s,
                      "thumbnail": job.source_thumbnail,
                      **({"urls": list(job.source_urls)} if job.source_urls else {})},
           "options": job.options, "credits_reserved": job.credits_reserved, "credits_charged": job.credits_charged,
           "funding": job.funding, "charge_basis": job.charge_basis,
           "shorts_reserved": job.shorts_reserved, "shorts_charged": job.shorts_charged,
           "watermark": job.watermark, "via": job.via,
           "created_at": job.created_at.isoformat(),
           "started_at": job.started_at.isoformat() if job.started_at else None,
           "finished_at": job.finished_at.isoformat() if job.finished_at else None,
           "cancel_requested": bool(job.cancel_requested), "notes": list(job.notes or []),
           "error": {"code": job.error_code, "message": job.error_message} if job.error_code else None,
           # Waiting for AI capacity (stage "waiting_ai"): when it runs again.
           "resumes_at": (job.not_before.isoformat() if job.status == "queued" and job.stage == AI_WAIT_STAGE
                          and job.not_before else None)}
    # The language: the one its clips were made in (detected or asked for), else the one asked for.
    spoken = (db.query(Clip.language).filter(Clip.job_id == job.id, Clip.user_id == job.user_id,
                                             Clip.language != "").order_by(Clip.idx).limit(1).scalar()
              or str((job.options or {}).get("language") or ""))
    out["language"] = "" if spoken == "auto" else spoken
    out["language_name"] = languages.label(out["language"])
    out["caption_language_names"] = [languages.label(c) for c in (job.options or {}).get("caption_languages") or []]
    if include_clips:
        clips = (db.query(Clip).filter(Clip.job_id == job.id, Clip.user_id == job.user_id, Clip.deleted_at.is_(None))
                 .order_by(Clip.idx).all())
        out["clips"] = with_formats(clips, signed=signed)
    return out


def with_formats(clips: list[Clip], *, signed: bool = False) -> list[dict]:
    """A job's clips, one per moment, each with ``formats``: itself, then the same clip in every other frame made, then
    each translated version (its ``language`` differs from the clip's), every file with its frame and language.
    A format whose first clip was discarded stands as a clip of its own."""
    views = {c.id: clip_view(c, signed=signed) for c in clips}
    firsts = [c for c in clips if not c.primary_id or c.primary_id not in views]
    out = []
    for first in firsts:
        own = [first] + sorted((c for c in clips if c.primary_id == first.id), key=lambda c: c.language != first.language)
        view = dict(views[first.id])
        view["formats"] = [{key: views[c.id][key] for key in ("aspect", "language", "language_name", "title",
                                                              "description", "hashtags", "video_url", "download_url",
                                                              "thumbnail_url")} | {"clip_id": c.id}
                           for c in own]
        out.append(view)
    return out


# ---- cancel ---------------------------------------------------------------------------------------

def cancel_job(db: Session, user_id: str, job_id: str) -> Job:
    job = get_job(db, user_id, job_id)
    if job.status in FINAL_STATUSES:
        return job
    now = utcnow()
    res = db.execute(update(Job).where(Job.id == job.id, Job.user_id == user_id, Job.status == "queued")
                     .values(status="canceled", stage="canceled", finished_at=now, cancel_requested=True,
                             error_code="canceled", error_message="Canceled before it started."))
    if res.rowcount == 1:
        ledger.release(db, job.id, note="Job canceled")
        _free_upload(db, job)
        # A job waiting for AI capacity kept its fetched source between tries.
        storage.remove_tree(storage.job_dir(job.user_id, job.id))
    else:  # running: the worker sees the flag at its next stage boundary
        db.execute(update(Job).where(Job.id == job.id, Job.user_id == user_id).values(cancel_requested=True))
    db.commit()
    db.refresh(job)
    return job


def _free_upload(db: Session, job: Job) -> None:
    if job.upload_id:
        up = db.query(Upload).filter(Upload.id == job.upload_id, Upload.user_id == job.user_id).one_or_none()
        if up is not None and up.deleted_at is None:
            storage.remove_file(up.path)
            up.deleted_at = utcnow()


# ---- clips ----------------------------------------------------------------------------------------

def get_clip(db: Session, user_id: str, clip_id: str) -> Clip:
    clip = (db.query(Clip).filter(Clip.id == clip_id, Clip.user_id == user_id, Clip.deleted_at.is_(None))
            .one_or_none())
    if clip is None:
        raise ApiError(404, "not_found", "Clip not found.")
    return clip


def list_clips(db: Session, user_id: str, *, job_id: Optional[str] = None, limit: int = 50,
               before: Optional[str] = None) -> list[Clip]:
    q = db.query(Clip).filter(Clip.user_id == user_id, Clip.deleted_at.is_(None))
    if job_id:
        q = q.filter(Clip.job_id == job_id)
    if before:
        anchor = db.query(Clip.created_at).filter(Clip.id == before, Clip.user_id == user_id).first()
        if anchor:
            q = q.filter(Clip.created_at < anchor[0])
    return q.order_by(Clip.created_at.desc(), Clip.idx).limit(max(1, min(int(limit), 200))).all()


def update_clip(db: Session, user_id: str, clip_id: str, *, title: Optional[str] = None,
                description: Optional[str] = None, hashtags: Optional[list[str]] = None) -> Clip:
    clip = get_clip(db, user_id, clip_id)
    # The words are the Short's in its language, whatever its frame: they go to its other frames in that language,
    # never to a translated version (its words are another language's).
    first = clip.primary_id or clip.id
    family = db.query(Clip).filter(or_(Clip.id == first, Clip.primary_id == first), Clip.user_id == user_id,
                                   Clip.deleted_at.is_(None)).all()
    rows = [clip, *(r for r in family if r.id != clip.id and (r.language or "") == (clip.language or ""))]
    tags = None
    if hashtags is not None:
        tags = []
        for t in hashtags[:30]:
            t = "".join(ch for ch in str(t) if ch.isalnum() or ch in "_#")[:60]
            if t:
                tags.append(t if t.startswith("#") else f"#{t}")
        tags = list(dict.fromkeys(tags))
    for row in rows:
        if title is not None:
            row.title = title.strip()[:100]
        if description is not None:
            row.description = description[:5000]
        if tags is not None:
            row.hashtags = list(tags)
    db.commit()
    return clip


def delete_clip(db: Session, user_id: str, clip_id: str) -> None:
    from . import editor

    clip = get_clip(db, user_id, clip_id)
    # Discarding a clip discards it in every frame; discarding one other frame leaves the clip.
    others = (db.query(Clip).filter(Clip.primary_id == clip.id, Clip.user_id == user_id, Clip.deleted_at.is_(None))
              .all())
    for row in [clip, *others]:
        editor.purge_clip_files(row, db)
        storage.remove_file(row.path)
        storage.remove_file(row.thumbnail_path)
        row.deleted_at = utcnow()
    db.commit()


def clip_file(clip: Clip, kind: str):
    rel = clip.thumbnail_path if kind == "thumbnail" else clip.path
    path = storage.resolve(rel)
    if path is None or not path.is_file():
        raise ApiError(404, "not_found", "File not found.")
    return path


def recent_memes(db: Session, user_id: str, limit: int = 40) -> list[str]:
    rows = (db.query(Clip.memes_used).filter(Clip.user_id == user_id).order_by(Clip.created_at.desc()).limit(20).all())
    seen: list[str] = []
    for (memes,) in rows:
        for m in memes or []:
            if isinstance(m, str) and m not in seen:
                seen.append(m)
    return seen[:limit]


# ---- cleanup --------------------------------------------------------------------------------------

def purge_user_content(db: Session, user: User) -> None:
    """Account deletion: cancel live jobs (credits released), delete every file, soft-delete rows."""
    now = utcnow()
    for job in db.query(Job).filter(Job.user_id == user.id, Job.status.in_(ACTIVE_STATUSES)).all():
        db.execute(update(Job).where(Job.id == job.id).values(status="canceled", stage="canceled", finished_at=now,
                                                              cancel_requested=True, error_code="account_deleted",
                                                              error_message="Account deleted."))
        ledger.release(db, job.id, note="Account deleted")
    db.execute(update(Clip).where(Clip.user_id == user.id, Clip.deleted_at.is_(None)).values(deleted_at=now))
    db.execute(update(Upload).where(Upload.user_id == user.id, Upload.deleted_at.is_(None)).values(deleted_at=now))
    from ..models.jobs import BrandAsset

    db.execute(update(BrandAsset).where(BrandAsset.user_id == user.id, BrandAsset.deleted_at.is_(None))
               .values(deleted_at=now))
    try:
        storage.remove_tree(storage.user_dir(user.id))
    except ValueError:
        pass
    db.flush()


def cleanup_retention(db: Session) -> dict:
    """Delete clips past SAAS_CLIP_RETENTION_DAYS, unused uploads past their TTL, and, as a backstop for a
    worker that died mid-job, consumed uploads and scratch dirs of finished jobs plus stale temp zips."""
    import time as _time

    now = utcnow()
    out = {"clips": 0, "uploads": 0, "consumed_uploads": 0, "work_dirs": 0}
    consumed = (db.query(Upload).join(Job, Job.id == Upload.job_id)
                .filter(Upload.deleted_at.is_(None), Job.status.in_(FINAL_STATUSES)).limit(1000).all())
    for up in consumed:
        storage.remove_file(up.path)
        up.deleted_at = now
        out["consumed_uploads"] += 1
    for work in storage.root().glob("*/jobs/*/work"):
        job = db.get(Job, work.parent.name)
        if job is None or job.status in FINAL_STATUSES:
            storage.remove_tree(work)
            out["work_dirs"] += 1
    for stale in storage.tmp_dir().glob("*"):
        try:
            if stale.is_file() and _time.time() - stale.stat().st_mtime > 3600:
                stale.unlink()
        except OSError:
            pass
    cutoff = now - timedelta(days=settings.clip_retention_days)
    from . import editor

    for clip in db.query(Clip).filter(Clip.deleted_at.is_(None), Clip.created_at < cutoff).limit(1000).all():
        editor.purge_clip_files(clip, db)
        storage.remove_file(clip.path)
        storage.remove_file(clip.thumbnail_path)
        clip.deleted_at = now
        out["clips"] += 1
    for up in (db.query(Upload).filter(Upload.deleted_at.is_(None), Upload.job_id.is_(None),
                                       Upload.expires_at.is_not(None), Upload.expires_at < now).limit(1000).all()):
        storage.remove_file(up.path)
        up.deleted_at = now
        out["uploads"] += 1
    db.commit()
    from . import chunked

    out["upload_sessions"] = chunked.cleanup_abandoned(db)  # unfinished chunked uploads nobody came back to
    return out
