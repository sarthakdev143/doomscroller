"""Cycle-17 auth fix #318 (#315 residual): the mixed-separator branch must measure
the fragment since the previous run exactly like the originally-engaged #305
branch — a separator inside that fragment must not trim it to a single-letter /
digit / empty fragment that flips eligibility to scrub. The trim applies only
in the prev_end-is-None adjacent-closer case, where the closer run merges the
ideographic dot and there is no previous run to measure from."""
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


def test_c17_mixed_frag_not_trimmed_at_inner_separator(core):
    alice = __import__("saas.auth.service", fromlist=["service"]).canonical_email(
        "alice@example.com")
    for dot in ("。", "．", "｡"):
        # Separator inside the frag since the previous run (给 tail): trimmed
        # frag (.x->x, j.x->x, 123.x->x, x./jos.->empty) used to scrub in mixed
        # order only; every mirror keeps (frag ".x"/"j.x"/"123.x"/"x."/"jos.").
        for tail in (".x给", "j.x给", "123.x给", "x.给", "jos.给"):
            for text in (f"a@b{dot}com.jos给{tail}alice@example.com",
                         f"a@b.com{dot}jos给{tail}alice@example.com",
                         f"a@b{dot}com{dot}jos给{tail}alice@example.com",
                         f"a@b.com{dot}x.jos给{tail}alice@example.com"):
                _scrub(text, alice)
        # Adjacent first-run geometry: ideographic separator first, closer after
        # an ASCII separator inside the frag since that run (trim -> empty scrubbed).
        for text in (f"a@b{dot}com123.jos.给alice@example.com",
                     f"a@b.com{dot}com123.jos.给alice@example.com",
                     f"a@b{dot}com{dot}com123.jos.给alice@example.com"):
            _scrub(text, alice)
        # Emoji variants keep everywhere (extension route, unchanged).
        for text in (f"a@b{dot}com.jos给.x💩alice@example.com",
                     f"a@b.com{dot}jos给.x💩alice@example.com",
                     f"a@b{dot}com123.jos.💩alice@example.com",
                     f"a@b.com{dot}com123.jos.💩alice@example.com"):
            _scrub(text, alice)
    # Controls: digit/single/empty frags since the previous run scrub in every
    # geometry; a letter frag keeps.
    for text, expected in [
            ("a@b。com.jos给.123给alice@example.com", "a@b。com.jos给.123给ANON"),
            ("a@b.com。jos给.123给alice@example.com", "a@b.com。jos给.123给ANON"),
            ("a@b。com.jos给.1给alice@example.com", "a@b。com.jos给.1给ANON"),
            ("a@b.com。jos给.1给alice@example.com", "a@b.com。jos给.1给ANON"),
            ("a@b。com.jos给.给alice@example.com", "a@b。com.jos给.给ANON"),
            ("a@b.com。jos给.给alice@example.com", "a@b.com。jos给.给ANON")]:
        _scrubs(text, expected, alice)
    for text in ("a@b。com.jos给.jos给alice@example.com",
                 "a@b.com。jos给.jos给alice@example.com"):
        _scrub(text, alice)
    # Hard constraints preserved byte-identical: first-separator fiat, true
    # digit/single targets (incl. adjacent-closer prev_end-is-None trim).
    for text, expected in [
            ("a@b。com给alice@example.com", "a@b。com给ANON"),
            ("a@b。com123。给alice@example.com", "a@b。com123。给ANON"),
            ("a@b.com123.123。给alice@example.com", "a@b.com123.123。给ANON"),
            ("a@b.com123.x。给alice@example.com", "a@b.com123.x。给ANON"),
            ("a@b.com123.123。💩alice@example.com", "a@b.com123.123。💩ANON"),
            ("a@b。com.123给alice@example.com", "a@b。com.123给ANON"),
            # First closer after the separator-only run: label after the last
            # separator is the frag (single-letter label scrubs, c16-pinned).
            ("a@b。com.x给alice@example.com", "a@b。com.x给ANON")]:
        _scrubs(text, expected, alice)
