"""Cycle-18 auth fix #319: a trailing ASCII dot between the final label and an
adjacent closer run opening with an ideographic dot (jos.。给) must not reset
the extension fragment to '.' — the final label stays in the fragment, exactly
like the jos。给 / jos。。给 mirrors. Fires only when the run past the match
opens with an ideographic dot after that single trailing ASCII separator."""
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


def test_c18_trailing_ascii_dot_before_ideo_closer_keeps_label(core):
    alice = __import__("saas.auth.service", fromlist=["service"]).canonical_email(
        "alice@example.com")
    for dot in ("。", "．", "｡"):
        # F1 repros: trailing ASCII dot, then a closer run opening with an
        # ideographic dot. Pre-fix e points at '.', frag '.' scrubbed.
        for text in (f"a@b.com123.jos.{dot}给alice@example.com",
                     f"a@b.com123.jos.{dot}💩alice@example.com",
                     f"a@b.com123.jo.{dot}给alice@example.com",
                     f"a@b.com123.jos1.{dot}给alice@example.com",
                     f"a@b.com123.jos1.{dot}💩alice@example.com",
                     f"a@b.com123.jos123.{dot}给alice@example.com",
                     f"a@b.com123.jos123.{dot}💩alice@example.com",
                     f"a@b.com123.jos.{dot}{dot}给alice@example.com",
                     f"a@b.com.jos.{dot}给alice@example.com"):
            _scrub(text, alice)
        # Mirrors that already keep stay byte-identical.
        for text in (f"a@b.com123.jos{dot}给alice@example.com",
                     f"a@b.com123.jos{dot}{dot}给alice@example.com",
                     f"a@b.com123.jos{dot}💩alice@example.com",
                     f"a@b.com{dot}com123.jos.{dot}给alice@example.com",
                     f"a@b{dot}com123.jos.{dot}给alice@example.com",
                     f"a@b{dot}com123.jos.{dot}💩alice@example.com"):
            _scrub(text, alice)
        # Single-char label with trailing dot keeps (F2-consistent: frag 'x.').
        for text in (f"a@b.com123.x.{dot}给alice@example.com",
                     f"a@b.com123.x.{dot}💩alice@example.com"):
            _scrub(text, alice)
        # True controls scrub everywhere: digit frag has no alpha, and a
        # single-char label without the trailing dot is a len-1 frag.
        for text, expected in [
                (f"a@b.com123.123.{dot}给alice@example.com",
                 f"a@b.com123.123.{dot}给ANON"),
                (f"a@b.com123.123.{dot}💩alice@example.com",
                 f"a@b.com123.123.{dot}💩ANON"),
                (f"a@b.com123.1.{dot}给alice@example.com",
                 f"a@b.com123.1.{dot}给ANON"),
                (f"a@b.com123.x{dot}给alice@example.com",
                 f"a@b.com123.x{dot}给ANON"),
                # No earlier separator before the final label: the guard
                # does not fire, exactly like the jos<dot>给 mirror.
                (f"a@b.jos.{dot}给alice@example.com",
                 f"a@b.jos.{dot}给ANON")]:
            _scrubs(text, expected, alice)
    # Pure-ASCII / non-ideographic-opener routes keep frag0=e scrubbing: the
    # new clause fires only when the run past e opens with an ideographic dot.
    for text, expected in [
            ("a@b.com123.jos💩alice@example.com", "a@b.com123.jos💩ANON"),
            ("a@b.com123.jos.💩alice@example.com", "a@b.com123.jos.💩ANON"),
            ("a@b.com123.jos.给alice@example.com", "a@b.com123.jos.给ANON"),
            ("a@b.com123.jos给alice@example.com", "a@b.com123.jos给ANON"),
            # Two trailing ASCII separators are outside the single-separator
            # clause (text[e+1] is ASCII, not an ideographic dot).
            ("a@b.com123.jos..。给alice@example.com", "a@b.com123.jos..。给ANON")]:
        _scrubs(text, expected, alice)
