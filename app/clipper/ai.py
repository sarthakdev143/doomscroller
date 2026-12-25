"""AI calls through the local OpenCode CLI, with the Claude CLI as the fallback.

OpenCode goes first, using whatever account it is linked to. When it fails or times out,
the call goes to Claude instead, and OpenCode is skipped for a while: one timeout costs
minutes, and a failing provider tends to stay down.

Claude Code is an agent too, so it gets the same treatment: no tools at all (its own or
MCP), no settings, skills or plugins, no saved session, an empty directory, and a system
prompt that replaces the agent's. Images go inside the message as data, so it never needs
to read a file.

OpenCode is a coding agent with shell access and the user's MCP servers. Video
transcripts are untrusted text, so a line in a video saying "run this command"
must not be able to do anything. Every call therefore runs on a private server
(the background service would ignore our config) with all tools denied, from an
empty directory, and with project config off. OpenCode roots its session in $PWD
rather than the real working directory, so PWD has to move too.

The message goes over stdin because a long transcript exceeds the argument limit,
and stdin must always be supplied or closed: with an inherited stdin the CLI
waits on it forever.

``CLIP_AI_BACKEND=api`` replaces both CLIs with an HTTP API, for hosts with no logged-in
CLI such as the SaaS: the Anthropic Messages API (``CLIP_AI_API_PROVIDER=anthropic``,
``ANTHROPIC_API_KEY``) or any OpenAI-compatible chat endpoint (``openai_compatible``, with
``CLIP_AI_API_BASE_URL``, ``CLIP_AI_API_KEY`` and ``CLIP_AI_API_MODEL``: Gemini's and Groq's
free tiers both work). The request carries the same system prompt and no tools, images
travel inline as base64, and every call's token usage is recorded through
:mod:`app.clipper.metering`. Where ``OPENCODE_API_KEY`` is set and the OpenCode CLI installed (the render runners), a
call no API route could serve goes on to the CLI's free models, as extra capacity.

A free tier's limits are per model (Groq names the model in its 429: "Rate limit reached for model X ... on tokens
per day"), so one model's daily budget covers a handful of jobs. Each call therefore walks a chain of routes
(``CLIP_AI_API_MODELS`` for text, ``CLIP_AI_API_VISION_MODELS`` for pictures; each entry a model, optionally on its own
OpenAI-compatible endpoint with its own key variable). Calls are balanced over the routes and over each model's keys
(:mod:`app.balance`, docs/balancing.md). A per-minute limit is waited out on the same model; a longer one rests that
key until its retry-after (across processes through ``BALANCE_STATE_FILE``), and the call moves to another key or
route. When every route is busy, :class:`AIBusy` says how long until the first frees: "the AI could
not answer now" must never read as "the AI judged and found nothing", which is what failed jobs as "no moments".
On Groq with no chain configured, the free providers follow Groq's own models (:data:`FREE_TEXT_ROUTES`), each
skipped until its key is set, and a call marked ``size=SMALL`` tries each provider's small models first.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Sequence

import httpx

from app import apikeys, balance
from app.config import settings
from app.metadata import _extract_json
from app.winproc import background_subprocess_kwargs

from . import metering

log = logging.getLogger(__name__)


class AIUnavailable(RuntimeError):
    """The AI is configured but gave no answer where one was required: a missing verdict, never a "no"."""


class AIBusy(AIUnavailable):
    """Every model the AI may use is at a rate limit, or its provider is down. ``retry_after_s`` is how long until the
    first of them should take requests again. A caller that can wait (a clip job) goes back to the queue for that long
    instead of cutting without the AI."""

    def __init__(self, retry_after_s: float, message: str = ""):
        try:
            wait = float(retry_after_s)
        except (TypeError, ValueError):
            wait = _BUSY_DEFAULT_SEC
        self.retry_after_s = max(1.0, wait) if math.isfinite(wait) else _BUSY_DEFAULT_SEC
        super().__init__(message or f"every AI model is at its limit; the first frees in {_span(self.retry_after_s)}")


def _span(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}h{minutes:02d}m" if hours else f"{minutes}m{secs:02d}s" if minutes else f"{secs}s"


LOCKDOWN_CONFIG = json.dumps({"permission": {"*": "deny"}, "tools": {"*": False}})
_CLAUDE_SYSTEM = ("You answer requests from a video-editing program. You have no tools and cannot run anything. "
                  "Reply with exactly what is asked, in the requested format, and nothing else.")
_IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
_OPENCODE_REST_SEC = 30 * 60
_opencode_down_until = 0.0
_state_lock = threading.Lock()
_model_down_until: dict[str, float] = {}
# The Claude CLI at its plan's usage limit: like an OpenCode model's cooldown, so a job can wait rather than go on
# without it.
_claude_busy_until = 0.0
_CLAUDE_LIMIT_RE = re.compile(r"usage limit|rate[_ -]?limit|limit reached|too many requests|overloaded|\b429\b|\b529\b",
                              re.IGNORECASE)
_last_provider = threading.local()
_COOLDOWN_ERROR_RE = re.compile(
    r"freeusagelimiterror|rate[_ -]?limit|too many requests|\b429\b|quota|provider\.no-route",
    re.IGNORECASE,
)
# A model refused outright (403) or gone (a free promotion ended): it will not come back within a job, so it rests a day.
_RETIRE_ERROR_RE = re.compile(
    r"\b403\b|forbidden|model[_ -]?not[_ -]?found|model unavailable|no longer (?:free|available|offered)"
    r"|free (?:model|period|promotion|trial)\b[^\n]{0,40}\b(?:ended|expired|over)",
    re.IGNORECASE,
)
_MODEL_RETIRE_SEC = 24 * 3600


def _safe_utf8(raw: object) -> str:
    if isinstance(raw, (bytes, bytearray, memoryview)):
        text = bytes(raw).decode("utf-8-sig", errors="replace")
    elif isinstance(raw, str):
        text = raw.lstrip("\ufeff")
    else:
        return ""
    return text.replace("\x00", "").encode("utf-8", errors="replace").decode("utf-8")


def _timeout() -> float:
    raw = getattr(settings, "clip_ai_timeout_sec", 120)
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return 120.0
    return max(1.0, val) if math.isfinite(val) else 120.0


def _resolve_cli(configured: str, name: str, fallbacks: Sequence[Path]) -> Optional[str]:
    configured = (configured or "").strip()
    if configured:
        expanded = str(Path(configured).expanduser())
        return shutil.which(expanded) or (expanded if os.path.isfile(expanded) else None)
    found = shutil.which(name)
    if found:
        return found
    for candidate in fallbacks:
        if candidate.is_file():
            return str(candidate)
    return None


_CMD_EXE_RE = re.compile(r'"%(?:~)?dp0%?[\\/]([^"\r\n]+?\.exe)"', re.IGNORECASE)
_CMD_JS_RE = re.compile(r'"%(?:~)?dp0%?[\\/]([^"\r\n]+?\.(?:c|m)?js)"', re.IGNORECASE)


def _unwrap_cmd_shim(path: Path) -> Optional[list[str]]:
    """Resolve an npm-style .cmd/.bat shim to its direct .exe or [node, .js] command so cmd.exe never truncates args."""
    if not path.is_file() or path.suffix.lower() not in {".cmd", ".bat"}:
        return None
    try:
        with path.open("rb") as fh:
            text = fh.read(4096).decode("utf-8", errors="replace")
    except OSError:
        return None
    m_exe = _CMD_EXE_RE.search(text)
    if m_exe:
        target = (path.parent / m_exe.group(1).replace("\\", "/")).resolve()
        if target.is_file():
            return [str(target)]
    m_js = _CMD_JS_RE.search(text)
    if m_js:
        target = (path.parent / m_js.group(1).replace("\\", "/")).resolve()
        if target.is_file():
            sibling = path.parent / "node.exe"
            node = str(sibling.resolve()) if sibling.is_file() else shutil.which("node")
            if node:
                return [node, str(target)]
    return None


def _command_prefix(binary: str) -> list[str]:
    """Build argv[0..] for ``binary``, unwrapping Windows .cmd shims and ``#!`` scripts."""
    if os.name == "nt":
        p = Path(binary)
        unwrapped = _unwrap_cmd_shim(p)
        if unwrapped:
            return unwrapped
        if p.is_file() and p.suffix.lower() not in {".exe", ".com", ".bat", ".cmd"}:
            try:
                with p.open("rb") as fh:
                    first = fh.readline(512)
                if first.startswith(b"#!"):
                    target = first[2:].decode("utf-8", errors="replace").strip()
                    if target:
                        if os.path.isfile(target):
                            return [target, binary]
                        parts = target.split()
                        if parts[0] in {"/usr/bin/env", "/bin/env"} and len(parts) > 1:
                            interp = shutil.which(parts[1]) or parts[1]
                            return [interp, *parts[2:], binary]
                        return [*parts, binary]
            except OSError:
                pass
    return [binary]


def opencode_path() -> Optional[str]:
    home = Path.home()
    appdata = Path(os.environ["APPDATA"]) if os.environ.get("APPDATA") else None
    fallbacks = [home / ".opencode" / "bin" / "opencode.exe", home / ".opencode" / "bin" / "opencode"]
    if appdata:
        fallbacks.append(appdata / "npm" / "opencode.cmd")
    return _resolve_cli(settings.opencode_bin, "opencode", fallbacks)


def claude_path() -> Optional[str]:
    if not settings.claude_fallback:
        return None
    home = Path.home()
    appdata = Path(os.environ["APPDATA"]) if os.environ.get("APPDATA") else None
    fallbacks = [home / ".local" / "bin" / "claude.exe", home / ".local" / "bin" / "claude"]
    if appdata:
        fallbacks.append(appdata / "npm" / "claude.cmd")
    return _resolve_cli(settings.claude_bin, "claude", fallbacks)


def backend() -> str:
    """"api" when CLIP_AI_BACKEND asks for an HTTP API, else "cli" (the owner's default)."""
    return "api" if str(getattr(settings, "clip_ai_backend", "") or "").strip().lower() == "api" else "cli"


ANTHROPIC, OPENAI_COMPATIBLE = "anthropic", "openai_compatible"


def api_provider() -> str:
    raw = str(getattr(settings, "clip_ai_api_provider", "") or "").strip().lower().replace("-", "_")
    return OPENAI_COMPATIBLE if raw in ("openai_compatible", "openai", "gemini", "groq") else ANTHROPIC


def _api_keys_raw() -> str:
    """The key setting as written: it may hold several keys, balanced (app/apikeys.py)."""
    generic = str(getattr(settings, "clip_ai_api_key", "") or "").strip()
    if api_provider() == ANTHROPIC:
        return generic or (settings.anthropic_api_key or "").strip()
    return generic


def _api_base() -> str:
    configured = str(getattr(settings, "clip_ai_api_base_url", "") or "").strip().rstrip("/")
    if configured:
        return configured
    return "https://api.anthropic.com" if api_provider() == ANTHROPIC else ""


def available() -> bool:
    if backend() == "api":
        return bool(_routes(vision=False)) or _opencode_extra()
    return opencode_path() is not None or claude_path() is not None


def _opencode_extra() -> bool:
    """Whether the api backend may overflow into the OpenCode CLI: the render runners install it and export
    OPENCODE_API_KEY (one key or several, balanced), which the CLI reads to reach the free models
    (docs/saas/ai-providers.md)."""
    return bool(_opencode_keys()) and opencode_path() is not None


# ---- HTTP API backends: the Anthropic Messages API, or any OpenAI-compatible chat endpoint
# (Gemini's and Groq's free tiers both speak it). One request per call, no tools, the same system
# prompt as the Claude CLI, images inline as base64, and every call's token usage metered.

_API_VERSION = "2026-10-21"
_API_MAX_TOKENS = 16000
_OPENAI_MAX_TOKENS = 8192
_API_RETRIES = 2
_API_MAX_WAIT_SEC = 30.0
_EFFORTS = {"low", "medium", "high", "xhigh", "max"}
# Models that take the server-side refusal fallback; a declined request is re-run on another model.
_FALLBACK_BETA = "server-side-fallback-2026-07-01"
_FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-fable-5-1", "claude-fable-5-2", "claude-sonnet-5-5"}


def _api_model(files: Sequence[str]) -> str:
    vision = str(getattr(settings, "clip_ai_api_vision_model", "") or "").strip()
    text = str(getattr(settings, "clip_ai_api_model", "") or "").strip()
    if not text and api_provider() == ANTHROPIC:
        # Cheapest current model: the owner runs on a zero budget. Name a bigger one in CLIP_AI_API_MODEL.
        text = "claude-haiku-5-5"
    if not files:
        return text
    # Every Claude model sees, so Anthropic may reuse the text model. An OpenAI-compatible text model
    # (gpt-oss on Groq) does not: sending it pictures fails every call, so no vision model means no call.
    return vision or (text if api_provider() == ANTHROPIC else "")


def can_see() -> bool:
    """Whether the AI in use can look at pictures (stock shots, frame strips, burned-in captions)."""
    if backend() == "api":
        return bool(_routes(vision=True)) or _opencode_extra()
    return available()


def _max_tokens(default: int) -> int:
    try:
        configured = int(getattr(settings, "clip_ai_api_max_tokens", 0) or 0)
    except (TypeError, ValueError):
        configured = 0
    return configured if configured > 0 else default


def _images(files: Sequence[str]) -> list[tuple[str, str]]:
    found = []
    for path in files:
        media = _IMAGE_TYPES.get(Path(path).suffix.lower())
        if media is None:
            raise ValueError(f"cannot send {Path(path).name} to the API: not an image")
        found.append((media, base64.b64encode(Path(path).read_bytes()).decode("ascii")))
    return found


def _api_content(prompt: str, files: Sequence[str]) -> list[dict]:
    content: list[dict] = [{"type": "image", "source": {"type": "base64", "media_type": media, "data": data}}
                           for media, data in _images(files)]
    content.append({"type": "text", "text": _safe_utf8(prompt)})
    return content


def _openai_content(prompt: str, files: Sequence[str]) -> object:
    if not files:
        return _safe_utf8(prompt)
    content: list[dict] = [{"type": "text", "text": _safe_utf8(prompt)}]
    content += [{"type": "image_url", "image_url": {"url": f"data:{media};base64,{data}"}}
                for media, data in _images(files)]
    return content


def _api_scrub(text: object, *more: str) -> str:
    out = str(text or "")
    raw = [(settings.anthropic_api_key or "").strip(), str(getattr(settings, "clip_ai_api_key", "") or "").strip(),
           *(str(k or "").strip() for k in more)]
    # Each key on its own as well as the whole value: a backup key must not survive the scrub.
    for key in sorted({*raw, *apikeys.parts_of(raw)}, key=len, reverse=True):
        if len(key) >= 3:
            out = out.replace(key, "[REDACTED]")
    return out


# A per-minute limit frees up within the minute, so its retry-after is honoured that long: capped at 30s, both retries
# could land before the minute turned and the call was lost.
_PER_MINUTE_RE = re.compile(r"per minute|\b[OTR]PM\b", re.IGNORECASE)
_PER_MINUTE_MAX_WAIT_SEC = 65.0


def _retry_wait(response: Optional[httpx.Response], attempt: int) -> float:
    try:
        wait = float(response.headers.get("retry-after", "")) if response is not None else 0.0
    except ValueError:
        wait = 0.0
    if not math.isfinite(wait) or wait <= 0:
        wait = 2.0 * (attempt + 1)
    try:
        per_minute = response is not None and response.status_code == 429 and bool(_PER_MINUTE_RE.search(response.text))
    except Exception:
        per_minute = False
    return min(_PER_MINUTE_MAX_WAIT_SEC if per_minute else _API_MAX_WAIT_SEC, wait)


def _anthropic_request(prompt: str, files: Sequence[str], model: str, key: str, base: str,
                       effort: str = "") -> tuple[str, dict, dict]:
    body: dict = {
        "model": model,
        "max_tokens": _max_tokens(_API_MAX_TOKENS),
        "system": _CLAUDE_SYSTEM,
        "messages": [{"role": "user", "content": _api_content(prompt, files)}],
    }
    if effort in _EFFORTS:
        body["output_config"] = {"effort": effort}
    headers = {"x-api-key": key, "anthropic-version": _API_VERSION, "content-type": "application/json"}
    if getattr(settings, "clip_ai_api_fallbacks", True) and model in _FALLBACK_MODELS:
        headers["anthropic-beta"] = _FALLBACK_BETA
        body["fallbacks"] = "default"
    return f"{base}/v1/messages", headers, body


def _anthropic_reply(data: dict) -> tuple[Optional[str], dict]:
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    counts = {"input_tokens": int(usage.get("input_tokens") or 0), "output_tokens": int(usage.get("output_tokens") or 0),
              "cache_read_input_tokens": int(usage.get("cache_read_input_tokens") or 0),
              "cache_creation_input_tokens": int(usage.get("cache_creation_input_tokens") or 0)}
    if data.get("stop_reason") == "refusal":
        log.warning("anthropic api declined the request (%s)", (data.get("stop_details") or {}).get("category"))
        return None, counts
    blocks = data.get("content") if isinstance(data.get("content"), list) else []
    text = "".join(str(b.get("text") or "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")
    return text.strip() or None, counts


def _openai_request(prompt: str, files: Sequence[str], model: str, key: str, base: str,
                    effort: str = "") -> tuple[str, dict, dict]:
    body = {
        "model": model,
        "max_tokens": _max_tokens(_OPENAI_MAX_TOKENS),
        "messages": [{"role": "system", "content": _CLAUDE_SYSTEM},
                     {"role": "user", "content": _openai_content(prompt, files)}],
    }
    if effort in _OPENAI_EFFORTS:
        body["reasoning_effort"] = effort
    headers = {"authorization": f"Bearer {key}", "content-type": "application/json"}
    return f"{base}/chat/completions", headers, body


def _configured_effort() -> str:
    return str(getattr(settings, "clip_ai_api_effort", "") or "").strip().lower()


# What an OpenAI-compatible API may be sent as reasoning_effort. Groq (docs, 2026-11-29): gpt-oss takes low | medium |
# high; qwen/qwen3.8-27b also takes none (no reasoning tokens at all) and default.
_OPENAI_EFFORTS = ("none", "default", "low", "medium", "high")
# One step down, per call, for a reply cut off while reasoning at an effort nobody chose for that model.
_LOWER_EFFORT = {"": "low", "default": "low", "medium": "low", "high": "low", "xhigh": "low", "max": "low",
                 "low": "none"}


def _effort_choice(vision: bool) -> tuple[str, bool]:
    """The effort a call starts from, and whether the operator chose it for the model the call goes to.

    CLIP_AI_API_EFFORT is the text model's. The vision model is another model with its own idea of effort: on Groq,
    gpt-oss answers at "low" while qwen3.8-27b, sent the same "low", spent all 1432 of its reply tokens reasoning and
    every frame-ranking call came back empty, so a source with no speech had no clips. So the vision model has its own
    CLIP_AI_API_VISION_EFFORT; unset, it starts from the text model's effort, which is then only a starting point."""
    text = _configured_effort()
    if vision:
        own = str(getattr(settings, "clip_ai_api_vision_effort", "") or "").strip().lower()
        return (own, True) if own else (text, False)
    return text, bool(text)


def _start_effort(base: str, model: str, effort: str, chosen: bool) -> tuple[str, bool]:
    """A route's effort (``_effort_choice`` for the configured model, its own entry's otherwise), with what this model
    has already been found to need when nobody chose for it."""
    if not chosen:
        if (base, model) in _reasoning_off_models:
            effort = "none"
        elif (base, model) in _low_effort_models and effort in ("", "default", "medium", "high", "xhigh", "max"):
            effort = "low"
    return effort, chosen


# A reasoning model left at its provider's default effort can spend the whole reply budget thinking: Groq's gpt-oss-120b
# at its default "medium" used 2046 of 2048 tokens on reasoning for the moment-picking prompt and answered nothing, so a
# talk produced no clips. When that happens at an effort nobody chose for that model, the call is asked again one step
# lower ("low", then "none", which turns reasoning off), and so is every later call to that model. An effort the
# operator chose for a model is never overridden.
_low_effort_models: set[tuple[str, str]] = set()
_reasoning_off_models: set[tuple[str, str]] = set()  # accepted "none" after being cut off at "low"
_reasoning_required: set[tuple[str, str]] = set()  # refused "none" (gpt-oss): never sent it again


def _cut_short(data: dict) -> tuple[bool, int]:
    """(the reply stopped at the token budget, reasoning tokens it spent) for an OpenAI-compatible reply."""
    choices = data.get("choices") if isinstance(data.get("choices"), list) else []
    finish = choices[0].get("finish_reason") if choices and isinstance(choices[0], dict) else None
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    details = usage.get("completion_tokens_details") if isinstance(usage.get("completion_tokens_details"), dict) else {}
    try:
        reasoning = int(details.get("reasoning_tokens") or 0)
    except (TypeError, ValueError):
        reasoning = 0
    return finish == "length", reasoning


def _openai_reply(data: dict) -> tuple[Optional[str], dict]:
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    counts = {"input_tokens": int(usage.get("prompt_tokens") or 0), "output_tokens": int(usage.get("completion_tokens") or 0)}
    choices = data.get("choices") if isinstance(data.get("choices"), list) else []
    message = choices[0].get("message") if choices and isinstance(choices[0], dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):
        content = "".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
    if choices and isinstance(choices[0], dict) and choices[0].get("finish_reason") == "content_filter":
        log.warning("%s declined the request", api_provider())
        return None, counts
    text = str(content or "").strip()
    return text or None, counts


# ---- routes: the models a call may use, in order, each on its own endpoint and key when it names them ----------

# Groq's current models (console.groq.com/docs/models and docs/rate-limits, read 2026-12-02). Its limits are kept per
# model: a 429 names the model whose budget ran out, and each model ID has its own row (gpt-oss-120b, gpt-oss-20b and
# qwen3.8-27b on the free plan: 30 RPM, 1K RPD, 8K TPM, 200K TPD each). So a job that exhausted one model's daily
# tokens can go on with the next. qwen3.8-27b stays out of the text chain because it is the vision budget; the Llama
# models and muse-spark-open are Enterprise-only now, so they are not listed.
GROQ_TEXT_MODELS = ("openai/gpt-oss-120b", "openai/gpt-oss-20b")
GROQ_SMALL_MODELS = frozenset({"openai/gpt-oss-20b"})
GROQ_VISION_MODELS = ("qwen/qwen3.8-27b",)
# A task-size hint (ask(..., size=SMALL)): a short, simple judgement (a yes/no, a hook rewrite) that a provider's small
# model answers as well as its large one. It goes to each provider's "size": "small" routes first, so the large models'
# daily budgets are left for picking and editing. Providers keep their order, which weights the balancing.
SMALL = "small"
# The free providers after Groq, each skipped while its key is unset (docs/saas/ai-providers.md has the sign-up links,
# free limits and the docs each line was read from, 2026-12-02). Ordered by quality, then by how much each gives a day:
# Gemini's free tier (per-model limits), Cloudflare Workers AI (10,000 Neurons a day for the whole account, about 38
# gpt-oss-120b calls or 120 gemma-4 calls), and OpenRouter's free models (50 requests a day for the whole account).
GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/openai"
CLOUDFLARE_BASE = "https://api.cloudflare.com/client/v4/accounts/{cloudflare_account_id}/ai/v1"
OPENROUTER_BASE = "https://openrouter.ai/api/v1"
_GEMINI = {"base_url": GEMINI_BASE, "key_env": "GEMINI_API_KEY"}
_CLOUDFLARE = {"base_url": CLOUDFLARE_BASE, "key_env": "CLOUDFLARE_AI_API_KEY"}
_OPENROUTER = {"base_url": OPENROUTER_BASE, "key_env": "OPENROUTER_API_KEY"}
# Gemini: the models the live key answered on 2026-12-01 (3.8-flash returned 503 and Gemini 4 is not on the free tier).
FREE_TEXT_ROUTES = (
    {"model": "gemini-3.6-flash", **_GEMINI},
    {"model": "gemini-3.5-flash-lite", "size": SMALL, **_GEMINI},
    {"model": "@cf/openai/gpt-oss-120b", **_CLOUDFLARE},
    {"model": "@cf/google/gemma-4-26b-a4b-it", "size": SMALL, **_CLOUDFLARE},
    {"model": "nvidia/nemotron-3-ultra-550b-a55b:free", **_OPENROUTER},
)
FREE_VISION_ROUTES = (
    {"model": "gemini-3.6-flash", **_GEMINI},
    {"model": "gemini-3.5-flash-lite", "size": SMALL, **_GEMINI},
    {"model": "@cf/google/gemma-4-26b-a4b-it", "size": SMALL, **_CLOUDFLARE},
    {"model": "google/gemma-4-31b-it:free", **_OPENROUTER},
)
_CLOUDFLARE_ACCOUNT_RE = re.compile(r"^[0-9a-f]{32}$")
# An entry may name the variable holding its key, never an arbitrary one: a typo must not send SAAS_SECRET_KEY or an
# OAuth secret to a third party.
_KEY_ENV_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,62}_API_KEY$")
_DEFAULT_KEY_ENV = "CLIP_AI_API_KEY"


@dataclass(frozen=True)
class Route:
    model: str
    base: str
    provider: str
    keys: str = field(repr=False)  # the key variable's value (it may hold backups); never logged
    key_env: str = _DEFAULT_KEY_ENV
    effort: str = ""
    effort_chosen: bool = False
    primary: bool = False  # the configured CLIP_AI_API_MODEL / CLIP_AI_API_VISION_MODEL
    small: bool = False  # a SMALL task tries it before its provider's other models

    @property
    def ident(self) -> str:
        """Which budget this route spends: one model on one endpoint for one account (its first key, hashed)."""
        first = (apikeys.parse(self.keys) or [""])[0]
        return f"{self.base}|{self.model}|{hashlib.sha256(first.encode('utf-8')).hexdigest()[:12]}"


def _is_groq(base: str) -> bool:
    return "://api.groq.com" in base.lower()


def _chain_entries(vision: bool) -> list[dict]:
    """CLIP_AI_API_MODELS / CLIP_AI_API_VISION_MODELS: comma-separated models, or a JSON list whose items are a model
    name or {"model", "base_url", "key_env", "effort", "size"}."""
    raw = str(getattr(settings, "clip_ai_api_vision_models" if vision else "clip_ai_api_models", "") or "").strip()
    if not raw:
        return []
    if raw.startswith("["):
        try:
            items = json.loads(raw)
        except ValueError:
            _warn_once(f"chain:{vision}", "%s is not valid JSON; using the single configured model",
                       "CLIP_AI_API_VISION_MODELS" if vision else "CLIP_AI_API_MODELS")
            return []
    else:
        items = raw.split(",")
    out = []
    for item in items if isinstance(items, list) else []:
        if isinstance(item, str) and item.strip():
            out.append({"model": item.strip()})
        elif isinstance(item, dict):
            out.append(item)
    return out


_warned: set[str] = set()


def _warn_once(tag: str, message: str, *args: object) -> None:
    if tag not in _warned:
        _warned.add(tag)
        log.warning(message, *args)


def _env_value(name: str) -> str:
    """A key variable: the environment first (the SaaS exports its env file there), then the app's own setting of
    that name, then the owner's .env, which pydantic reads without exporting."""
    value = os.environ.get(name, "").strip()
    if value:
        return value
    value = str(getattr(settings, name.lower(), "") or "").strip()
    if value:
        return value
    env_file = settings.model_config.get("env_file") if hasattr(settings, "model_config") else None
    if env_file and os.path.isfile(str(env_file)):
        try:
            from dotenv import dotenv_values

            return str(dotenv_values(str(env_file)).get(name) or "").strip()
        except Exception:  # an unreadable .env only means no key from it
            return ""
    return ""


def _routes(vision: bool) -> list[Route]:
    """The routes a call may take, in order. Without a configured chain: the configured model, then (on Groq) Groq's
    other current models of that kind and the free providers after it. Routes whose key is empty are left out."""
    provider, base, keys = api_provider(), _api_base(), _api_keys_raw()
    primary = _api_model(("frame.jpg",) if vision else ())
    entries = _chain_entries(vision)
    if not entries:
        if not primary:
            return []
        names = [primary]
        groq = provider == OPENAI_COMPATIBLE and _is_groq(base)
        if groq:
            names += [m for m in (GROQ_VISION_MODELS if vision else GROQ_TEXT_MODELS) if m not in names]
        entries = [{"model": name, **({"size": SMALL} if groq and name in GROQ_SMALL_MODELS else {})}
                   for name in names]
        if groq:
            entries += FREE_VISION_ROUTES if vision else FREE_TEXT_ROUTES
    routes: list[Route] = []
    seen: set[str] = set()
    for entry in entries:
        model = str(entry.get("model") or "").strip()
        own_base = str(entry.get("base_url") or "").strip().rstrip("/")
        key_env = str(entry.get("key_env") or "").strip()
        if not model:
            continue
        if "{cloudflare_account_id}" in own_base:
            account = str(getattr(settings, "clip_ai_cloudflare_account_id", "") or "").strip().lower()
            if not _CLOUDFLARE_ACCOUNT_RE.match(account):
                if account:
                    _warn_once("cf-account", "AI route %s skipped: CLIP_AI_CLOUDFLARE_ACCOUNT_ID is not a 32-character "
                                             "account ID", model)
                continue  # no account ID, no Cloudflare: like an entry whose key is unset
            own_base = own_base.replace("{cloudflare_account_id}", account)
        if own_base and not own_base.lower().startswith("https://"):
            _warn_once(f"base:{own_base}", "AI route %s skipped: its base_url must be https", model)
            continue
        if key_env and (not _KEY_ENV_RE.match(key_env) or key_env.startswith("SAAS_")):
            _warn_once(f"env:{key_env}", "AI route %s skipped: key_env must name a *_API_KEY variable", model)
            continue
        if own_base and not key_env:
            _warn_once(f"nokey:{own_base}", "AI route %s skipped: an entry with its own base_url names its key_env", model)
            continue
        route_keys = _env_value(key_env) if key_env and key_env != _DEFAULT_KEY_ENV else keys
        route_base = own_base or base
        if not route_keys or not route_base:
            continue
        is_primary = not own_base and model == primary
        if str(entry.get("effort") or "").strip():
            effort, chosen = str(entry["effort"]).strip().lower(), True
        elif is_primary:
            effort, chosen = _effort_choice(vision)
        else:
            effort, chosen = "", False  # another model: its own idea of effort, stepped down if it reasons itself out
        route = Route(model=model, base=route_base, provider=OPENAI_COMPATIBLE if own_base else provider,
                      keys=route_keys, key_env=key_env or _DEFAULT_KEY_ENV, effort=effort, effort_chosen=chosen,
                      primary=is_primary, small=str(entry.get("size") or "").strip().lower() == SMALL)
        if route.ident not in seen:
            seen.add(route.ident)
            routes.append(route)
    return routes


def route_keys() -> list[str]:
    """Every key the configured routes use, for log scrubbing."""
    found: list[str] = []
    for vision in (False, True):
        for route in _routes(vision):
            found += [k for k in apikeys.parse(route.keys) if k not in found]
    return found


# ---- capacity: which routes are at a limit, and until when ---------------------------------------------------------
# Kept in app/balance.py (shared across processes through BALANCE_STATE_FILE): each model is a pool of its keys
# ("ai:<model>"), and a key at a limit rests there alone. A route is busy while every one of its keys rests.

_BUSY_DEFAULT_SEC = 120.0  # a limit or outage that names no wait
_OUTAGE_SEC = 60.0  # a route that kept failing with 5xx or no connection rests this long
_DEAD_MODEL_SEC = 6 * 3600.0  # a model this key cannot use (missing, retired, no access)
_busy_lock = threading.Lock()
_route_dead: dict[str, float] = {}  # route ident -> monotonic time to try again; misconfiguration, never "busy"


def _key_pool(route: Route) -> str:
    """The balance pool of this model's keys: limits are per model and account."""
    return f"ai:{route.model}"


def _refused_pool(route: Route) -> str:
    """Keys the endpoint refused (401/403): tried last, never counted as busy, so a fixed key works on the next call."""
    return f"ai-refused:{route.key_env}"


def _mark_dead(route: Route, seconds: float) -> None:
    with _busy_lock:
        _route_dead[route.ident] = time.monotonic() + seconds


def _route_state(route: Route) -> tuple[bool, float]:
    """(usable at all, seconds until one of its keys is free of its limit)."""
    with _busy_lock:
        if _route_dead.get(route.ident, 0.0) > time.monotonic():
            return False, 0.0
    return True, balance.wait(_key_pool(route), apikeys.parse(route.keys))


def busy_for(*, vision: bool = False) -> float:
    """Seconds until a model this kind of call may use should take requests again; 0 when one may now (or when none
    is configured, which is not "busy")."""
    if backend() != "api":
        return _cli_busy_for()
    states = [_route_state(r) for r in _routes(vision)]
    waits = [left for usable, left in states if usable]
    return min(waits) if waits and all(w > 0 for w in waits) else 0.0


def capacity_wait() -> float:
    """Seconds a clip job should wait before it starts: its text AI must be free, and its vision AI too when there is
    one (every job's caption check and stock-shot judging look at pictures). 0 to go ahead."""
    if not available():
        return 0.0
    wait = busy_for()
    if backend() == "api" and can_see():
        wait = max(wait, busy_for(vision=True))
    return wait


def require_capacity() -> None:
    """Raise :class:`AIBusy` before any work is spent on a job the AI cannot serve now."""
    wait = capacity_wait()
    if wait > 0:
        raise AIBusy(wait)


def reset_capacity() -> None:
    """Forget every limit and dead route (tests)."""
    global _claude_busy_until
    with _busy_lock:
        _route_dead.clear()
    balance.reset()
    with _state_lock:
        _claude_busy_until = 0.0
        _model_down_until.clear()


class _RouteDown(Exception):
    """This route cannot answer now; the call moves to the next one. ``busy`` is a limit or outage (counted for
    AIBusy); otherwise the route is unusable with this key (a missing model, refused keys). ``refused``: the endpoint
    refused every key, so no other model behind the same endpoint and keys will take them either."""

    def __init__(self, seconds: float, why: str, *, busy: bool = True, refused: bool = False):
        super().__init__(why)
        self.seconds, self.why, self.busy, self.refused = seconds, why, busy, refused


_PER_DAY_RE = re.compile(r"per[ -]day|\b[TR]PD\b|\bASD\b|PerDay|daily", re.IGNORECASE)
# A daily limit that names no wait (OpenRouter's "free-models-per-day", Cloudflare's daily Neurons) rests the route
# this long rather than the 2 minutes of an unnamed limit: asking again every 2 minutes only collects refusals.
_DAILY_DEFAULT_SEC = 3600.0
# Groq and OpenAI: "Please try again in 9m38.4s"; Gemini: "Please retry in 41.3s" or "retryDelay": "41s".
_TRY_AGAIN_RE = re.compile(r"(?:(?:try again|retry)(?: after)? in|retryDelay\W+)\s*((?:\d+(?:\.\d+)?(?:ms|h|m|s)\s*)+)",
                           re.IGNORECASE)
_SPAN_PART_RE = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)", re.IGNORECASE)
_DEAD_MODEL_RE = re.compile(
    r"model_not_found|model_decommissioned|model[^.\n]{0,80}?(?:does not exist|not found|decommissioned|"
    r"no longer supported|not have access|not available|terms acceptance)", re.IGNORECASE)


def _response_text(response: Optional[httpx.Response]) -> str:
    if response is None:
        return ""
    try:
        return response.text or ""
    except Exception:
        return ""


def _limit_wait(response: httpx.Response) -> float:
    """How long a 429 says to wait: its retry-after header, else "try again in 9m38.4s" in the message; 0 if neither."""
    try:
        wait = float(response.headers.get("retry-after", ""))
    except (TypeError, ValueError):
        wait = 0.0
    if math.isfinite(wait) and wait > 0:
        return wait
    try:
        # OpenRouter: X-RateLimit-Reset, the time the limit lifts in milliseconds since the epoch.
        reset = float(response.headers.get("x-ratelimit-reset", "")) / 1000.0 - time.time()
    except (TypeError, ValueError):
        reset = 0.0
    if math.isfinite(reset) and 0 < reset <= 2 * 86400:
        return reset
    match = _TRY_AGAIN_RE.search(_response_text(response))
    if not match:
        return 0.0
    units = {"h": 3600.0, "m": 60.0, "s": 1.0, "ms": 0.001}
    return sum(float(n) * units[u.lower()] for n, u in _SPAN_PART_RE.findall(match.group(1)))


def _dead_model(response: httpx.Response) -> bool:
    """A model this key cannot use: missing, retired, or without access (a limited preview)."""
    return response.status_code == 404 or (response.status_code in (400, 403)
                                           and bool(_DEAD_MODEL_RE.search(_response_text(response))))


def _ask_api(prompt: str, *, files: Sequence[str] = (), size: str = "") -> Optional[str]:
    """One HTTP API call through the route chain. None on a refusal, an empty or unusable reply, or a request no
    route will take; raises :class:`AIBusy` when every route is at a limit or down."""
    if not files:
        return _ask_api_with(prompt, (), size=size)
    with tempfile.TemporaryDirectory(prefix="clipper-ai-", ignore_cleanup_errors=True) as sheets_dir:
        return _ask_api_with(prompt, files, sheets_dir, size=size)


def _sized(routes: list[Route], size: str) -> list[Route]:
    """The routes in the order a task of this size tries them: a SMALL task takes each provider's small models before
    its large ones, every provider staying where the chain puts it; any other task keeps the chain's order."""
    if size != SMALL:
        return routes
    place: dict[str, int] = {}
    for index, route in enumerate(routes):
        place.setdefault(route.base, index)
    return sorted(routes, key=lambda route: (place[route.base], not route.small))


# Some vision models take only a few pictures per request: Groq's answered the eight-frame caption check with
# "Too many images provided. This model supports up to 3 images", which silently cost every job its caption check
# and every no-speech source its AI ranking. The cap is learned from that refusal, per endpoint and model, and from
# then on the pictures travel combined into that many numbered sheets, in order, so no caller has to know it.
_IMAGE_CAP_RE = re.compile(r"supports?\s+(?:up\s+to|at\s+most|a\s+maximum\s+of)\s+(\d+)\s+images?", re.IGNORECASE)
_image_caps: dict[tuple[str, str], int] = {}
_SHEET_MAX_SIDE = 2048
_SHEET_GAP = 8


def _image_cap(response: httpx.Response) -> Optional[int]:
    """The per-request picture limit a 400 names, or None when the error is about something else."""
    try:
        text = response.text or ""
    except Exception:
        return None
    match = _IMAGE_CAP_RE.search(text)
    cap = int(match.group(1)) if match else 0
    return cap if cap >= 1 else None


def _combine_images(files: Sequence[str], cap: int, out_dir: str) -> list[str]:
    """Pack ``files`` into at most ``cap`` JPEG sheets, keeping their order. Each picture is labelled with its number
    (1-based, across all sheets) in its top-left corner. Raises OSError/ValueError on an unreadable picture."""
    from PIL import Image, ImageDraw, ImageFont, UnidentifiedImageError

    total = len(files)
    per = -(-total // cap)  # ceil: consecutive groups, so numbering and order survive
    sheets: list[str] = []
    for start in range(0, total, per):
        pictures = []
        try:
            for path in files[start:start + per]:
                with Image.open(path) as img:
                    pictures.append(img.convert("RGB"))
        except UnidentifiedImageError as exc:
            raise ValueError(f"cannot combine {Path(path).name}: not an image") from exc
        cell_w, cell_h = max(p.width for p in pictures), max(p.height for p in pictures)
        # Frame strips are already a row of frames: stack them. Single frames go in a near-square grid.
        columns = 1 if cell_w >= 2.5 * cell_h else math.ceil(math.sqrt(len(pictures)))
        rows = math.ceil(len(pictures) / columns)
        sheet = Image.new("RGB", (columns * cell_w + (columns - 1) * _SHEET_GAP,
                                  rows * cell_h + (rows - 1) * _SHEET_GAP), (0, 0, 0))
        draw = ImageDraw.Draw(sheet)
        size = max(18, min(cell_w, cell_h) // 7)
        font = ImageFont.load_default(size=size)
        for offset, picture in enumerate(pictures):
            left = (offset % columns) * (cell_w + _SHEET_GAP)
            top = (offset // columns) * (cell_h + _SHEET_GAP)
            sheet.paste(picture, (left, top))
            label = str(start + offset + 1)
            box = draw.textbbox((0, 0), label, font=font)
            pad = max(4, size // 4)
            draw.rectangle((left, top, left + box[2] + 2 * pad, top + box[3] + 2 * pad), fill=(0, 0, 0))
            draw.text((left + pad, top + pad), label, fill=(255, 230, 0), font=font)
        if max(sheet.size) > _SHEET_MAX_SIDE:
            scale = _SHEET_MAX_SIDE / max(sheet.size)
            sheet = sheet.resize((max(1, round(sheet.width * scale)), max(1, round(sheet.height * scale))),
                                 Image.Resampling.LANCZOS)
        out = os.path.join(out_dir, f"sheet_{len(sheets) + 1}.jpg")
        sheet.save(out, format="JPEG", quality=88)
        sheets.append(out)
    return sheets


def _fit_images(prompt: str, files: Sequence[str], cap: int, out_dir: str) -> tuple[str, list[str]]:
    sheets = _combine_images(files, cap, out_dir)
    note = (f"\n\n(Upload limit: the {len(files)} pictures arrive combined into {len(sheets)} "
            f"image{'s' if len(sheets) != 1 else ''}. Each picture is labelled with its number, 1 to {len(files)}, "
            "in its top-left corner, in the original order. Treat each numbered picture as one attached image.)")
    return f"{prompt.rstrip()}{note}", sheets


def _ask_api_with(prompt: str, files: Sequence[str], sheets_dir: str = "", *, size: str = "") -> Optional[str]:
    """Try the routes for this kind of call until one answers. They are balanced (app/balance.py, pools "ai-text" and
    "ai-vision"): an answer costs a route its place in the size-sorted chain (1 for the first, 2 for the second ...),
    so the best routes carry most calls without draining first. A full-size task stays on the large models while one
    answers, a SMALL task on the small ones. A route at a limit or down is skipped; when every
    route is, the call raises :class:`AIBusy` with the shortest wait among them."""
    waits: list[float] = []
    refused: set[tuple[str, str]] = set()  # (endpoint, keys) that refused every key, for every model behind them
    chain = _sized(_routes(bool(files)), size)
    pool = "ai-vision" if files else "ai-text"
    by_ident = {route.ident: (place, route) for place, route in enumerate(chain, 1)}
    # Balancing never lowers quality: a full-size task is balanced over the large models only, and reaches a small one
    # only when every large route is resting; a SMALL task is balanced over the small models, then the large ones.
    small = [r.ident for r in chain if r.small]
    large = [r.ident for r in chain if not r.small]
    tiers = [small, large] if size == SMALL else [large, small]
    for ident in [ident for tier in tiers for ident in balance.order(pool, tier)]:
        place, route = by_ident[ident]
        if (route.base, route.keys) in refused:
            continue
        usable, left = _route_state(route)
        if not usable:
            continue
        if left > 0:
            waits.append(left)
            continue
        try:
            reply = _ask_route(route, prompt, files, sheets_dir)
            balance.record(pool, ident, units=place)
            return reply
        except _RouteDown as down:
            if down.refused:
                refused.add((route.base, route.keys))
            if down.busy:
                waits.append(max(1.0, down.seconds))
            elif down.seconds > 0:
                _mark_dead(route, down.seconds)
            log.warning("%s api: %s %s%s", route.provider, route.model, down.why,
                        f"; skipping it for {_span(down.seconds)}" if down.seconds > 0 else "")
    if waits:
        raise AIBusy(min(waits))
    return None


def _ask_route(route: Route, prompt: str, files: Sequence[str], sheets_dir: str = "") -> Optional[str]:
    """One call on one route. Returns the reply, or None for a refusal, an empty or unusable reply or a request this
    model will not take; raises _RouteDown when the route is at a limit, down, or unusable with its key."""
    raw_keys, base, provider, model = route.keys, route.base, route.provider, route.model
    pool, refused_pool = _key_pool(route), _refused_pool(route)
    # This model's keys, least used first and those at a limit after; keys the endpoint refused go last of all.
    keys = sorted(balance.order(pool, apikeys.parse(raw_keys)), key=lambda k: balance.wait(refused_pool, [k]) > 0)
    key = keys[0] if keys else ""
    tried = {key}
    if not key or not base or not model:
        return None
    build, parse = ((_anthropic_request, _anthropic_reply) if provider == ANTHROPIC
                    else (_openai_request, _openai_reply))
    effort, effort_chosen = _start_effort(base, model, route.effort, route.effort_chosen)
    sent = list(files)
    try:
        cap = _image_caps.get((base, model))
        if cap and len(files) > cap:
            sent_prompt, sent = _fit_images(prompt, files, cap, sheets_dir)
        else:
            sent_prompt = prompt
        url, headers, body = build(sent_prompt, sent, model, key, base, effort)
    except (OSError, ValueError) as exc:
        log.warning("%s api: %s", provider, exc)
        return None
    reply_cap = _reply_caps.get((base, model))
    if reply_cap and isinstance(body.get("max_tokens"), int) and body["max_tokens"] > reply_cap:
        body["max_tokens"] = reply_cap
    timeout = httpx.Timeout(_timeout(), connect=15)

    def spent(ok: bool, counts: Optional[dict] = None, served_by: str = "", **extra) -> None:
        metering.record("llm", provider=provider, model=served_by or model, ok=ok, images=len(sent),
                        **{"input_tokens": 0, "output_tokens": 0, **(counts or {}), **extra})

    def rest_all() -> float:
        """The endpoint is down for every key: each rests _OUTAGE_SEC, which is the route's wait."""
        for k in keys:
            balance.penalize(pool, k, 503, seconds=_OUTAGE_SEC)
        return _OUTAGE_SEC

    shrunk = lowered = False
    attempt = 0
    chain = "CLIP_AI_API_VISION_MODELS" if files else "CLIP_AI_API_MODELS"
    effort_setting = (("CLIP_AI_API_VISION_EFFORT" if files else "CLIP_AI_API_EFFORT") if route.primary
                      else f"an effort on its entry in {chain}")
    cut_off_text: Optional[str] = None
    # One-time adjustments (a smaller reply budget, combined pictures, a lower reasoning effort) are re-asked without
    # using up a retry; only transient failures (network, 408/409/429, 5xx) count against _API_RETRIES.
    while True:
        try:
            response = httpx.post(url, json=body, headers=headers, timeout=timeout)
        except httpx.HTTPError as exc:
            if attempt < _API_RETRIES:
                time.sleep(_retry_wait(None, attempt))
                attempt += 1
                continue
            spent(False)
            raise _RouteDown(rest_all(), f"could not be reached ({type(exc).__name__})")
        status = response.status_code
        if _dead_model(response) or status == 402:
            # Missing, retired, not open to this account (a limited preview) or only on a paid plan (402): the key is
            # fine, the model is not, so the call moves on.
            spent(False)
            raise _RouteDown(_DEAD_MODEL_SEC, f"is not available to this key (HTTP {status})", busy=False)
        if status in apikeys.REFUSED_STATUSES:
            # A revoked or mistyped key: the next key in the setting, if there is one, gets the same request.
            balance.penalize(refused_pool, key, status)
            spare = next((k for k in keys if k not in tried), "")
            if spare:
                log.warning("%s api refused %s (HTTP %s); trying %s", provider, apikeys.label(key, raw_keys), status,
                            apikeys.label(spare, raw_keys))
                key = spare
                tried.add(key)
                _, headers, _ = build(sent_prompt, sent, model, key, base, effort)
                continue
            # Not busy: a refused key is only tried last, and a fixed key must work on the next call.
            spent(False)
            raise _RouteDown(0.0, f"refused every key in {route.key_env} (HTTP {status})", busy=False, refused=True)
        elif status == 200:
            balance.record(pool, key)
            if balance.wait(refused_pool, [key]) > 0:
                balance.record(refused_pool, key, units=0)  # a fixed key: no longer tried last
        smaller = _fitted_max_tokens(response, body.get("max_tokens")) if status in (413, 429) else None
        if smaller and not shrunk:
            # Groq reserves the reply budget against its per-minute token limit, so a request can be "too
            # large" with a short prompt. Ask for a smaller reply once, instead of failing every call.
            log.info("%s api: reply budget %s is over the per-minute limit; retrying with %s",
                     provider, body.get("max_tokens"), smaller)
            body["max_tokens"], shrunk = smaller, True
            if _output_limit(response):
                # A limit on reply tokens alone holds for every later call to this model, so they start there
                # instead of each paying a refused request first.
                _reply_caps[(base, model)] = smaller
            continue
        cap = _image_cap(response) if status == 400 and len(sent) > 1 else None
        if cap and len(sent) > cap and len(files) > cap:
            _image_caps[(base, model)] = cap
            log.warning("%s api: %s takes at most %d picture%s per request; sending the %d combined into numbered "
                        "sheets from now on", provider, model, cap, "" if cap == 1 else "s", len(files))
            try:
                sent_prompt, sent = _fit_images(prompt, files, cap, sheets_dir)
                url, headers, fitted = build(sent_prompt, sent, model, key, base, effort)
            except (OSError, ValueError) as exc:
                log.warning("%s api: %s", provider, exc)
                spent(False)
                return None
            kept = {name: body[name] for name in ("max_tokens", "reasoning_effort") if name in body}
            body = {**fitted, **kept}
            continue
        if status == 429 and not smaller:
            # Classified by how long it asks to wait, not by one provider's wording: up to about a minute is a
            # per-minute limit, waited out on this model (twice at most), never a reason to spend the next model's
            # budget. Longer, or a named daily limit, means this model is spent for now: the call moves on.
            wait = _limit_wait(response)
            daily = bool(_PER_DAY_RE.search(_response_text(response)))
            if not daily and wait <= _PER_MINUTE_MAX_WAIT_SEC and attempt < _API_RETRIES:
                time.sleep(wait if wait > 0 else 2.0 * (attempt + 1))
                attempt += 1
                continue
            spent(False, rate_limited=True)
            # Only this key rests: another key (another account) of the same model may still take the call.
            rest = balance.penalize(pool, key, 429, seconds=wait if wait > 0 else _DAILY_DEFAULT_SEC if daily
                                    else _BUSY_DEFAULT_SEC)
            spare = next((k for k in keys if k not in tried and balance.wait(pool, [k]) <= 0), "")
            if spare:
                log.warning("%s api: %s %s is at its limit; trying %s", provider, model, apikeys.label(key, raw_keys),
                            apikeys.label(spare, raw_keys))
                key, attempt = spare, 0
                tried.add(key)
                _, headers, _ = build(sent_prompt, sent, model, key, base, effort)
                continue
            # The soonest of this key's rest and the other keys' (a refused key is no limit, so it does not count).
            others = [k for k in keys if k != key and balance.wait(pool, [k]) > 0]
            raise _RouteDown(min(rest, balance.wait(pool, others)) if others else rest,
                             "is at its daily limit" if daily else "is at its rate limit")
        if (status in (408, 409) or status >= 500) and attempt < _API_RETRIES:
            time.sleep(_retry_wait(response, attempt))
            attempt += 1
            continue
        if status in (408, 409) or status >= 500:
            spent(False)
            raise _RouteDown(rest_all(), f"is unavailable (HTTP {status})")
        try:
            data = response.json()
        except ValueError:
            data = None
        if status != 200 or not isinstance(data, dict):
            error = data.get("error") if isinstance(data, dict) else None
            detail = error.get("message") if isinstance(error, dict) else (error or "")
            log.warning("%s api returned %s: %s", provider, status, _api_scrub(str(detail)[:300], raw_keys))
            spent(False)
            if status == 400 and lowered and body.get("reasoning_effort") == "none":
                # The model will not run without reasoning (gpt-oss): never ask it to again, and hand back the reply
                # that was cut off, as if no step had been tried, so ask_json's stricter retry still gets its chance.
                _reasoning_required.add((base, model))
                return cut_off_text
            return None
        text, counts = parse(data)
        served = str(data.get("model") or "")
        truncated, reasoning = _cut_short(data) if provider != ANTHROPIC else (False, 0)
        if lowered:
            # Remembered only once the provider has accepted the lower effort for this model: one that refuses the
            # parameter must not have every later call sent with it.
            if body.get("reasoning_effort") != "none":
                _low_effort_models.add((base, model))
            elif truncated and reasoning:
                # Accepted but not honoured: an OpenAI-compatible endpoint may take "none" and reason at its own
                # default anyway. Pinning "none" would pin that default, the failure "low" was the cure for, so the
                # model keeps "low" and is never sent "none" again.
                log.warning("%s api: %s took reasoning_effort=none but still reasoned (%s tokens); keeping it at low",
                            provider, model, reasoning)
                _low_effort_models.add((base, model))
                _reasoning_required.add((base, model))
            else:
                _reasoning_off_models.add((base, model))
        if truncated:
            spent(False, counts, served)
            budget = body.get("max_tokens")
            current = str(body.get("reasoning_effort") or "")
            lower = _LOWER_EFFORT.get(current)
            if lower == "none" and (base, model) in _reasoning_required:
                lower = None
            if reasoning and not lowered and not effort_chosen and lower:
                log.warning("%s api: %s spent %s of its %s reply tokens reasoning%s and was cut off; asking again with "
                            "reasoning_effort=%s, as every later call to it will (set %s=%s to skip the wasted call)",
                            provider, model, reasoning, budget, f" at reasoning_effort={current}" if current else "",
                            lower, effort_setting, lower)
                body["reasoning_effort"], lowered, cut_off_text = lower, True, text
                continue
            # Nothing left to adjust here: hand back what came, flagged, so ask_json's stricter retry still gets its
            # chance (a shorter second reply often fits) instead of the call being dropped outright.
            log.warning("%s api: %s was cut off at its %s-token reply budget (%s of them reasoning); raise "
                        "CLIP_AI_API_MAX_TOKENS or lower %s", provider, model, budget, reasoning, effort_setting)
            return text
        spent(text is not None, counts, served)
        return text


_TOO_LARGE = re.compile(r"Limit\D{0,3}(\d+)\D{1,12}Requested\D{0,3}(\d+)", re.IGNORECASE)
_MIN_REPLY_TOKENS = 1024
# A limit on reply tokens alone ("output tokens per minute") counts nothing but max_tokens, so no budget above it can
# ever be accepted. Groq gives its vision model 1000 a minute: the stock-shot judge asked for 2048, was refused every
# time ("OTPM: Limit 1000, Requested 2048"), and that one failure switched stock footage off for the whole job. A
# reply under 1024 tokens is far better than none, so such a limit is fitted down to this floor instead.
_MIN_LIMITED_REPLY_TOKENS = 256
_REPLY_MARGIN = 256
_OUTPUT_LIMIT_RE = re.compile(r"output tokens per minute|\bOTPM\b", re.IGNORECASE)
# Reply budgets learned from an output-token limit, per endpoint and model, like _image_caps.
_reply_caps: dict[tuple[str, str], int] = {}


def _output_limit(response: httpx.Response) -> bool:
    try:
        return bool(_OUTPUT_LIMIT_RE.search(response.text or ""))
    except Exception:
        return False


def _fitted_max_tokens(response: httpx.Response, current: object) -> Optional[int]:
    """A reply budget that fits a "request too large" token limit, or None when the error is not that."""
    try:
        text = response.text or ""
    except Exception:
        return None
    match = _TOO_LARGE.search(text) if "too large" in text.lower() else None
    if not match or not isinstance(current, int):
        return None
    limit, requested = int(match.group(1)), int(match.group(2))
    if _output_limit(response):
        if requested <= limit:
            return None  # it fits the limit, just not what is left of this minute: wait, like any 429
        # Half the minute's allowance, so two calls fit in one minute even where each is charged its whole budget
        # until the minute is out: one stock shot is a judge and a confirm or two, seconds apart.
        fitted = min(current, limit // 2)
        return fitted if _MIN_LIMITED_REPLY_TOKENS <= fitted < current else None
    # A limit on the whole request (prompt and reply): only the reply part can shrink, and not into uselessness.
    fitted = current - (requested - limit) - _REPLY_MARGIN
    return fitted if _MIN_REPLY_TOKENS <= fitted < current else None


def _events_text_and_error(stdout: str | bytes) -> tuple[str, str]:
    parts: list[str] = []
    errors: list[str] = []
    for line in _safe_utf8(stdout).splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "text":
            part = event.get("part")
            text = part.get("text") if isinstance(part, dict) else None
            if isinstance(text, str):
                parts.append(text)
        elif event.get("type") == "error":
            err_msg = str(event)[:400]
            log.warning("opencode reported an error: %s", err_msg)
            errors.append(err_msg)
    return "".join(parts).strip(), "\n".join(errors)


def _text_from_events(stdout: str | bytes) -> str:
    return _events_text_and_error(stdout)[0]


def _cli_busy_for() -> float:
    """Seconds until a CLI route frees when every installed one is cooling down after a limit; 0 when one may run."""
    now = time.monotonic()
    waits: list[float] = []
    with _state_lock:
        if opencode_path():
            models = _model_candidates("")
            if not all(models):  # the CLI's own default model has no cooldown of its own
                return 0.0
            waits.append(min(_model_down_until.get(m, 0.0) for m in models) - now)
        if claude_path():
            waits.append(_claude_busy_until - now)
    return min(waits) if waits and all(w > 0 for w in waits) else 0.0


def ask(prompt: str, *, files: Sequence[str] = (), model: str = "", size: str = "") -> Optional[str]:
    """Return the model's reply, or None when no route gave one. Raises :class:`AIBusy` when every route is at a
    limit (or down), so a caller can tell "could not answer now" from an answer. ``size=SMALL`` marks a simple task
    (see :data:`SMALL`); the CLI backend has one model per call and ignores it."""
    _last_provider.name = None
    if backend() == "api":
        busy: Optional[AIBusy] = None
        try:
            reply = _ask_api(prompt, files=files, size=size)
        except AIBusy as exc:
            reply, busy = None, exc
        if reply is not None:
            _last_provider.name = api_provider()
            return reply
        if _opencode_extra():  # extra capacity once every API route is busy or gave nothing
            reply = _ask_opencode(prompt, files=files,
                                  model=model or (settings.opencode_vision_model if files else ""))
            if reply is not None:
                _last_provider.name = "opencode"
                return reply
            wait = max(_cli_busy_for(), balance.wait(OPENCODE_POOL, _opencode_keys()))
            if wait > 0:
                raise AIBusy(min(busy.retry_after_s, wait) if busy else wait)
        if busy is not None:
            raise busy
        return None
    reply = _ask_cli(prompt, files=files, model=model)
    if reply is None:
        wait = _cli_busy_for()
        if wait > 0:
            raise AIBusy(wait)
    return reply


def _ask_cli(prompt: str, *, files: Sequence[str] = (), model: str = "") -> Optional[str]:
    global _opencode_down_until
    with _state_lock:
        opencode_down_until = _opencode_down_until
    if opencode_path() and time.monotonic() >= opencode_down_until:
        reply = _ask_opencode(prompt, files=files, model=model)
        if reply is not None:
            _last_provider.name = "opencode"
            return reply
        if claude_path():
            with _state_lock:
                _opencode_down_until = time.monotonic() + _OPENCODE_REST_SEC
            log.warning("opencode failed; using Claude for the next %d minutes", _OPENCODE_REST_SEC // 60)
    if claude_path():
        reply = _ask_claude(prompt, files=files)
        if reply is not None:
            _last_provider.name = "claude"
        return reply
    if not opencode_path():
        log.info("no AI CLI found; skipping AI")
    return None


def _claude_message(prompt: str, files: Sequence[str]) -> str:
    content: list[dict] = []
    for path in files:
        media = _IMAGE_TYPES.get(Path(path).suffix.lower())
        if media is None:
            raise ValueError(f"cannot send {path} to Claude: not an image")
        data = base64.b64encode(Path(path).read_bytes()).decode("ascii")
        content.append({"type": "image", "source": {"type": "base64", "media_type": media, "data": data}})
    content.append({"type": "text", "text": _safe_utf8(prompt)})
    return json.dumps({"type": "user", "session_id": "", "parent_tool_use_id": None,
                       "message": {"role": "user", "content": content}}) + "\n"


def _result_from_stream(stdout: str | bytes) -> Optional[str]:
    for line in _safe_utf8(stdout).splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "result":
            if event.get("is_error"):
                log.warning("claude reported an error: %s", str(event.get("result"))[:300])
                return None
            result = event.get("result")
            return result.strip() or None if isinstance(result, str) else None
    return None


def _usage_from_stream(stdout: str | bytes) -> dict[str, int]:
    """Token counts from the Claude CLI's result event, or zeros when it carries none."""
    for line in _safe_utf8(stdout).splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "result" and isinstance(event.get("usage"), dict):
            usage = event["usage"]
            try:
                return {
                    "input_tokens": int(usage.get("input_tokens") or 0) + int(usage.get("cache_read_input_tokens") or 0)
                    + int(usage.get("cache_creation_input_tokens") or 0),
                    "output_tokens": int(usage.get("output_tokens") or 0),
                }
            except (TypeError, ValueError):
                return {}
    return {}


def _ask_claude(prompt: str, *, files: Sequence[str] = ()) -> Optional[str]:
    global _claude_busy_until
    binary = claude_path()
    if binary is None:
        return None
    try:
        message = _claude_message(prompt, files)
    except (OSError, ValueError) as exc:
        log.warning("claude: %s", exc)
        return None
    timeout = _timeout()
    command = [*_command_prefix(binary), "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
               "--tools", "", "--strict-mcp-config", "--safe-mode", "--disable-slash-commands",
               "--no-session-persistence", "--model", settings.claude_model, "--system-prompt", _CLAUDE_SYSTEM]
    with tempfile.TemporaryDirectory(prefix="clipper-ai-", ignore_cleanup_errors=True) as empty_dir:
        try:
            proc = subprocess.run(command, input=message, capture_output=True, encoding="utf-8", errors="replace",
                                  cwd=empty_dir, timeout=timeout,
                                  env={**os.environ, "PWD": empty_dir},
                                  **background_subprocess_kwargs(low_priority=True))
        except subprocess.TimeoutExpired:
            log.warning("claude timed out after %ss", timeout)
            return None
        except OSError as exc:
            log.warning("claude could not start: %s", exc)
            return None
    err_text = _safe_utf8(proc.stderr) or _safe_utf8(proc.stdout)
    if proc.returncode != 0 or '"is_error":true' in _safe_utf8(proc.stdout).replace(" ", ""):
        if _CLAUDE_LIMIT_RE.search(err_text) or _CLAUDE_LIMIT_RE.search(_safe_utf8(proc.stdout)):
            with _state_lock:
                _claude_busy_until = time.monotonic() + _OPENCODE_REST_SEC
            log.warning("claude is at its usage limit; resting it for %d minutes", _OPENCODE_REST_SEC // 60)
    if proc.returncode != 0:
        log.warning("claude failed: %s", err_text[-400:])
        metering.record("llm", provider="claude-cli", model=settings.claude_model, images=len(files), ok=False,
                        input_tokens=0, output_tokens=0)
        return None
    result = _result_from_stream(proc.stdout)
    usage = _usage_from_stream(proc.stdout)
    metering.record("llm", provider="claude-cli", model=settings.claude_model, images=len(files),
                    ok=result is not None, input_tokens=usage.get("input_tokens", 0),
                    output_tokens=usage.get("output_tokens", 0))
    return result


def _model_candidates(model: str) -> list[str]:
    """Split comma-separated OpenCode models into a deduplicated preference chain."""
    raw = str(model or settings.opencode_model or "")
    seen: list[str] = []
    for part in raw.split(","):
        cand = part.strip()
        if cand and cand not in seen:
            seen.append(cand)
    return seen or [""]


def _ask_opencode(prompt: str, *, files: Sequence[str] = (), model: str = "") -> Optional[str]:
    binary = opencode_path()
    if binary is None:
        return None
    timeout = _timeout()
    clean_prompt = _safe_utf8(prompt)
    prefix = _command_prefix(binary)
    candidates = _model_candidates(model)
    now = time.monotonic()
    with _state_lock:
        active = [cand for cand in candidates if not cand or _model_down_until.get(cand, 0.0) <= now]
    if not active:
        return None

    keys = _opencode_keys()
    for cand in active:
        command = [*prefix, "run", "--standalone", "--format", "json"]
        if cand:
            command += ["--model", cand]
        for path in files:
            command += ["--file", str(path)]
        # With attachments the CLI takes its message as an argument. Prompts that
        # carry attachments are short, so the argument limit does not apply.
        kwargs: dict = {"stdin": subprocess.DEVNULL} if files else {"input": clean_prompt}
        if files:
            arg_prompt = (
                re.sub(r"\s*\r?\n\s*", " ", clean_prompt)
                if (prefix and prefix[0].lower().endswith((".cmd", ".bat")))
                else clean_prompt
            )
            command.append(arg_prompt)
        tried: list[str] = []
        err_text = ""
        exhausted = False
        while True:
            # Several OPENCODE_API_KEY accounts: each call goes to the least-used key (app/balance.py) that is not
            # resting for this model. A model's limit rests that (key, model) pair; a bad key rests the key.
            usable = [k for k in keys if k not in tried and not balance.wait(_pair_pool(cand), [k])]
            # Keys the provider refused (401) are tried last and never counted as busy, as on the API routes:
            # a bad key is misconfiguration, and its 24h retirement read as capacity parked a job for an hour.
            fresh = [k for k in usable if balance.wait(_OPENCODE_REFUSED_POOL, [k]) <= 0]
            key = balance.pick(OPENCODE_POOL, fresh) if keys else ""
            if key is None and usable:
                key = balance.pick(OPENCODE_POOL, usable)  # every fresh key is capped: a refused one may run
            if key is None:
                if keys and balance.pick(OPENCODE_POOL, keys) is None:
                    return None  # every key is capped or backing off: no model can run now
                exhausted = True
                break
            outcome = _opencode_once(command, kwargs, key, timeout)
            if outcome is None:
                metering.record("llm", provider="opencode", model=cand or "default", images=len(files), ok=False,
                                input_tokens=0, output_tokens=0)
                return None
            reply, err_text, failed = outcome
            metering.record("llm", provider="opencode", model=cand or "default", images=len(files), ok=bool(reply),
                            input_tokens=0, output_tokens=0)
            if reply:
                if key:
                    if balance.wait(_OPENCODE_REFUSED_POOL, [key]) > 0:
                        balance.record(_OPENCODE_REFUSED_POOL, key, units=0)  # a fixed key: no longer tried last
                    balance.record(OPENCODE_POOL, key)
                    hour, day = balance.usage(OPENCODE_POOL, key)
                    log.info("opencode answered on %s (%d calls this hour, %d today)",
                             apikeys.label(key, ",".join(keys)), hour, day)
                return reply
            err_text = _scrub_keys(err_text, keys)
            if failed:
                log.warning("opencode failed (%s): %s", cand or "default", err_text[-400:])
            if key and _KEY_ERROR_RE.search(err_text):
                status = _key_status(err_text)
                pool = _OPENCODE_REFUSED_POOL if status == 401 else _pair_pool(cand)
                rest = balance.penalize(pool, key, status)
                log.warning("opencode %s refused %s; resting %s %s", apikeys.label(key, ",".join(keys)),
                            cand or "default", "that key" if status == 401 else "the pair", _span(rest))
                tried.append(key)
                continue
            break
        # Every key refused (401) for this model: the keys are bad, not the model, so no other model is tried.
        if keys and all(k in tried for k in keys) and _key_status(err_text) == 401:
            break
        # Every key at this model's limit: the pairs back off and the next model is tried. Refused (403) on every
        # key, or any other failure, rests the model itself.
        if not exhausted or _key_status(err_text) == 403:
            _rest_model(cand, err_text)
    return None


def _opencode_once(command: list[str], kwargs: dict, key: str,
                   timeout: float) -> Optional[tuple[str, str, bool]]:
    """One locked-down CLI run, on ``key`` when given: (reply, error text, exited nonzero), or None when it timed out
    or could not start."""
    with tempfile.TemporaryDirectory(prefix="clipper-ai-", ignore_cleanup_errors=True) as empty_dir:
        env = {**os.environ, "PWD": empty_dir, "OPENCODE_DISABLE_PROJECT_CONFIG": "1",
               "OPENCODE_CONFIG_CONTENT": LOCKDOWN_CONFIG}
        if key:
            env.update(OPENCODE_API_KEY=key, OPENCODE_DB=_keyless_db())
        model = command[command.index("--model") + 1] if "--model" in command else "default"
        try:
            proc = subprocess.run(
                command, capture_output=True, encoding="utf-8", errors="replace", cwd=empty_dir,
                timeout=timeout, env=env,
                **background_subprocess_kwargs(low_priority=True),
                **kwargs,
            )
        except subprocess.TimeoutExpired:
            log.warning("opencode timed out after %ss (%s)", timeout, model)
            return None
        except OSError as exc:
            log.warning("opencode could not start: %s", exc)
            return None
    if proc.returncode != 0:
        # --format json writes structured errors to stdout while stderr is often empty.
        return "", (_safe_utf8(proc.stderr) or _safe_utf8(proc.stdout)).strip(), True
    reply, err_text = _events_text_and_error(proc.stdout)
    return reply, err_text, False


def _pair_pool(model: str) -> str:
    return f"{OPENCODE_POOL}:{model or 'default'}"


def _scrub_keys(text: str, keys: Sequence[str]) -> str:
    for key in keys:
        text = text.replace(key, "[key]")
    return text


OPENCODE_POOL = "opencode"
_OPENCODE_REFUSED_POOL = "opencode-refused"  # keys refused (401): tried last, never counted as busy
_KEY_ERROR_RE = re.compile(
    r"\b40[13]\b|forbidden|unauthori[sz]ed|freeusagelimiterror|rate[_ -]?limit|too many requests|\b429\b|quota",
    re.IGNORECASE,
)


def _opencode_keys() -> list[str]:
    return apikeys.parse(os.environ.get("OPENCODE_API_KEY", ""))


def _key_status(err_text: str) -> int:
    if re.search(r"\b401\b|unauthori[sz]ed", err_text, re.IGNORECASE):
        return 401
    return 403 if re.search(r"\b403\b|forbidden", err_text, re.IGNORECASE) else 429


def _keyless_db() -> str:
    """An OpenCode database with no saved accounts: a saved login outranks OPENCODE_API_KEY
    (opencode.ai/docs/cli/providers, "Environment"), so the balanced key would be ignored on a logged-in machine."""
    path = Path(tempfile.gettempdir()) / "doomscroller-opencode" / "opencode.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    return str(path)


def _rest_model(cand: str, err_text: str) -> None:
    """Skip a model that failed: for a day when it is refused or gone, for a while when it is at a limit."""
    if not cand or not err_text:
        return
    if _RETIRE_ERROR_RE.search(err_text):
        _warn_once(f"retire:{cand}", "opencode model %s is refused or no longer offered; skipping it for the day", cand)
        rest = _MODEL_RETIRE_SEC
    elif _COOLDOWN_ERROR_RE.search(err_text):
        rest = _OPENCODE_REST_SEC
    else:
        return
    with _state_lock:
        _model_down_until[cand] = time.monotonic() + rest


_IMAGE_JSON_PREFIX = "Answer with one JSON object only, in the format asked for at the end. Do not describe the images.\n\n"
_STRICT_JSON_SUFFIX = (
    "\n\nCRITICAL: Respond with ONLY a single valid raw JSON object starting with { and ending with }. "
    "No markdown headings, no code fences, no explanation."
)


def ask_json(prompt: str, *, files: Sequence[str] = (), model: str = "", size: str = "") -> Optional[dict]:
    """Like :func:`ask`, for a JSON object. Retries once with strict raw-JSON enforcement.

    With images attached the format is also stated first: vision models shown a contact sheet tend to
    start describing it ("I can see the 8 vertical video shots...") and never reach the JSON, which the
    owner's log shows 87 times, each one costing the job its B-roll.
    """
    _last_provider.name = None
    if files:
        prompt = f"{_IMAGE_JSON_PREFIX}{prompt}"
    for attempt in range(2):
        req_prompt = prompt if attempt == 0 else f"{prompt.rstrip()}{_STRICT_JSON_SUFFIX}"
        reply = ask(req_prompt, files=files, model=model, size=size)
        if reply is None:
            return None
        parsed = _extract_json(reply)
        if isinstance(parsed, dict):
            return parsed
        log.info("AI reply was not a JSON object: %s", reply[:200])
    if backend() == "cli" and getattr(_last_provider, "name", None) == "opencode" and claude_path():
        fallback = _ask_claude(f"{prompt.rstrip()}{_STRICT_JSON_SUFFIX}", files=files)
        if fallback:
            parsed = _extract_json(fallback)
            if isinstance(parsed, dict):
                return parsed
    return None


def ask_json_or_none(prompt: str, **kwargs) -> Optional[dict]:
    """:func:`ask_json` for callers with no queue to wait in (long-form planning, channel scouting): a busy AI is
    no answer, as it was before :class:`AIBusy` existed. The clip path calls ask_json and waits instead. Passes on
    only the arguments given (files, model), so ask_json sees the same call it did before this wrapper."""
    try:
        return ask_json(prompt, **kwargs)
    except AIBusy as exc:
        log.info("AI busy, so no answer: %s", exc)
        return None
