"""Cycle-15 auth fixes #305-#308: ideographic-dot frag eligibility, U+0345+VS+mark
canon, VS/ZWJ grapheme glue, and _is_script_prose range parity with _is_prose_glue."""
from __future__ import annotations

import time

import pytest

from core_fixtures import core, make_user  # noqa: F401


def _scrub(text, alice):
    from saas.auth import service

    assert service._scrub_email_text(text, alice, "ANON") == text, text
    assert not service._mentions_email({"note": text}, alice), text


def _scrubs(text, expected, alice):
    from saas.auth import service

    assert service._scrub_email_text(text, alice, "ANON") == expected, text
    assert service._mentions_email({"note": text}, alice), text


# ---- #305: ideographic-dot route must obey the #298 frag gate -------------------------------

def test_c15_ideographic_dot_internal_runs_obey_frag_gate(core):
    from saas.auth import service

    alice = service.canonical_email("alice@example.com")
    for dot in ("。", "．", "｡"):
        # Protected mailboxes (signup-accepted locals <dot>jos给alice etc.): the letter
        # fragment after the ideographic separator is not licensed by a dot that is not
        # an all-script opener, exactly as the emoji/punct extension mirrors keep.
        for text in (f"a@b.com123{dot}jos给alice@example.com",
                     f"a@b.com123{dot}jos💩alice@example.com",
                     f"a@b.com{dot}jos给alice@example.com",
                     f"a@b.com123给{dot}jos💩alice@example.com",   # mixed 给<dot> opener
                     f"a@b.com123给{dot}jos给alice@example.com",
                     f"a@b.com给{dot}jos💩alice@example.com",
                     f"a@b.com{dot}jos💩alice@example.com"):
            _scrub(text, alice)
    # A dot merged into the opener run (。给) is a mixed, non-all-script opener (#298).
    _scrub("a@b.com。给jos给alice@example.com", alice)
    # Mirrors that already keep (extension openers) stay byte-identical.
    for text in ("a@b.com123💩jos给alice@example.com",
                 "a@b.com123、jos给alice@example.com",
                 "a@b.com123ｱjos💩alice@example.com",
                 "a@b.com123给jos💩alice@example.com"):
        _scrub(text, alice)
    # True targets behind the ideographic separator keep scrubbing: digit-only and
    # single-letter fragments, an empty fragment, and a script-opener judgement.
    for text, expected in [
            ("a@b.com。123给alice@example.com", "a@b.com。123给ANON"),
            ("a@b.com．123给alice@example.com", "a@b.com．123给ANON"),
            ("a@b.com｡123给alice@example.com", "a@b.com｡123给ANON"),
            ("a@b.com。x给alice@example.com", "a@b.com。x给ANON"),
            ("a@b.com123。x给alice@example.com", "a@b.com123。x给ANON"),
            ("a@b.com123。123给alice@example.com", "a@b.com123。123给ANON"),
            ("a@b.com123。给alice@example.com", "a@b.com123。给ANON"),
            ("a@b.com123给。x💩alice@example.com", "a@b.com123给。x💩ANON"),
            ("a@b.com123给。123💩alice@example.com", "a@b.com123给。123💩ANON"),
            # Controls (#287/#288): the ideographic dot is the FIRST separator here, so
            # the following label is a genuine TLD and glue right after it still scrubs.
            ("a@b。com给alice@example.com", "a@b。com给ANON"),
            ("a@b。com123给alice@example.com", "a@b。com123给ANON"),
            ("a@b。com123💩alice@example.com", "a@b。com123💩ANON"),
            ("a@中文。com123给alice@example.com", "a@中文。com123给ANON")]:
        _scrubs(text, expected, alice)


def test_c15_ideographic_dot_db_level(core, saas_db):
    from saas.models.security import SecurityEvent

    from saas.auth import service

    alice = service.canonical_email("alice@example.com")
    u = make_user(saas_db, "alice@example.com")
    anon = f"deleted-{u.id}@deleted.invalid"
    saas_db.add_all([SecurityEvent(kind="c15_305", severity="low", detail={
        "protected": "a@b.com123。jos给alice@example.com",
        "protected2": "a@b.com123给。jos💩alice@example.com",
        "target": "a@b.com。123给alice@example.com"})])
    saas_db.commit()
    service.delete_account(saas_db, u)
    saas_db.commit()
    saas_db.expire_all()
    ev = saas_db.query(SecurityEvent).filter_by(kind="c15_305").one()
    assert ev.detail == {
        "protected": "a@b.com123。jos给alice@example.com",
        "protected2": "a@b.com123给。jos💩alice@example.com",
        "target": f"a@b.com。123给{anon}"}
    assert alice == service.canonical_email("alice@example.com")


# ---- #306: bare U+0345 + VS + combining mark canon == stored form ---------------------------

def test_c15_bare_0345_vs_mark_canon(core):
    from saas.auth import service

    # RED shapes: VS (BMP or supplementary) dropped between U+0345->ι and a mark that
    # must now compose onto the ι, exactly as signup stores it.
    for dom in ("a\u0345\ufe0f\u0301c.de", "a\u0345\ufe0f\u0308c.de", "a\u0345\ufe0f\u0300c.de",
                "a\u0345\ufe00\u0301c.de", "a\u0345\U000e0100\u0301c.de",
                "a\u0345\ufe0f\ufe0f\u0301c.de", "a\u0345\ufe0f\u0342c.de"):
        stored = service.normalise_email("u@" + dom)
        assert service._canon_domain(dom) == stored.partition("@")[2], dom
        assert service._fold_label(stored.partition("@")[2]) == stored.partition("@")[2], dom
        canon = service._canonical_token(stored)
        assert service._scrub_email_text(f"wrote u@{dom} here", canon, "ANON") == \
            "wrote ANON here", dom
        assert service._mentions_email({"note": f"wrote u@{dom} here"}, canon), dom
    # Neighbours (mark on the preceding base letter) must not collide.
    for dom, neighbour in (("a\u0345\ufe0f\u0301c.de", "u@áιc.de"),
                           ("a\u0345\ufe0f\u0308c.de", "u@äιc.de"),
                           ("a\u0345\ufe0f\u0300c.de", "u@àιc.de")):
        assert service._scrub_email_text(f"wrote u@{dom} here",
                                         service._canonical_token(neighbour), "ANON") == \
            f"wrote u@{dom} here", dom
    # Controls (already matching pre-fix): VS alone, mark-before-VS, VS-before-0345.
    for dom in ("a\u0345\ufe0fc.de", "a\u0345\u0301\ufe0fc.de", "a\ufe0f\u0345\u0301c.de",
                "a\u0345\u0301c.de", "a\u0345\u0327c.de"):
        stored = service.normalise_email("u@" + dom)
        assert service._canon_domain(dom) == stored.partition("@")[2], dom


# ---- #307: VS16/ZWJ glue only as continuations of an S/P grapheme ---------------------------

def test_c15_vs_zwj_grapheme_glue(core):
    from saas.auth import service

    alice = service.canonical_email("alice@example.com")
    family = "\U0001f468\u200d\U0001f469\u200d\U0001f467"
    # One-grapheme emoji behaves as the bare emoji (which scrubs everywhere).
    for text, expected in [
            ("\U0001f4a9\ufe0falice@example.com", "\U0001f4a9\ufe0fANON"),
            ("x=\U0001f4a9\ufe0falice@example.com", "x=\U0001f4a9\ufe0fANON"),
            ("a@b.com\U0001f4a9\ufe0falice@example.com", "a@b.com\U0001f4a9\ufe0fANON"),
            ("\U0001f4a9\U0001f3fd\ufe0falice@example.com", "\U0001f4a9\U0001f3fd\ufe0fANON"),
            ("\U0001f4a9\ufe0f\ufe0falice@example.com", "\U0001f4a9\ufe0f\ufe0fANON"),
            (f"{family}alice@example.com", f"{family}ANON"),
            (f"a@b.com{family}alice@example.com", f"a@b.com{family}ANON")]:
        assert service._scrub_email_text(text, alice, "ANON") == expected, text
        assert service._mentions_email({"note": text}, alice), text
    # Protected: VS/ZWJ after a letter/digit base is local content, never glue.
    for text in ("1\ufe0f\u20e3alice@example.com",                 # keycap (signup-accepted)
                 "a@b.com1\ufe0f\u20e3alice@example.com",
                 "a@b.com1\ufe0falice@example.com",                # digit+VS, no keycap mark
                 "1\ufe0falice@example.com",
                 "a@b.coma\ufe0falice@example.com",                # letter+VS
                 "a@b.coma\u200dalice@example.com",                # letter+ZWJ
                 "\u0915\u094d\u200d\u0937alice@example.com",      # Indic conjunct + ZWJ
                 "a@b.com\u0915\u094d\u200d\u0937alice@example.com",
                 "jos\u00e9alice@example.com",                     # byte-identical control
                 "jose\u0301alice@example.com",
                 # Emoji+VS opener is still not an all-script opener (#298 mirror).
                 "a@b.com123\U0001f4a9\ufe0fjos给alice@example.com"):
        _scrub(text, alice)


# ---- #308: script-prose ranges cover halfwidth/ext/compat/Jamo-Ext-B like their twins -------

def test_c15_script_prose_range_parity(core):
    from saas.auth import service

    alice = service.canonical_email("alice@example.com")
    # Judgement shapes: an all-script opener (now incl. halfwidth kana, CJK Ext-C/G,
    # compat ideographs, Jamo Ext-A/B, halfwidth Hangul) licences the letter-fragment
    # bypass exactly like its fullwidth twin.
    for op in ("ｱ", "ｱｲ", "\uff66", "\U0002a700", "\uf970", "\ud7b0", "\ua960",
               "\U00030000", "\uffa1", "ア", "\U00020000"):
        text = f"a@b.com123{op}jos给alice@example.com"
        _scrubs(text, f"a@b.com123{op}jos给ANON", alice)
    # Protected mirrors: the same openers with a non-script (emoji) closer keep, so
    # widening does not reopen the cycle-13 F1 false scrubs.
    for op in ("ｱ", "\U0002a700", "\uf970", "\ud7b0", "\U00030000"):
        _scrub(f"a@b.com123{op}jos💩alice@example.com", alice)
    # Emoji/punct openers stay non-opening with a script closer.
    for op in ("💩", "、", "\uff01", "☃"):
        _scrub(f"a@b.com123{op}jos给alice@example.com", alice)
        assert service._is_prose_glue(op) and not service._is_script_prose(op), op
    # Script widening also applies to the closer run (seen opener 给 + script closer ｱ).
    _scrubs("a@b.com123给josｱalice@example.com", "a@b.com123给josｱANON", alice)
    _scrub("a@b.com123给jos💩alice@example.com", alice)
    # Predicate parity on the new blocks.
    for cp in (0xFF71, 0xFF66, 0xFFA1, 0x2A700, 0xF970, 0xD7B0, 0xA960, 0x30000):
        c = chr(cp)
        assert service._is_script_prose(c) and service._is_prose_glue(c), hex(cp)


def test_c15_long_vs_zwj_runs_stay_linear(core):
    # Reviewer perf shape: the all-glue run check must not rescan to the grapheme base
    # per VS/ZWJ char (quadratic on attacker-controlled note text).
    from saas.auth import service

    alice = service.canonical_email("alice@example.com")
    for glue in ("\U0001f4a9" + "\ufe0f" * 8000, "\U0001f468" + "\u200d" * 8000):
        text = f"a@b.com{glue}alice@example.com"
        t0 = time.perf_counter()
        assert service._scrub_email_text(text, alice, "ANON") == f"a@b.com{glue}ANON"
        assert time.perf_counter() - t0 < 2.0
    # Bare mid-run token start: _resolve_span's lead loop must not rescan to the base
    # per step either (254 steps x preceding VS run length).
    text = "\U0001f4a9" + "\ufe0f" * 20000 + "alice@example.com"
    t0 = time.perf_counter()
    assert service._scrub_email_text(text, alice, "ANON") == \
        "\U0001f4a9" + "\ufe0f" * 20000 + "ANON"
    assert time.perf_counter() - t0 < 2.0
