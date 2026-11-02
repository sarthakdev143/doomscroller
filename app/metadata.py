"""YouTube metadata generation.

Metadata is assembled from the best source available, in this order:

1.  **platform** -- Snapchat already runs its own captioning model over every
    Spotlight video and exposes the result (``llmTitle``, ``llmDescription``,
    keywords, detected language). It is written for search, in the video's own
    language, and it costs nothing. When present it wins.
2.  **llm** -- the ``z-ai`` CLI, if that binary is on PATH.
3.  **fallback** -- a rule-based composer over whatever text we do have.

Whichever supplies the raw copy, everything is then pushed through the same
finishing pass (:func:`compose`), which enforces YouTube's limits, preserves the
source language, builds the tag list, and appends the creator credit. That
credit matters: this tool republishes other people's videos, and attribution is
both the decent thing to do and the cheapest strike-avoidance there is.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import unicodedata
from dataclasses import dataclass, field
from typing import Optional, Sequence

from .config import settings
from .licenses import parse_license

log = logging.getLogger(__name__)

# YouTube hard limits: a title in characters, a description in UTF-8 bytes, and
# the whole tag list in characters, counting commas and the quotes round any tag
# with a space (developers.google.com/youtube/v3/docs/videos).
_TITLE_MAX = 100
_DESCRIPTION_MAX = 5000
_TAG_MAX_CHARS = 30
_TAGS_MAX_COUNT = 15
_TAGS_MAX_TOTAL_CHARS = 480  # the real cap is 500; leave headroom

_SHORTS_HASHTAG = "#Shorts"
_SOURCE_CREDIT_MAX_BYTES = 1000  # a source's own text must leave room for the copy
_STOCK_CREDIT_LINE = re.compile(r"Stock video from (?:Pexels|Pixabay)(?:: .*)?\.")  # what broll.credit_line writes
_HASHTAG_LIMIT = 3  # how many YouTube shows by the title
_HASHTAG_MAX_WORDS = 3
_SHORTS_IN_TITLE = re.compile(r"\s*#shorts\b", re.IGNORECASE)
_HEART = re.compile(r"(?<!\w)<3+(?!\w)")
_BASE_TAGS = ("shorts",)
# Tags that add nothing and dilute relevance.
_TAG_STOPWORDS = frozenset({"video", "videos", "snap", "snapchat", "spotlight", "clip", "clips", "the"})
# A word that asks for reach rather than saying what a video is about, alone, in a phrase
# or run together ("viral video", "viralshorts"). YouTube warns that hashtags not directly
# related to the video may get it removed, and #reels is another platform.
_REACH_WORD = re.compile(r"(?:^|\s)(?:viral|trending|reels|fyp|foryou|for you\b)")
# Names that a plain .title() gets wrong.
_PLATFORM_NAMES = {"youtube": "YouTube", "tiktok": "TikTok", "nasa": "NASA", "wikimedia": "Wikimedia Commons"}


@dataclass
class GeneratedMetadata:
    title: str
    description: str
    tags: list[str] = field(default_factory=list)
    detected_language: str = "en"
    source: str = "fallback"  # platform | llm | fallback


# ---------------------------------------------------------------------------
# Language
# ---------------------------------------------------------------------------
def detect_language(text: str) -> str:
    """Detect the dominant language of a text. Returns an ISO 639-1 code."""
    if not text or not text.strip():
        return "en"
    try:
        from langdetect import detect

        return detect(text) or "en"
    except Exception:
        return "en"


# ---------------------------------------------------------------------------
# Finishing pass
# ---------------------------------------------------------------------------
def _strip_invalid(text: object) -> str:
    """Remove what YouTube refuses in a title or description: < and >, and invalid UTF-8."""
    raw = str(text or "")
    # Stripping "<3" would leave a stray 3 that says something else.
    clean = _HEART.sub("\u2665", raw.encode("utf-8", "ignore").decode("utf-8"))
    clean = re.sub(r"[<>]", "", clean)
    return raw if clean == raw else re.sub(r"[ \t]{2,}", " ", clean)


def _fit_bytes(text: str, limit: int) -> str:
    """Cut to a UTF-8 byte limit, on a word boundary where the text has one."""
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    if limit <= 0:
        return ""
    # Ignoring errors drops a character the cut landed inside.
    head = raw[:limit].decode("utf-8", "ignore")
    return re.sub(r"\s+\S*$", "", head) or head


def _clean_title(title: str) -> str:
    """Trim a title to YouTube's limit."""
    title = re.sub(r"\s+", " ", (title or "").strip())
    if len(title) <= _TITLE_MAX:
        return title
    # Prefer cutting at a separator Snapchat likes to use ("A | B").
    for separator in (" | ", " - ", ": "):
        head = title.split(separator)[0].strip()
        if head and len(head) <= _TITLE_MAX:
            return head
    # Otherwise cut on a word boundary.
    clipped = title[:_TITLE_MAX + 1].rsplit(" ", 1)[0].strip()
    return clipped[:_TITLE_MAX]


def youtube_title(title: object) -> str:
    """A title YouTube will take, or nothing if none of it survives."""
    return _clean_title(_strip_invalid(title))


def youtube_description(description: object) -> str:
    """A description YouTube will take, keeping its line breaks."""
    return _fit_bytes(_strip_invalid(description).strip(), _DESCRIPTION_MAX)


def _tag_cost(tag: str) -> int:
    return len(tag) + (2 if " " in tag else 0) + 1


def youtube_tags(tags: Sequence[object] | None) -> list[str]:
    """Tags YouTube will take: only its own limit, for lists a person wrote or edited."""
    kept: list[str] = []
    seen: set[str] = set()
    total = 0
    for raw in tags or []:
        # A comma or a quote would change how the list is split and counted.
        tag = " ".join(re.sub(r'[<>,"]', " ", str(raw or "")).split())
        if not tag or tag.lower() in seen or total + _tag_cost(tag) > _TAGS_MAX_TOTAL_CHARS:
            continue
        seen.add(tag.lower())
        kept.append(tag)
        total += _tag_cost(tag)
    return kept


def platform_name(platform: str) -> str:
    return _PLATFORM_NAMES.get(platform.lower(), platform.title())


def _slug_tag(raw: str) -> str:
    """Normalise one tag: lowercase, no punctuation, length-capped."""
    # Not \w, which drops combining marks and so the vowel signs of Hindi and other scripts.
    kept = "".join(c for c in str(raw or "") if c.isspace() or c == "_" or unicodedata.category(c)[0] in "LNM")
    tag = re.sub(r"\s+", " ", kept).strip().lower()
    if len(tag) <= _TAG_MAX_CHARS:
        return tag
    return tag[:_TAG_MAX_CHARS + 1].rsplit(" ", 1)[0][:_TAG_MAX_CHARS].strip()


def _useful_tag(raw: str) -> str:
    """A normalised tag, or nothing if it would not help anyone find the video."""
    tag = _slug_tag(raw)
    return "" if len(tag) < 2 or tag in _TAG_STOPWORDS or _REACH_WORD.search(tag) else tag


def build_tags(keywords: Sequence[str], author: str = "") -> list[str]:
    """Build a deduped, length-capped YouTube tag list."""
    candidates: list[str] = []
    for keyword in list(keywords or []) + list(_BASE_TAGS):
        tag = _useful_tag(keyword)
        if tag:
            candidates.append(tag)
    if author:
        author_tag = _slug_tag(author)
        if author_tag and len(author_tag) >= 2:
            candidates.append(author_tag)

    tags: list[str] = []
    total = 0
    for tag in dict.fromkeys(candidates):  # order-preserving dedupe
        if len(tags) >= _TAGS_MAX_COUNT:
            break
        cost = _tag_cost(tag)
        if total + cost > _TAGS_MAX_TOTAL_CHARS:
            continue
        tags.append(tag)
        total += cost
    return tags


def _hashtags_from(tags: Sequence[str], limit: int = _HASHTAG_LIMIT) -> list[str]:
    """Turn the leading tags into description hashtags."""
    out: list[str] = []
    for raw in tags:
        tag = _useful_tag(raw)
        # Hashtags cannot contain spaces, and a whole phrase run together is unreadable.
        if not tag or len(tag.split()) > _HASHTAG_MAX_WORDS:
            continue
        candidate = "#" + tag.replace(" ", "")
        if candidate.lower() != _SHORTS_HASHTAG.lower() and candidate not in out:
            out.append(candidate)
        if len(out) >= limit:
            break
    return out


def with_required_credit(description: object, credit: str, *, replaces_stock: bool = False) -> str:
    """A description YouTube will take that still carries the credit it owes.

    The credit is rebuilt from the video's record rather than trusted to the text,
    so a hand edit, a replaced description or a new render cannot lose it. An edit
    that kept the credit is left as written. Otherwise the whole credit goes back at
    the end, and the owner's words give way if there is no room.

    ``replaces_stock`` drops any stock line that is no longer part of the credit,
    because a re-render can change the footage it describes.
    """
    text = _strip_invalid(description).strip()
    credit = _strip_invalid(credit).strip()
    required = [line.strip() for line in credit.splitlines() if line.strip()]
    if replaces_stock:
        text = "\n".join(
            line for line in text.splitlines()
            if line.strip() in required or not _STOCK_CREDIT_LINE.fullmatch(line.strip())
        ).strip()
    flat = " ".join(text.split())
    if all(line in flat for line in required) and len(text.encode("utf-8")) <= _DESCRIPTION_MAX:
        return text
    body = "\n".join(line for line in text.splitlines() if line.strip() not in required).strip()
    room = _DESCRIPTION_MAX - len(credit.encode("utf-8")) - len("\n\n")
    return youtube_description(f"{_fit_bytes(body, room)}\n\n{credit}")


def inline_stock_credit(text: object) -> str:
    """The stock credit at the end of a description, from when it was kept in the text."""
    found = re.search(f"{_STOCK_CREDIT_LINE.pattern}$", str(text or ""))
    return found.group(0) if found else ""


def _licensed_credit(license_, *, author: str, author_name: str, source_url: str, platform: str,
                     original_title: str, source_credit: str, changes: str) -> str:
    """Title, author, link, licence and a note of the changes, which CC BY asks of an edit."""
    display = author_name or author
    label = platform_name(platform) if platform else ""
    parts: list[str] = []
    if original_title:
        parts.append(f'"{_clean_title(original_title)}"')
    if display:
        handle = f" (@{author})" if author and author != display else ""
        parts.append(f"{'by ' if parts else ''}{display}{handle}")
    if label and label.lower() not in display.lower():
        parts.append(f"{'on ' if parts else ''}{label}")
    edited = f"Edited from the original: {changes}." if changes else "Edited from the original."
    lines = [
        f"Source: {' '.join(parts)}" if parts else "Source footage",
        source_url, source_credit, license_.statement,
        f"{edited} This does not imply endorsement by {display or 'the creator'}.",
    ]
    return "\n".join(line for line in lines if line)


def credit_block(
    *,
    author: str = "",
    author_name: str = "",
    source_url: str = "",
    platform: str = "",
    require_credit: bool = False,
    original_title: str = "",
    license: str = "",
    license_url: str = "",
    source_credit: str = "",
    changes: str = "",
    stock_credit: str = "",
) -> str:
    """The attribution a description has to carry.

    ``require_credit`` is set when rendering crops away the platform's
    burned-in attribution. The description credit is then the only attribution
    the viewer gets, so it is emitted even when the creator handle is unknown.

    ``license`` and ``license_url`` say how the source may be reused, in the source's
    own words, and ``source_credit`` is any exact wording it asks for. ``original_title``
    and ``changes`` complete the credit an open licence needs. ``stock_credit`` is what
    the stock libraries ask for when their footage is cut in.
    """
    author = (author or "").lstrip("@").strip()
    source_credit = _fit_bytes(" ".join((source_credit or "").split()), _SOURCE_CREDIT_MAX_BYTES)
    license_ = parse_license(license, license_url)
    licensed = bool(license_ and license_.statement)
    blocks: list[str] = []
    if licensed:
        blocks.append(_licensed_credit(
            license_, author=author, author_name=author_name, source_url=source_url, platform=platform,
            original_title=original_title, source_credit=source_credit, changes=changes,
        ))
    # Credit the original creator, with a link back where we have one.
    elif author or author_name:
        credit = f"Credit: {author_name or author}" + (f" (@{author})" if author else "")
        if platform:
            credit += f" on {platform_name(platform)}"
        if source_url:
            credit += f"\n{source_url}"
        blocks.append(credit)
    elif require_credit:
        # No handle, but the visible attribution was cropped out, so say what
        # we can rather than shipping an uncredited reupload.
        if platform:
            credit = f"Originally posted on {platform_name(platform)}"
        else:
            credit = "Source" if source_url else "Reposted content"
        if source_url:
            credit += f"\n{source_url}"
        blocks.append(credit)
    if source_credit and not licensed:
        blocks.append(source_credit)
    if stock_credit:
        blocks.append(_fit_bytes(stock_credit, _SOURCE_CREDIT_MAX_BYTES))
    return _strip_invalid("\n\n".join(blocks))


def compose(
    *,
    title: str,
    description: str,
    keywords: Sequence[str],
    author: str = "",
    author_name: str = "",
    source_url: str = "",
    platform: str = "",
    language: str = "en",
    source: str = "fallback",
    require_credit: bool = False,
    topic_tags: Optional[Sequence[str]] = None,
    original_title: str = "",
    license: str = "",
    license_url: str = "",
    source_credit: str = "",
    changes: str = "",
    stock_credit: str = "",
) -> GeneratedMetadata:
    """Apply YouTube limits, tags, hashtags and creator credit to raw copy.

    ``topic_tags``, when given, are the only source of hashtags. A clip passes
    its own topics, because the keywords also hold tags for the whole long video,
    which may be about something else. ``None`` uses the keywords.
    """
    tags = build_tags(keywords, author=(author or "").lstrip("@").strip())

    # A hashtag in a title is a link away from the video, and Shorts eligibility
    # is not based on one, so #Shorts stays in the description and the tags.
    clean_title = youtube_title(_SHORTS_IN_TITLE.sub("", title or ""))
    if not clean_title:
        clean_title = youtube_title(description) or "Watch this"

    # Not the built tags: they hold the creator's handle, which tidying can mangle.
    hashtags = _hashtags_from((keywords or []) if topic_tags is None else topic_tags)
    blocks = [" ".join([*hashtags, _SHORTS_HASHTAG])]
    credit = credit_block(
        author=author, author_name=author_name, source_url=source_url, platform=platform,
        require_credit=require_credit, original_title=original_title, license=license,
        license_url=license_url, source_credit=source_credit, changes=changes, stock_credit=stock_credit,
    )
    if credit:
        blocks.append(credit)

    # The body gives way, because the hashtags and the credit must always fit.
    tail = _strip_invalid("\n\n".join(blocks))
    body = re.sub(r"\s+", " ", _strip_invalid(description)).strip()
    body = _fit_bytes(body, _DESCRIPTION_MAX - len(tail.encode("utf-8")) - len("\n\n"))
    description_text = youtube_description(f"{body}\n\n{tail}")

    return GeneratedMetadata(
        title=clean_title,
        description=description_text,
        tags=tags,
        detected_language=language or "en",
        source=source,
    )


# ---------------------------------------------------------------------------
# Optional z-ai CLI provider
# ---------------------------------------------------------------------------
_NICHE_HINTS = {
    "general_viral": "general viral short-form content (any niche)",
    "tech": "tech, coding, AI, and programming content",
    "comedy": "comedy, pranks, fails, and life-hack content",
    "education": "educational explainers, how-tos, and life tips",
}

_SYSTEM = (
    "You are a YouTube Shorts metadata writer. You write click-worthy but "
    "not spammy titles, SEO-friendly descriptions, and relevant tags. You MUST "
    "respond in the same language as the source content. You MUST respond as a "
    "single minified JSON object with exactly these keys: title, description, "
    "tags. No other text."
)


def _user_prompt(*, source_title: str, source_desc: str, author: str,
                 platform: str, language: str, niche: str,
                 keywords: Sequence[str]) -> str:
    niche_hint = _NICHE_HINTS.get(niche, _NICHE_HINTS["general_viral"])
    return (
        f"Source platform: {platform}\n"
        f"Author: {author}\n"
        f"Detected language: {language}\n"
        f"Channel niche: {niche_hint}\n"
        f"Known keywords: {', '.join(keywords) or 'none'}\n\n"
        f"Source title: {source_title!r}\n"
        f"Source description: {source_desc[:1000]!r}\n\n"
        f"Generate YouTube Shorts metadata in {language}. The title must be "
        f"<= 80 characters, attention-grabbing, and faithful to the source. "
        f"The description should be 1-3 sentences. Tags must be lowercase, "
        f"1-3 words each, 5-10 items. Respond ONLY with the JSON."
    )


def _extract_json(text: str) -> Optional[dict]:
    """Pull the first JSON object out of a possibly chatty LLM response."""
    if not text:
        return None
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{[\s\S]*\}", text)
    if not match:
        return None
    try:
        parsed = json.loads(match.group(0))
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


def _call_llm(system_prompt: str, user_prompt: str) -> Optional[str]:
    """Call the z-ai CLI; return the assistant message, or None on any failure."""
    if not shutil.which("z-ai"):
        log.debug("z-ai CLI not on PATH; skipping LLM provider")
        return None
    try:
        proc = subprocess.run(
            ["z-ai", "chat", "--prompt", user_prompt, "--system", system_prompt],
            capture_output=True, text=True, timeout=settings.llm_timeout_sec,
        )
    except subprocess.TimeoutExpired:
        log.warning("z-ai CLI timed out after %ss", settings.llm_timeout_sec)
        return None
    except Exception as exc:
        log.warning("z-ai CLI error: %s", exc)
        return None
    if proc.returncode != 0:
        log.warning("z-ai CLI failed: %s", (proc.stderr or "")[-400:])
        return None
    # The CLI prefixes its JSON with status lines.
    start = proc.stdout.find("{")
    if start < 0:
        return None
    try:
        payload = json.loads(proc.stdout[start:])
    except json.JSONDecodeError:
        return None
    choices = payload.get("choices") or [{}]
    return (choices[0].get("message") or {}).get("content")


def llm_available() -> bool:
    """Whether the optional LLM provider can actually be used."""
    return bool(settings.use_llm_metadata and shutil.which("z-ai"))


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def generate_metadata(
    *,
    source_title: str = "",
    source_desc: str = "",
    author: str = "",
    author_name: str = "",
    platform: str = "",
    source_url: str = "",
    keywords: Sequence[str] | None = None,
    language: str = "",
    platform_title: str = "",
    platform_description: str = "",
    require_credit: bool = False,
    topic_tags: Optional[Sequence[str]] = None,
    **licensing: str,
) -> GeneratedMetadata:
    """Generate YouTube metadata for a video, preserving its source language.

    ``platform_title`` / ``platform_description`` are the source platform's own
    generated copy (for Snapchat, ``llmTitle`` / ``llmDescription``). They are
    preferred over calling out to an LLM ourselves: same job, already done, in
    the right language, for free.

    ``licensing`` goes to :func:`credit_block`.
    """
    keywords = list(keywords or [])
    language = language or detect_language(
        f"{platform_title or source_title} {platform_description or source_desc}"
    )
    shared = dict(
        author=author, author_name=author_name, source_url=source_url, platform=platform,
        language=language, require_credit=require_credit, topic_tags=topic_tags, **licensing,
    )

    # 1. The platform already wrote SEO copy for us.
    if platform_title or platform_description:
        return compose(
            title=platform_title or source_title,
            description=platform_description or source_desc,
            keywords=keywords, source="platform", **shared,
        )

    # 2. Ask the local LLM CLI, if there is one.
    if settings.use_llm_metadata:
        raw = _call_llm(
            _SYSTEM,
            _user_prompt(
                source_title=source_title, source_desc=source_desc,
                author=author, platform=platform, language=language,
                niche=settings.channel_niche, keywords=keywords,
            ),
        )
        data = _extract_json(raw or "") or {}
        title = str(data.get("title") or "").strip()
        description = str(data.get("description") or "").strip()
        if title:
            raw_tags = data.get("tags")
            if not isinstance(raw_tags, list):
                raw_tags = [raw_tags] if raw_tags else []
            return compose(
                title=title,
                description=description or source_desc,
                keywords=[*raw_tags, *keywords], source="llm", **shared,
            )

    # 3. Rule-based composition over whatever we have.
    return compose(
        title=source_title, description=source_desc,
        keywords=keywords, source="fallback", **shared,
    )


def _fallback_metadata(*, source_title: str, source_desc: str,
                       author: str, language: str) -> GeneratedMetadata:
    """Rule-based metadata. Retained as a stable entry point for tests."""
    return compose(
        title=source_title, description=source_desc, keywords=[],
        author=author, language=language, source="fallback",
    )
