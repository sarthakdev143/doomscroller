"""Cycle-19 auth fix #321: when the TLD match stops inside the final label at a
digit/hyphen/underscore tail with no letter after it, a closer run opening with
an ideographic dot must not fall through to the no-alpha fragment scrub
(jos1。💩 / jos_1。给 / jos-1.。给). The tail match therefore allows -/_ and an
optional single ASCII dot, under the same any-alpha / earlier-separator guards."""
from __future__ import annotations

import pytest

from core_fixtures import core  # noqa: F401


def _scrub(text, alice):
    from saas.auth import service

    assert service._scrub_email_text(text, alice, "ANON") == text, text
    assert not service._mentions_email({"note": text}, alice), text


def _scrubs(text, expected, alice):
    from saas.auth import service

    assert service._scrub_email_text(text, alice, "ANON") == expected, text
    assert service._mentions_email({"note": text}, alice), text


def _alice():
    return __import__("saas.auth.service", fromlist=["service"]).canonical_email(
        "alice@example.com")


def test_c19_digit_tail_adjacent_emoji_closer_keeps_label(core):
    alice = _alice()
    for dot in ("。", "．", "｡"):
        # (a) digit tail, emoji closer, no trailing ASCII dot: pre-fix the tail
        # regex needs an ASCII dot (or text[e] ideographic), so frag stays the
        # digit tail and scrubs. Trailing dot flipping the outcome is the bug.
        for text in (f"a@b.com123.jos1{dot}💩alice@example.com",
                     f"a@b.com123.jos1234{dot}💩alice@example.com",
                     f"a@b.com123.xx1{dot}💩alice@example.com"):
            _scrub(text, alice)
        # Mirrors that already keep at HEAD stay byte-identical.
        for text in (f"a@b.com123.jos{dot}💩alice@example.com",
                     f"a@b.com123.jos1{dot}给alice@example.com",
                     f"a@b.com123.jos1.{dot}💩alice@example.com",
                     f"a@b.com123.jos1a{dot}💩alice@example.com"):
            _scrub(text, alice)


def test_c19_underscore_tail_keeps_label(core):
    alice = _alice()
    # (b) '_' is excluded from domain labels, so the token ends at jos and e
    # sits at '_'; the tail past e is _1 / _123 (optionally + one ASCII dot).
    for text in ("a@b.com123.jos_1。给alice@example.com",
                 "a@b.com123.jos_123。给alice@example.com",
                 "a@b.com123.jos_1。💩alice@example.com",
                 "a@b.com123.jos_1.。💩alice@example.com",
                 "a@b.com123.jos_1.。给alice@example.com",
                 "a@b.com123.jos_123.。💩alice@example.com",
                 "a@b.com123.jos_1a。给alice@example.com",
                 # Engaged internal mirrors already keep at HEAD.
                 "a@b。com123.jos_1.给alice@example.com",
                 "a@b。com123.jos_1。💩alice@example.com"):
        _scrub(text, alice)


def test_c19_hyphen_tail_keeps_label(core):
    alice = _alice()
    # (c) hyphen tail past the letter-only TLD match: frag was '-1.' etc.
    # (no alpha) whenever a trailing ASCII dot precedes the ideographic closer,
    # and '-1' / '-' for the adjacent emoji closer.
    for text in ("a@b.com123.jos-1.。给alice@example.com",
                 "a@b.com123.jos-12.。给alice@example.com",
                 "a@b.com123.jos--1.。给alice@example.com",
                 "a@b.com123.jos-.。给alice@example.com",
                 "a@b.com123.jos-1.。💩alice@example.com",
                 "a@b.com123.jos-。💩alice@example.com",
                 "a@b.com123.jos-1。💩alice@example.com",
                 "a@b.com123.jos--1。💩alice@example.com",
                 # Mirrors that already keep at HEAD.
                 "a@b.com123.jos-1。给alice@example.com",
                 "a@b.com123.jos-。给alice@example.com",
                 "a@b.com123.jos-1a。给alice@example.com"):
        _scrub(text, alice)


def test_c19_controls_still_scrub(core):
    alice = _alice()
    scrubs = [
        # Digit-only final label: e sits inside com123, and the tail anchored
        # there cannot cross '.123' to the ideographic dot, so no fire.
        ("a@b.com123.123。💩alice@example.com", "a@b.com123.123。💩ANON"),
        ("a@b.com123.123。给alice@example.com", "a@b.com123.123。给ANON"),
        ("a@b.com123.123.。给alice@example.com", "a@b.com123.123.。给ANON"),
        ("a@b.com123.123.。💩alice@example.com", "a@b.com123.123.。💩ANON"),
        # Len-1 label without trailing dot (script closer route).
        ("a@b.com123.x。给alice@example.com", "a@b.com123.x。给ANON"),
        # Pure-ASCII closers: no ideographic dot for the lookahead to see.
        ("a@b.com123.jos.💩alice@example.com", "a@b.com123.jos.💩ANON"),
        ("a@b.com123.jos.给alice@example.com", "a@b.com123.jos.给ANON"),
        ("a@b.com123.jos💩alice@example.com", "a@b.com123.jos💩ANON"),
        # Two trailing ASCII dots stay outside the single-dot clause (#319 pin).
        ("a@b.com123.jos..。给alice@example.com", "a@b.com123.jos..。给ANON"),
        ("a@b.com123.jos1..。给alice@example.com", "a@b.com123.jos1..。给ANON"),
        ("a@b.com123.jos-1..。给alice@example.com", "a@b.com123.jos-1..。给ANON"),
        ("a@b.com123.jos_1..。给alice@example.com", "a@b.com123.jos_1..。给ANON"),
        # No earlier separator before the final label: guards do not fire.
        ("a@b.jos1。💩alice@example.com", "a@b.jos1。💩ANON"),
        ("a@b.jos_1。给alice@example.com", "a@b.jos_1。给ANON"),
        ("a@b.jos-1.。给alice@example.com", "a@b.jos-1.。给ANON"),
        ("a@b.com123。💩alice@example.com", "a@b.com123。💩ANON"),
    ]
    for text, expected in scrubs:
        _scrubs(text, expected, alice)
    # Len-1 keeps pinned by earlier cycles (F2 / emoji fallback routes).
    for text in ("a@b.com123.x。💩alice@example.com",
                 "a@b.com123.x.。给alice@example.com"):
        _scrub(text, alice)
