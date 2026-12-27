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
from sqlalchemy import and_, func, or_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.clipper import languages
from app.motion import script as motion_script  # stdlib only at import, like the two below
from app.motion import worker as motion_voices

from ..auth.errors import ApiError
from ..billing import catalog, ledger
from ..common import utcnow
from ..config import settings
from ..models.core import User
from ..models.jobs import (ACTIVE_STATUSES, AI_WAIT_STAGE, FINAL_STATUSES, REVIEW_STATUS, RUNNER_WAIT_STAGE, Clip,
                           Job, Upload)
from . import probe, ssrf, storage

log = logging.getLogger("saas.jobs")

PROMPT_MAX_CHARS = 200
MOTION_PROMPT_MAX_CHARS = 300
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


class MotionOptions(BaseModel):
    """A "Prompt to video" job (docs/saas/motion-product.md): what to make from a prompt, with no source video. The
    choices are the engine's own (app/motion: its templates, tones and lengths, and the languages it has a voice
    for, each with its voices)."""
    model_config = {"extra": "forbid"}

    output: Literal["motion"]
    prompt: str = Field(min_length=3, max_length=MOTION_PROMPT_MAX_CHARS)
    language: Literal[tuple(motion_voices.LANGUAGES)] = "en"
    tone: Literal[motion_script.TONES] = "curious"
    template: Literal[motion_script.TEMPLATES] = "facts"
    voice: Optional[str] = None  # one of the language's voices; its first when not given
    seconds: Literal[tuple(motion_script.SIZES)] = 45

    @field_validator("prompt", mode="before")
    @classmethod
    def _plain(cls, value):
        if not isinstance(value, str):
            raise ValueError("must be text")
        return re.sub(r"\s+", " ", _CONTROL_CHARS.sub(" ", value)).strip()

    @model_validator(mode="after")
    def _voice(self):
        voices = motion_voices.LANGUAGES[self.language]
        self.voice = self.voice or next(iter(voices))
        if self.voice not in voices:
            raise ValueError(f"voice for {languages.label(self.language)} must be one of {', '.join(voices)}")
        if self.template == "story" and self.language != "en":
            raise ValueError("the story template speaks English only")
        return self


def parse_options(raw: Optional[dict]) -> Union[JobOptions, MotionOptions]:
    model = MotionOptions if isinstance(raw, dict) and raw.get("output") == "motion" else JobOptions
    try:
        return model(**(raw or {}))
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


# ---- Prompt to video: the switch and the price ---------------------------------------------------------------------

def motion_enabled() -> bool:
    """The one read of SAAS_MOTION_ENABLED: off, "Prompt to video" is neither offered nor sold anywhere."""
    return bool(settings.motion_enabled)


def require_motion() -> None:
    """Off, every way to start or steer a motion job answers like a route that does not exist."""
    if not motion_enabled():
        raise ApiError(404, "not_found", "Not found.")


def motion_multiplier() -> int:
    return max(1, int(settings.motion_minute_multiplier))


def motion_credits(finished_s: float) -> int:
    """The finished term of charge_for at the motion multiplier: a video made from a prompt has no source minutes, and
    its render (voice, a browser drawing every frame) is the work. N x ceil(finished minutes), at least one minute."""
    return motion_multiplier() * max(1, math.ceil(max(0.0, float(finished_s or 0)) / 60.0))


def motion_quote(seconds: int) -> dict:
    """The exact price of a video of about `seconds`: what confirming its script holds, and the most it is charged
    (a video that comes out shorter is charged its own length, never more)."""
    credits = motion_credits(seconds)
    return {"credits": credits, "credits_max": credits, "basis": "finished", "clips_max": 1, "output": "motion",
            "seconds": int(seconds), "multiplier": motion_multiplier()}


def motion_terms() -> Optional[dict]:
    """What /pricing, the catalog and CONTRACT.md say about "Prompt to video", from the numbers the code uses; None
    while it is switched off."""
    if not motion_enabled():
        return None
    n = motion_multiplier()
    return {"multiplier": n, "seconds": list(motion_script.SIZES),
            "credits": {str(s): motion_credits(s) for s in motion_script.SIZES},
            "rule": (f"A video from a prompt costs {n} minutes per finished minute, rounded up, so a Short of up to "
                     f"60 seconds costs {motion_credits(60)}. Writing and fact-checking its script is free, you see "
                     "the exact price before it renders, and a render that fails costs nothing.")}


def motion_funding(db: Session, user_id: str, credits: int) -> Optional[str]:
    """ledger.reserve's choice for a motion render of `credits` (one Short): "free", "credits" or None."""
    free_m, free_s = ledger.free_balance(db, user_id)
    if free_m >= credits and free_s >= 1:
        return "free"
    return "credits" if ledger.balance(db, user_id) >= credits else None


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


def _least_credits(opts: JobOptions) -> int:
    """The fewest credits any job with these options can need to start, before its source is probed."""
    n = max(1, int(settings.finished_minute_multiplier))
    return n * int(opts.minutes or 5) if opts.output == "highlights" else n


def _refuse_unfundable_probe(db: Session, user: User, opts: JobOptions) -> None:
    """Refuse a URL job whose funding cannot cover even its least quote, before yt-dlp runs (#66)."""
    need = _least_credits(opts)
    bal = ledger.balance(db, user.id)
    if bal >= need:
        return
    free_m, free_s = ledger.free_balance(db, user.id)
    if free_m >= need and free_s >= 1:
        return
    raise ApiError(402, "insufficient_credits",
                   f"This video needs {need} credits to start; you have {bal}."
                   f"{_short_hint(free_m, free_s, need)}",
                   needed=need, balance=bal, free_minutes=free_m, free_shorts=free_s)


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


def estimate_motion(db: Session, user: Optional[User], seconds: int) -> dict:
    """A video from a prompt: its exact price (motion_quote) and, with an account, whether the balance covers it."""
    require_motion()
    out = {"ok": True, **motion_quote(seconds), "clips": 1, "available": motion_available()}
    if user is not None:
        free_m, free_s = ledger.free_balance(db, user.id)
        out.update(balance=ledger.balance(db, user.id), free={"minutes": free_m, "shorts": free_s},
                   funding=motion_funding(db, user.id, out["credits"]) or "credits")
        if motion_funding(db, user.id, out["credits"]) is None:
            out.update(ok=False, reason="insufficient_credits",
                       message=f"This video needs {out['credits']} credits; you have {out['balance']}.")
    if not out["available"]:
        out.update(ok=False, reason="motion_unavailable", message="Prompt to video is not available right now.")
    return out


# ---- create ---------------------------------------------------------------------------------------

def _caps_state(db: Session, user: User, feats: dict, *, exclude_job_id: Optional[str] = None) -> None:
    """Cap counts, optionally excluding one just-flushed row (the post-insert re-check).

    Reviewer MEDIUM #3: a plain recount after `db.flush()` counts the new job itself, so
    `active >= concurrency` trips on the FIRST job (concurrency=1). Excluding the new row
    restores the intended bound: at most `concurrency` active INCLUDING ours.
    """
    q = db.query(func.count(Job.id)).filter(Job.user_id == user.id, Job.kind == "clip",
                                            Job.status.in_(ACTIVE_STATUSES))
    if exclude_job_id:
        q = q.filter(Job.id != exclude_job_id)
    active = int(q.scalar() or 0)
    if active >= int(feats.get("concurrency", 1)):
        raise ApiError(429, "too_many_active_jobs",
                       f"You can run {feats.get('concurrency')} job(s) at once. Wait for one to finish.")
    since = utcnow() - timedelta(hours=24)
    q = db.query(func.count(Job.id)).filter(Job.user_id == user.id, Job.kind == "clip",
                                            Job.created_at >= since)
    if exclude_job_id:
        q = q.filter(Job.id != exclude_job_id)
    today = int(q.scalar() or 0)
    if today >= int(feats.get("daily_jobs", 3)):
        raise ApiError(429, "daily_limit", f"Your plan allows {feats.get('daily_jobs')} jobs per day.")


def _check_caps(db: Session, user: User, feats: dict, options: JobOptions, *, exclude_job_id: Optional[str] = None) -> None:
    """Account-state + cap checks. `exclude_job_id` drops one just-flushed row from the counts
    (the post-insert re-check); pre-insert calls pass nothing.
    """
    if user.status != "active":
        raise ApiError(403, "account_unavailable", "This account can't start jobs.")
    if user.email_verified_at is None:
        raise ApiError(403, "email_unverified", "Confirm your email address first.")
    if user.billing_hold:
        raise ApiError(403, "billing_hold", f"Your account has a billing hold. Contact {settings.support_email}.")
    _caps_state(db, user, feats, exclude_job_id=exclude_job_id)


def _job_by_idempotency_key(db: Session, user_id: str, key: Optional[str]) -> Optional[Job]:
    """B-S3: the job a previous create with this Idempotency-Key produced, if any."""
    if not key:
        return None
    return (db.query(Job).filter(Job.user_id == user_id, Job.idempotency_key == key)
            .order_by(Job.created_at).first())


def _request_target(opts, *, source_url: Optional[str] = None, upload_id: Optional[str] = None,
                    source_urls: Optional[list[str]] = None, remake_of: Optional[str] = None) -> tuple:
    """What a create asks for, shaped like _job_target so a replay can be compared without probing."""
    if opts.output == "motion":
        if source_url or upload_id or source_urls:
            raise ApiError(400, "invalid_source", "A video from a prompt has no source: send its options only.")
        return ("remake", remake_of) if remake_of else ("prompt", None)
    if sum(1 for s in (source_url, upload_id, source_urls) if s) != 1:
        raise ApiError(400, "invalid_source", "Send exactly one of source_url, source_urls or upload_id.")
    if source_urls is not None:
        if opts.output != "highlights":
            raise ApiError(400, "invalid_source", 'Several links make one video only with options.output "highlights".')
        if not 1 <= len(source_urls) <= MAX_HIGHLIGHT_LINKS:
            raise ApiError(400, "invalid_source", f"Send 1 to {MAX_HIGHLIGHT_LINKS} links.")
        urls = []
        for n, link in enumerate(source_urls, 1):
            if not isinstance(link, str) or not link.strip() or len(link) > 2000:
                raise ApiError(400, "invalid_source", f"Link {n} is not a link.")
            urls.append(ssrf.validate_url(link.strip()))
        return ("url", urls[0]) if len(urls) == 1 else ("urls", tuple(urls))
    if upload_id:
        return ("upload", upload_id)
    return ("url", ssrf.validate_url(source_url))


def _job_target(job: Job) -> tuple:
    if job.source_kind == "prompt":
        return ("remake", job.remake_of) if job.remake_of else ("prompt", None)
    if job.source_kind == "upload":
        return ("upload", job.upload_id)
    if job.source_urls:
        return ("urls", tuple(str(m.get("url")) for m in job.source_urls))
    return ("url", job.source_url)


def _replay_or_conflict(db: Session, user_id: str, key: Optional[str], opts, *, source_url: Optional[str] = None,
                        upload_id: Optional[str] = None, source_urls: Optional[list[str]] = None,
                        remake_of: Optional[str] = None) -> Optional[Job]:
    """B-S3 + #24: an identical retry returns the original job; the same key with another payload is a 409."""
    existing = _job_by_idempotency_key(db, user_id, key)
    if existing is None:
        return None
    target = _request_target(opts, source_url=source_url, upload_id=upload_id, source_urls=source_urls,
                             remake_of=remake_of)
    if existing.options != opts.model_dump() or _job_target(existing) != target:
        raise ApiError(409, "idempotency_conflict",
                       f"That Idempotency-Key was already used for job {existing.id} with a different request.",
                       job_id=existing.id)
    return existing


def create_job(db: Session, user: User, *, source_url: Optional[str] = None, upload_id: Optional[str] = None,
               options: Optional[dict] = None, via: str = "web", api_key_id: Optional[str] = None,
               source_urls: Optional[list[str]] = None, idempotency_key: Optional[str] = None) -> Job:
    opts = parse_options(options)
    # B-S3: a retried POST (lost response) returns the original job — no second job, no second charge.
    # #24: the same key with a different payload is a conflict naming the original job instead.
    existing = _replay_or_conflict(db, user.id, idempotency_key, opts, source_url=source_url, upload_id=upload_id,
                                   source_urls=source_urls)
    if existing is not None:
        return existing
    if opts.output == "motion":
        if source_url or upload_id or source_urls:
            raise ApiError(400, "invalid_source", "A video from a prompt has no source: send its options only.")
        return _create_motion(db, user, opts, via=via, api_key_id=api_key_id, idempotency_key=idempotency_key)
    if sum(1 for s in (source_url, upload_id, source_urls) if s) != 1:
        raise ApiError(400, "invalid_source", "Send exactly one of source_url, source_urls or upload_id.")
    highlights = opts.output == "highlights"
    if source_urls is not None and not highlights:
        raise ApiError(400, "invalid_source", 'Several links make one video only with options.output "highlights".')
    feats = catalog.features_for(db, user)
    _check_caps(db, user, feats, opts)
    # B-M3 (2026-12-25 audit): after probing (slow network calls), re-check the caps inside the
    # insert transaction. Two concurrent creates can both pass the first check; the re-check here
    # runs after flush() on the same connection, so the second inserter sees the first's row on
    # SQLite (single writer) and on Postgres under READ COMMITTED for already-visible rows.
    max_s = int(feats.get("max_source_minutes", 30)) * 60

    job = Job(user_id=user.id, status="queued", stage="queued", progress=0.0, options=opts.model_dump(),
              priority=int(feats.get("priority", 0)), watermark=bool(feats.get("watermark", True)), via=via,
              api_key_id=api_key_id, idempotency_key=idempotency_key or None)
    if source_urls is not None and len(source_urls) == 1:
        source_url, source_urls = source_urls[0], None
    if source_urls:
        _refuse_unfundable_probe(db, user, opts)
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
        _refuse_unfundable_probe(db, user, opts)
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
    _check_caps(db, user, feats, opts)  # B-M3 re-check before insert (see above)
    db.add(job)
    try:
        db.flush()
    except IntegrityError:
        # B-S3 race: a concurrent same-key create committed first. Roll back and return theirs (or 409 on #24).
        db.rollback()
        existing = _replay_or_conflict(db, user.id, idempotency_key, opts, source_url=source_url,
                                       upload_id=upload_id, source_urls=source_urls)
        if existing is not None:
            return existing
        raise
    # Reviewer MEDIUM #3: post-insert recount INSIDE the txn. On SQLite this is exact (the second
    # writer's flush blocks until the first commits, then sees the row). On Postgres READ COMMITTED
    # a concurrent uncommitted row is invisible — the recount still catches already-committed races,
    # and the remaining window needs a per-user row lock (documented upgrade path in CRITIQUE B-M3).
    _check_caps(db, user, feats, opts, exclude_job_id=job.id)
    if idempotency_key:
        # Belt-and-braces for DBs where the unique index is missing (pre-migration boots):
        # a same-key row appearing now means we lost the race; unwind to theirs.
        winner = _job_by_idempotency_key(db, user.id, idempotency_key)
        if winner is not None and winner.id != job.id:
            db.rollback()
            return _replay_or_conflict(db, user.id, idempotency_key, opts, source_url=source_url,
                                       upload_id=upload_id, source_urls=source_urls)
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


# ---- Prompt to video: the job and its script (docs/saas/motion-product.md) ----------------------------------------
#
# queued -> writing (the worker: one AI call writes the script, one checks it) -> review (the customer edits it; a beat
# rewrite goes back through queued -> writing) -> confirmed: credits held, queued -> rendering on a GitHub runner, never
# here -> done. Nothing is held before the customer confirms the price, so a script nobody confirms costs nothing.

def motion_available() -> bool:
    """Motion videos render only on the GitHub runners, so they are offered only while that backend is on."""
    from ..render.config import render_settings

    return motion_enabled() and bool(render_settings.gha_enabled)


def _need_motion_credits(db: Session, user_id: str, credits: int) -> None:
    if motion_funding(db, user_id, credits) is None:
        bal = ledger.balance(db, user_id)
        free_m, free_s = ledger.free_balance(db, user_id)
        raise ApiError(402, "insufficient_credits", f"This video needs {credits} credits; you have {bal}.",
                       needed=credits, balance=bal, free_minutes=free_m, free_shorts=free_s)


def _create_motion(db: Session, user: User, opts: MotionOptions, *, via: str, api_key_id: Optional[str],
                   script: Optional[dict] = None, idempotency_key: Optional[str] = None,
                   remake_of: Optional[str] = None) -> Job:
    """A new motion job: queued to write its script, or, given one (a remake), straight to review.

    ``idempotency_key`` is honoured like every other create (universe-05 F5): a retried POST returns
    the original job instead of a second queued script the customer could also confirm and pay for."""
    require_motion()
    if not motion_available():
        raise ApiError(503, "motion_unavailable", "Prompt to video is not available right now. Try again later.")
    feats = catalog.features_for(db, user)
    _check_caps(db, user, feats, opts)
    # The balance must cover the render before any AI is spent on the script; nothing is held until it is confirmed.
    _need_motion_credits(db, user.id, motion_quote(opts.seconds)["credits"])
    status = REVIEW_STATUS if script else "queued"
    job = Job(user_id=user.id, status=status, stage=status, progress=0.0, options=opts.model_dump(),
              priority=int(feats.get("priority", 0)), watermark=bool(feats.get("watermark", True)), via=via,
              api_key_id=api_key_id, source_kind="prompt", source_title=opts.prompt[:300], source_duration_s=0.0,
              credits_reserved=0, charge_basis="finished", script=script, remake_of=remake_of,
              idempotency_key=idempotency_key or None)
    db.add(job)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()  # lost a same-key race: theirs is the one job (B-S3), unless the payload differs (#24)
        winner = _replay_or_conflict(db, user.id, idempotency_key, opts, remake_of=remake_of)
        if winner is not None:
            return winner
        raise
    # Reviewer MEDIUM #3: post-insert recount inside the txn (same semantics as create_job).
    try:
        _check_caps(db, user, feats, opts, exclude_job_id=job.id)
    except ApiError:
        db.rollback()
        raise
    db.commit()
    return job


def _motion_job(db: Session, user_id: str, job_id: str) -> Job:
    job = get_job(db, user_id, job_id)
    if (job.options or {}).get("output") != "motion":
        raise ApiError(409, "not_motion", "This job was not made from a prompt.")
    return job


def _in_review(job: Job) -> dict:
    if job.status != REVIEW_STATUS:
        raise ApiError(409, "not_in_review", "This script can't change now: it is being written, rendered or is "
                                             "finished. A finished video can be made again with an edited script.")
    return dict(job.script or {})


def _save_review(db: Session, job: Job, **values) -> None:
    """One guarded write while the job is still in review (a second tab or a cancel may have moved it)."""
    res = db.execute(update(Job).where(Job.id == job.id, Job.user_id == job.user_id, Job.status == REVIEW_STATUS)
                     .values(**values))
    if res.rowcount != 1:
        db.rollback()
        raise ApiError(409, "not_in_review", "This script just changed state. Reload the page.")


def script_view(db: Session, job: Job) -> dict:
    """The review screen: each beat (narration order) with its fact-check, the publish package, and the exact quote."""
    from app.motion import review

    data = job.script or {}
    opts = job.options or {}
    script = data.get("script")
    checks = data.get("checks") or {}
    beats = [{**b, "check": checks.get(b["id"])} for b in review.beats(script)] if script else []
    quote = motion_quote(int(opts.get("seconds") or 45))
    free_m, free_s = ledger.free_balance(db, job.user_id)
    return {"job_id": job.id, "status": job.status, "editable": job.status == REVIEW_STATUS,
            "template": opts.get("template"), "language": opts.get("language"),
            "heading": {k: script[k] for k in ("title", "unit") if k in script} if script else {},
            "beats": beats, "flags": sum(1 for b in beats if (b["check"] or {}).get("flagged")),
            "checked": bool(data.get("checked")), "confirmed": bool(data.get("confirmed")), "post": data.get("post"),
            "rewriting": data.get("rewrite"),
            "rewrites_left": max(0, int(settings.motion_rewrites) - int(data.get("rewrites") or 0)),
            "limits": review.LIMITS.get(str(opts.get("template")), {}),
            "quote": {**quote, "balance": ledger.balance(db, job.user_id), "free": {"minutes": free_m, "shorts": free_s},
                      "funding": motion_funding(db, job.user_id, quote["credits"])}}


def get_script(db: Session, user_id: str, job_id: str) -> dict:
    return script_view(db, _motion_job(db, user_id, job_id))


def update_script(db: Session, user_id: str, job_id: str, *, beats: list, heading: Optional[dict] = None) -> dict:
    """The customer's edits: every beat, validated as the AI's own script is. An edited beat keeps its check (marked
    edited), so a flagged fact stays flagged until the customer confirms with the flags accepted."""
    from app.motion import review

    job = _motion_job(db, user_id, job_id)
    data = _in_review(job)
    try:
        new, moved = review.rebuild(data["script"], beats, heading if isinstance(heading, dict) else None)
    except (KeyError, TypeError, ValueError) as exc:
        raise ApiError(400, "invalid_script", str(exc) if isinstance(exc, ValueError) else "That script is not valid.")
    old = {b["id"]: b for b in review.beats(data["script"])}
    now = {b["id"]: b for b in review.beats(new)}
    checks = {}
    for old_id, new_id in moved.items():
        entry = (data.get("checks") or {}).get(old_id)
        same = {k: v for k, v in old[old_id].items() if k != "id"} == {k: v for k, v in now[new_id].items() if k != "id"}
        checks[new_id] = entry if same or entry is None else {**entry, "edited": True}
    _save_review(db, job, script={**data, "script": new, "checks": checks})
    db.commit()
    db.refresh(job)
    return script_view(db, job)


def rewrite_beat(db: Session, user_id: str, job_id: str, beat_id: str) -> Job:
    """Queue one small AI call that writes this beat afresh (the worker; the job is back in review after it)."""
    from app.motion import review

    job = _motion_job(db, user_id, job_id)
    data = _in_review(job)
    if int(data.get("rewrites") or 0) >= int(settings.motion_rewrites):
        raise ApiError(429, "rewrite_limit", f"This script has had its {settings.motion_rewrites} rewrites. Edit "
                                             "the words yourself, or make a new video.")
    if beat_id not in {b["id"] for b in review.beats(data["script"])}:
        raise ApiError(400, "invalid_beat", "No such beat in this script.")
    # attempts/wait clock restart (universe-02 F2): this rewrite's own AI wait counts from now, not
    # from the original write's — else a >6h-old wait fails the rewrite instantly as ai_busy_timeout.
    _save_review(db, job, status="queued", stage="queued", progress=0.0, not_before=None, attempts=0, ai_waits=0,
                 ai_wait_since=None, script={**data, "rewrite": beat_id})
    db.commit()
    db.refresh(job)
    return job


def confirm_script(db: Session, user_id: str, job_id: str, *, accept_flags: bool = False) -> Job:
    """The customer confirms the script and its price: the quote is held now, and the video renders on a runner."""
    job = _motion_job(db, user_id, job_id)
    data = _in_review(job)
    user = db.get(User, user_id)
    if user is None or user.status != "active":
        raise ApiError(403, "account_unavailable", "This account can't start jobs.")
    if user.billing_hold:
        raise ApiError(403, "billing_hold", f"Your account has a billing hold. Contact {settings.support_email}.")
    concurrency = int(catalog.features_for(db, user).get("concurrency", 1))
    if db.query(func.count(Job.id)).filter(Job.user_id == user_id, Job.kind == "clip",
                                           Job.status.in_(ACTIVE_STATUSES)).scalar() >= concurrency:
        raise ApiError(429, "too_many_active_jobs",
                       f"You can run {concurrency} job(s) at once. Wait for one to finish.")
    flags = sum(1 for c in (data.get("checks") or {}).values() if (c or {}).get("flagged"))
    if flags and not accept_flags:
        raise ApiError(409, "unchecked_claims", f"{flags} fact{'s are' if flags != 1 else ' is'} flagged by our check. "
                                                "Fix or confirm them, then render with the flags accepted.", flags=flags)
    credits = motion_quote(int((job.options or {}).get("seconds") or 45))["credits"]
    free_m, free_s = ledger.free_balance(db, user_id)
    # attempts and the wait clock start again: the render's own tries and its wait for a runner count from here
    _save_review(db, job, status="queued", stage="queued", progress=0.0, not_before=None, attempts=0, ai_waits=0,
                 ai_wait_since=None, credits_reserved=credits, charge_basis="finished",
                 script={**data, "confirmed": True, "rewrite": None})
    try:
        entry = ledger.reserve(db, user_id, job.id, credits, shorts=1, cover=(credits, 1))
    except ledger.InsufficientCredits as exc:
        db.rollback()
        raise ApiError(402, "insufficient_credits", f"This video needs {exc.needed} credits; you have {exc.available}.",
                       needed=exc.needed, balance=exc.available, free_minutes=free_m, free_shorts=free_s)
    # TOCTOU guard (universe-05 F-3): the concurrency recount above ran before this job left review,
    # so two parallel confirms could both pass and both reserve. Recount now that THIS job is active:
    # if we are past the cap, release and send this one back to review (the winner keeps its slot).
    active = db.query(func.count(Job.id)).filter(Job.user_id == user_id, Job.kind == "clip",
                                                 Job.status.in_(ACTIVE_STATUSES)).scalar()
    if active > concurrency:
        ledger.release(db, job.id, note="Confirm raced another job")
        db.execute(update(Job).where(Job.id == job.id, Job.user_id == user_id)
                   .values(status=REVIEW_STATUS, stage=REVIEW_STATUS, progress=0.0, credits_reserved=0,
                           script={**data, "confirmed": False, "rewrite": None}))
        db.commit()
        raise ApiError(429, "too_many_active_jobs",
                       f"You can run {concurrency} job(s) at once. Wait for one to finish.")
    if (entry.meta or {}).get("source") == "free":
        # Guarded on still queued: a concurrent cancel/finish must not get its funding rewritten (S-C4).
        db.execute(update(Job).where(Job.id == job.id, Job.status == "queued")
                   .values(funding="free", shorts_reserved=1))
    db.commit()
    db.refresh(job)
    return job


def remake_motion(db: Session, user: User, job_id: str, *, via: str = "web", api_key_id: Optional[str] = None,
                  idempotency_key: Optional[str] = None) -> Job:
    """A finished motion job's script again, as a new job in review: edit it and render it, paying only that render
    (no AI call: its checks come with it)."""
    require_motion()
    src = _motion_job(db, user.id, job_id)
    data = src.script or {}
    if src.status not in FINAL_STATUSES or not data.get("checked"):
        raise ApiError(409, "not_finished", "Only a finished job's script can be made again.")
    opts = parse_options(src.options)
    existing = _replay_or_conflict(db, user.id, idempotency_key, opts, remake_of=src.id)
    if existing is not None:
        return existing
    # `rewrites` carries over on purpose: a review job can be canceled and remade for free, so resetting it
    # would farm unlimited AI rewrites.
    return _create_motion(db, user, opts, via=via, api_key_id=api_key_id,
                          script={k: v for k, v in data.items() if k not in ("confirmed", "rewrite")},
                          idempotency_key=idempotency_key, remake_of=src.id)


# ---- read -----------------------------------------------------------------------------------------

def get_job(db: Session, user_id: str, job_id: str) -> Job:
    job = db.query(Job).filter(Job.id == job_id, Job.user_id == user_id).one_or_none()
    if job is None:
        raise ApiError(404, "not_found", "Job not found.")
    return job


def list_jobs(db: Session, user_id: str, *, status: Optional[str] = None, limit: int = 20,
              before: Optional[str] = None, kind: Optional[str] = "clip") -> list[Job]:
    """Newest first, paged by (created_at, id). An unknown/foreign cursor is a 400, never page 1
    again (universe-02 F7: a client following `next` would loop on the same row forever)."""
    q = db.query(Job).filter(Job.user_id == user_id)
    if kind:
        q = q.filter(Job.kind == kind)
    if status:
        q = q.filter(Job.status == status)
    if before:
        anchor = db.query(Job.created_at, Job.id).filter(Job.id == before, Job.user_id == user_id).first()
        if anchor is None:
            raise ApiError(400, "bad_cursor", "That page cursor is not valid. Reload your jobs.")
        q = q.filter(or_(Job.created_at < anchor[0],
                         and_(Job.created_at == anchor[0], Job.id < anchor[1])))
    return q.order_by(Job.created_at.desc(), Job.id.desc()).limit(max(1, min(int(limit), 101))).all()  # 100 + 1 overfetch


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
           # Waiting for AI capacity (stage "waiting_ai") or for a GitHub runner ("waiting_runner"): when it tries again.
           "resumes_at": (job.not_before.isoformat() if job.status == "queued"
                          and job.stage in (AI_WAIT_STAGE, RUNNER_WAIT_STAGE) and job.not_before else None)}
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
    res = db.execute(update(Job).where(Job.id == job.id, Job.user_id == user_id,
                                       Job.status.in_(("queued", REVIEW_STATUS)))
                     .values(status="canceled", stage="canceled", finished_at=now, cancel_requested=True,
                             credits_reserved=0,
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
        anchor = db.query(Clip.created_at, Clip.idx, Clip.id).filter(
            Clip.id == before, Clip.user_id == user_id).first()
        if anchor is None:
            raise ApiError(400, "bad_cursor", "That page cursor is not valid. Reload your clips.")
        q = q.filter(or_(Clip.created_at < anchor[0],
                         and_(Clip.created_at == anchor[0],
                              or_(Clip.idx > anchor[1],
                                  and_(Clip.idx == anchor[1], Clip.id < anchor[2])))))
    return q.order_by(Clip.created_at.desc(), Clip.idx, Clip.id.desc()).limit(
        max(1, min(int(limit), 201))).all()  # 200 + 1 overfetch


def update_clip(db: Session, user_id: str, clip_id: str, *, title: Optional[str] = None,
                description: Optional[str] = None, hashtags: Optional[list[str]] = None,
                commit: bool = True) -> Clip:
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
    if commit:
        db.commit()
    else:
        db.flush()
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
    for job in db.query(Job).filter(Job.user_id == user.id, Job.status.in_(ACTIVE_STATUSES + (REVIEW_STATUS,))).all():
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
    # A script nobody confirmed holds no credits; it is closed so the job list does not wait on it for good.
    res = db.execute(update(Job).where(Job.status == REVIEW_STATUS,
                                       Job.updated_at < now - timedelta(days=settings.motion_review_days))
                     .values(status="canceled", stage="canceled", finished_at=now, error_code="review_expired",
                             error_message=f"This script waited {settings.motion_review_days} days without a "
                                           "confirmation, so it was closed. Nothing was charged."))
    out["reviews"] = int(res.rowcount or 0)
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

    # A clip with a re-render in flight (or the primary its other format renders from) must outlive the cutoff:
    # purging it would fail the paid re-render as clip_gone mid-flight (#141).
    busy = set()
    for cid, pid in (db.query(Clip.id, Clip.primary_id).join(Job, Job.clip_id == Clip.id)
                     .filter(Job.kind == "rerender", Job.status.in_(ACTIVE_STATUSES)).all()):
        busy.add(cid)
        if pid:
            busy.add(pid)
    for clip in db.query(Clip).filter(Clip.deleted_at.is_(None), Clip.created_at < cutoff).limit(1000).all():
        if clip.id in busy:
            continue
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
