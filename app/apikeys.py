"""Several API keys in one setting, e.g. ``DEEPGRAM_API_KEY=key1,key2``, spread through :mod:`app.balance`.

A key setting is read as a list (commas, semicolons, pipes or whitespace between): owners paste a second key into the
same line, and sent as one string that value is no key at all. :func:`send` makes a call on the key the balancer picks
(least used, a resting key last); a refusal or a limit rests that key and passes the call to the next, so one key
behaves exactly as a plain setting would.

Nothing here logs or returns a key in text: ``label`` gives "key 2 of 3" for log lines.
"""
from __future__ import annotations

import logging
import re
from typing import Callable, Iterable, TypeVar

from app import balance

log = logging.getLogger(__name__)

_SPLIT = re.compile(r"[\s,;|]+")
REFUSED_STATUSES = frozenset({401, 403})
SWITCH_STATUSES = REFUSED_STATUSES | {429}

_R = TypeVar("_R")


def parse(raw: object) -> list[str]:
    """The distinct keys in a setting's value, in the order written (quotes around the whole value removed)."""
    text = str(raw or "").strip().strip("\"'")
    seen: list[str] = []
    for part in _SPLIT.split(text):
        part = part.strip().strip("\"'")
        if part and part not in seen:
            seen.append(part)
    return seen


def send(pool: str, raw: object, request: Callable[[str], _R], switch: frozenset = SWITCH_STATUSES) -> _R:
    """``request(key)`` on the keys of ``raw`` in the balancer's order, until one is not refused or limited (an HTTP
    status in ``switch``): a success counts on its key, a refusal rests it. Returns the last response; with no key,
    ``request("")``'s."""
    keys = balance.order(pool, parse(raw)) or [""]
    for index, key in enumerate(keys):
        response = request(key)
        status = getattr(response, "status_code", 0)
        if 200 <= status < 300:
            balance.record(pool, key)
        if status not in switch:
            return response
        balance.penalize(pool, key, status)
        if index + 1 < len(keys):
            log.warning("%s refused %s (HTTP %s); trying %s", pool, label(key, raw), status,
                        label(keys[index + 1], raw))
    return response


def label(key: str, raw: object) -> str:
    """'key 2 of 3', for log lines that must never contain the key itself."""
    keys = parse(raw)
    try:
        return f"key {keys.index(key) + 1} of {len(keys)}"
    except ValueError:
        return "key ? of %d" % len(keys)


def parts_of(values: Iterable[object]) -> list[str]:
    """Every individual key in these settings' values, for log scrubbing."""
    out: list[str] = []
    for value in values:
        for key in parse(value):
            if key not in out:
                out.append(key)
    return out
