"""Cycle-16 auth fixes #315/#316: mixed ideographic/ASCII separator order must not
escape the scoped internal-run frag gate (internal + extension routes, incl. the
adjacent-closer geometry), and the kana-ext range must end before Nushu."""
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


# ---- #315: separator order/type must not flip frag eligibility -------------------------------

def test_c16_mixed_separator_order_obeys_frag_gate(core):
    alice = __import__("saas.auth.service", fromlist=["service"]).canonical_email(
        "alice@example.com")
    for dot in ("。", "．", "｡"):
        # Ideographic dot FIRST, ASCII dot before the fragment label second: the
        # completed domain (b<dot>com.) precedes jos exactly as in the mirrors
        # a@b.com<dot>jos... / a@b<dot>com<dot>jos..., so the letter fragment
        # keeps for both script and emoji closers.
        for text in (f"a@b{dot}com.jos给alice@example.com",
                     f"a@b{dot}com.jos💩alice@example.com",
                     f"a@b{dot}com123.jos给alice@example.com",
                     f"a@b{dot}com123.jos💩alice@example.com",
                     f"a@b{dot}com.jos{dot}给alice@example.com",
                     f"a@b{dot}com.jos{dot}💩alice@example.com"):
            _scrub(text, alice)
        # Adjacent closer: the ideographic dot is merged into the closer run and
        # is the first non-ASCII run (no prev_end); the jos label after the last
        # ASCII separator is still the fragment.
        for text in (f"a@b.com123.jos{dot}给alice@example.com",
                     f"a@b.com123.jos{dot}💩alice@example.com"):
            _scrub(text, alice)
        # Second run in the same label: engagement persists after a blocked first
        # run (frag since previous run), exactly like the #305 mirrors.
        for text in (f"a@b{dot}com.jos给jos给alice@example.com",
                     f"a@b{dot}com123.jos给jos给alice@example.com",
                     f"a@b{dot}com.jos给jos{dot}给alice@example.com",
                     f"a@b{dot}com.123给jos{dot}给alice@example.com"):
            _scrub(text, alice)
    # Mirrors that already keep stay byte-identical.
    for text in ("a@b.com。jos给alice@example.com",
                 "a@b。com。jos给alice@example.com",
                 "a@b.com123。jos。给alice@example.com",
                 "a@b.com123。jos。💩alice@example.com",
                 "a@b.com123💩jos给alice@example.com",
                 "a@b.com123给jos💩alice@example.com"):
        _scrub(text, alice)
    # Pinned first-separator fiat scrubs (c15 test lines 66-69), byte-identical.
    for text, expected in [
            ("a@b。com给alice@example.com", "a@b。com给ANON"),
            ("a@b。com123给alice@example.com", "a@b。com123给ANON"),
            ("a@b。com123💩alice@example.com", "a@b。com123💩ANON"),
            ("a@中文。com123给alice@example.com", "a@中文。com123给ANON")]:
        _scrubs(text, expected, alice)
    # True targets behind digit/single fragments still scrub, in every geometry.
    for text, expected in [
            ("a@b.com。123给alice@example.com", "a@b.com。123给ANON"),
            ("a@b.com。x给alice@example.com", "a@b.com。x给ANON"),
            ("a@b.com123。给alice@example.com", "a@b.com123。给ANON"),
            ("a@b.com123给。x💩alice@example.com", "a@b.com123给。x💩ANON"),
            ("a@b.com123给。123💩alice@example.com", "a@b.com123给。123💩ANON"),
            ("a@b。com.123给alice@example.com", "a@b。com.123给ANON"),
            ("a@b。com.x给alice@example.com", "a@b。com.x给ANON"),
            ("a@b。com123.123给alice@example.com", "a@b。com123.123给ANON"),
            ("a@b.com123.123。给alice@example.com", "a@b.com123.123。给ANON"),
            ("a@b.com123.x。给alice@example.com", "a@b.com123.x。给ANON"),
            ("a@b.com123.123。💩alice@example.com", "a@b.com123.123。💩ANON"),
            ("a@b.com123.jos。x给alice@example.com", "a@b.com123.jos。x给ANON"),
            # Second-run digit/single fragments after a blocked first run scrub,
            # mirroring a@b.com。jos给123给 / a@b.com。jos给x给.
            ("a@b。com.jos给123给alice@example.com", "a@b。com.jos给123给ANON"),
            ("a@b。com.jos给x给alice@example.com", "a@b。com.jos给x给ANON")]:
        _scrubs(text, expected, alice)


# ---- #316: kana-ext range ends at the Small Kana Extension block end, before Nushu ---------

def test_c16_nushu_outside_kana_ext_range(core):
    from saas.auth import service

    alice = service.canonical_email("alice@example.com")
    # Nushu (U+1B170-1B2FB) is not CJK/Hangul/Kana fiat prose like Tangut/Khitan:
    # judgement shapes with a Nushu opener keep at every codepoint, not just
    # past the old mid-block cut at U+1B1AE.
    for cp in (0x1B170, 0x1B1AD, 0x1B1AE, 0x1B2FB):
        c = chr(cp)
        assert not service._is_prose_glue(c), hex(cp)
        assert not service._is_script_prose(c), hex(cp)
        _scrub(f"a@b.com123{c}jos给alice@example.com", alice)
    # Kana-ext chars still scrub judgement shapes (assigned cps in U15 data:
    # Hentaigana/Kana Ext-B and Small Kana Extension incl. U+1B155/U+1B164-167).
    for cp in (0x1B11E, 0x1B11F, 0x1B132, 0x1B152, 0x1B155, 0x1B164, 0x1B167):
        c = chr(cp)
        assert service._is_prose_glue(c) and service._is_script_prose(c), hex(cp)
        _scrubs(f"a@b.com123{c}jos给alice@example.com",
                f"a@b.com123{c}jos给ANON", alice)
    # Parity spot sweep across the whole kana-ext/Nushu boundary: the two
    # predicates agree on every codepoint in the block neighbourhood.
    for cp in range(0x1AFF0, 0x1B300):
        c = chr(cp)
        assert service._is_script_prose(c) == service._is_prose_glue(c), hex(cp)
