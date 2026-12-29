"""Cycle-11 auth fixes #269-#271: retry boundaries, IDNA2008 A-labels, scrub perf."""
from __future__ import annotations

import time

import pytest

from core_fixtures import core, make_user  # noqa: F401


def _delete(saas_db, user):
    from saas.auth import service

    service.delete_account(saas_db, user)
    saas_db.commit()
    saas_db.expire_all()


# ---- #269 REGRESSION: retry must not split another mailbox's non-ASCII local ----------------------

def test_delete_scrub_keeps_other_non_ascii_locals_intact(core, saas_db):
    from saas.models.billing import PendingClaim
    from saas.models.security import SecurityEvent

    u = make_user(saas_db, "alice@example.com")
    anon = f"deleted-{u.id}@deleted.invalid"
    saas_db.add_all([
        SecurityEvent(kind="c11_mixed", severity="low", detail={
            "other_nonascii": "joséalice@example.com",
            "other_combining": "jose\u0301alice@example.com",
            "other_eq": "x=joséalice@example.com",
            "key": {"joséalice@example.com": "seen"},
            "target": "alice@example.com",
            "control": "joséxalice@example.com",
            "target_eq": "email=alice@example.com",
        }),
        SecurityEvent(kind="c11_fp_only", severity="low", detail={"note": "joséalice@example.com"}),
        PendingClaim(provider="bmc", external_id="pay:c11", email="alice@example.com", event_type="one_off",
                     status="pending", claimed_by=u.id, payload={
                         "target": "alice@example.com",
                         "other_note": "contact joséalice@example.com",
                         "other_email": "joséalice@example.com"}),
    ])
    saas_db.commit()
    _delete(saas_db, u)

    ev = saas_db.query(SecurityEvent).filter_by(kind="c11_mixed").one()
    assert ev.detail == {
        "other_nonascii": "joséalice@example.com",
        "other_combining": "jose\u0301alice@example.com",
        "other_eq": "x=joséalice@example.com",
        "key": {"joséalice@example.com": "seen"},
        "target": anon,
        "control": "joséxalice@example.com",
        "target_eq": f"email={anon}",
    }
    assert saas_db.query(SecurityEvent).filter_by(kind="c11_fp_only").one().detail == \
        {"note": "joséalice@example.com"}
    claim = saas_db.query(PendingClaim).filter_by(external_id="pay:c11").one()
    assert claim.email == anon and claim.payload == {
        "target": anon, "other_note": "contact joséalice@example.com",
        "other_email": "joséalice@example.com"}

    from saas.auth import service

    alice = service.canonical_email("alice@example.com")
    for text in ("joséalice@example.com", "bobéalice@example.com", "jose\u0301alice@example.com",
                 "x=joséalice@example.com", "joséXalice@example.com", "josé-alice@example.com",
                 "josé.alice@example.com", "xalice@example.com", "alice@example.com.au",
                 "alice@x.evil", "a@b.com+alice@example.com", "a@b.comalice@example.com",
                 "x联系alice@example.com", "a@b.com给joséalice@example.com",
                 # Reviewer round-2 HIGH: glue extension beyond the regex match must not absorb
                 # a protected local's ASCII prefix and split at its internal non-ASCII char.
                 "a@b.com123joséalice@example.com", "a@b.com" + "x" * 70 + "joséalice@example.com",
                 "a@b.xn--p1aijoséalice@example.com", "a@b.com123-joséalice@example.com",
                 "a@b.com123jo-séalice@example.com", "a@b.com123jos\U0001f600alice@example.com",
                 "a@b.com123jose\u0301alice@example.com", "a@b.comjoséalice@example.com",
                 # Reviewer round-3: non-Latin-script and misnamed-letter locals are protected too.
                 "a@b.comjosприветalice@example.com", "a@b.com123приветalice@example.com",
                 "a@b.comjosαλφαalice@example.com", "a@b.comjosשלוםalice@example.com",
                 "a@b.comªalice@example.com", "a@b.comµalice@example.com",
                 "a@b.com©éalice@example.com", "a@b.com💩éalice@example.com",
                 # Reviewer round-2 HIGH: maximal-path lead trim must not step over letters.
                 "приветalice@example.com", "éalice@example.com", "αλφαalice@example.com",
                 "שלוםalice@example.com"):
        assert not service._mentions_email({"note": text}, alice), text
        assert service._scrub_email_text(text, alice, "ANON") == text, text
        assert service._scrub_email({"note": text, text: "seen"}, "alice@example.com", "ANON") == \
            {"note": text, text: "seen"}, text

    for text, expected in [
        ("email=alice@example.com", "email=ANON"),
        ("x=alice@example.com", "x=ANON"),
        ("user+tag=alice@example.com", "user+tag=ANON"),
        ("x/alice@example.com", "x/ANON"),
        ("https://example.com/alice@example.com", "https://example.com/ANON"),
        ("a@b.com给alice@example.com安排", "a@b.com给ANON安排"),
        ("a@b.com给alice@example.com", "a@b.com给ANON"),
        # Reviewer #269 follow-up: first domain match may stop before the second local (TLD
        # 63-char cap mid-run, emoji non-word glue, punycode TLD alternative, digit tail) —
        # glue retry must still fire at the first address-able char after the glue run.
        ("a@b.com" + "给" * 59 + "alice@example.com", "a@b.com" + "给" * 59 + "ANON"),
        ("a@b.com" + "给" * 60 + "alice@example.com", "a@b.com" + "给" * 60 + "ANON"),
        ("a@b.com" + "给" * 70 + "alice@example.com", "a@b.com" + "给" * 70 + "ANON"),
        ("a@b.com" + "给" * 100 + "alice@example.com", "a@b.com" + "给" * 100 + "ANON"),
        ("a@b.com\U0001f600alice@example.com", "a@b.com\U0001f600ANON"),
        ("a@b.xn--p1ai给alice@example.com", "a@b.xn--p1ai给ANON"),
        ("a@b.com123给alice@example.com", "a@b.com123给ANON"),
        # Reviewer round-4 F1: every non-ASCII run in the extension past the regex match is a
        # glue candidate, not only the first (second digit fragment / prose word before target).
        ("a@b.com123给456给alice@example.com", "a@b.com123给456给ANON"),
        ("a@b.com给商家123元456后联系alice@example.com", "a@b.com给商家123元456后联系ANON"),
        ("a@b.com" + "给a" * 31 + "给alice@example.com", "a@b.com" + "给a" * 31 + "给ANON"),
        ("a@b.com" + "给x" * 31 + "给alice@example.com", "a@b.com" + "给x" * 31 + "给ANON"),
        # Reviewer round-2: trailing punctuation before glue, CJK-labelled first domain.
        ("a@b.com-给alice@example.com", "a@b.com-给ANON"),
        ("a@b.com.给alice@example.com", "a@b.com.给ANON"),
        ("a@b.com_给alice@example.com", "a@b.com_给ANON"),
        ("a@b.com!给alice@example.com", "a@b.com!给ANON"),
        ("a@b.com%给alice@example.com", "a@b.com%给ANON"),
        ("a@b.xn--p1ai-给alice@example.com", "a@b.xn--p1ai-给ANON"),
        ("a@\u4e2d\u6587.com给alice@example.com", "a@\u4e2d\u6587.com给ANON"),
        # Reviewer round-3: glue candidates must not starve the separator candidate.
        ("x=alice@example.com给a给a给a给a@z.com", "x=ANON给a给a给a给a@z.com"),
        ("联系alice@example.com安排", "联系ANON安排"),
        ("mailto:alice@example.com", "mailto:ANON"),
    ]:
        assert service._mentions_email({"note": text}, alice), text
        assert service._scrub_email_text(text, alice, "ANON") == expected, text
        assert service._scrub_email({"note": text}, "alice@example.com", "ANON") == \
            {"note": expected}, text

    for target, text in [
        ("alice@gmail.com", "joséalice@gmail.com"),
        ("alice@gmail.com", "joséa.li.ce@gmail.com"),
        ("alice@gmail.com", "bobéalice@gmail.com"),
        ("josé@example.com", "joséjosé@example.com"),
        ("josé@example.com", "bobéjosé@example.com"),
        ("josé@gmail.com", "bobéjosé@gmail.com"),
    ]:
        canon = service._canonical_token(target)
        assert not service._mentions_email({"note": text}, canon), (target, text)
        assert service._scrub_email_text(text, canon, "ANON") == text, (target, text)
    # Reviewer follow-up HIGH: a glue hit starting exactly at a run whose preceding char is
    # local content splits a longer mailbox (xémile@, x中文@) — must stay byte-identical.
    for target, text in [
        ("émile@example.com", "a@b.com给xémile@example.com"),
        ("émile@example.com", "a@b.com给bonjourémile@example.com"),
        ("émile@example.com", "a@b.com给1émile@example.com"),
        ("émile@example.com", "a@b.com给_émile@example.com"),
        ("émile@example.com", "a@b.comxémile@example.com"),
        ("中文@example.com", "a@b.com给x中文@example.com"),
        ("💩@example.com", "a@b.com给x💩@example.com"),
        ("émile@example.com", "éémile@example.com"),
    ]:
        canon = service._canonical_token(target)
        assert not service._mentions_email({"note": text}, canon), (target, text)
        assert service._scrub_email_text(text, canon, "ANON") == text, (target, text)
    for target, text, expected in [
        ("josé@example.com", "x josé@example.com", "x ANON"),
        ("josé@gmail.com", "联系josé@gmail.com", "联系ANON"),
        ("josé@gmail.com", "a@b.com给josé@gmail.com安排", "a@b.com给ANON安排"),
        # Reviewer follow-up: within-kind starvation — many internal glue runs in the target
        # local itself must not burn the cap before the true glue candidate.
        ("é" + "aé" * 12 + "z@example.com",
         "a@b.com给" + "é" + "aé" * 12 + "z@example.com", "a@b.com给ANON"),
        ("alice" + "给a" * 8 + "@example.com",
         "a@b.com给" + "alice" + "给a" * 8 + "@example.com", "a@b.com给ANON"),
        # Reviewer round-2 MEDIUM: target in the middle of many glue/separator runs.
        ("alice给a给a给a给a@example.com",
         "a@b.com给a给b给c给d给alice给a给a给a给a@example.com", "a@b.com给a给b给c给d给ANON"),
        ("alice=========a@example.com",
         "a@b.com=========alice=========a@example.com", "a@b.com=========ANON"),
        # Reviewer round-4 F2: target in the middle of 32 separator / 31 glue runs each side
        # must not starve at the per-kind retry cap (global budget still bounds total work).
        ("alice" + "=a" * 32 + "@example.com",
         "a@b.com" + "=a" * 32 + "=" + "alice" + "=a" * 32 + "@example.com",
         "a@b.com" + "=a" * 32 + "=ANON"),
        ("alice" + "给x" * 31 + "@example.com",
         "a@b.com" + "给x" * 31 + "给" + "alice" + "给x" * 31 + "@example.com",
         "a@b.com" + "给x" * 31 + "给ANON"),
        # Reviewer round-5: NFC pairs composing with a ccc==0 Mc second (Bengali/Tamil
        # vowel signs) shrink by 1 — the candidate prefilter's shrink bound must cover them.
        ("\u0995\u09cb@example.com", "x=\u0995\u09c7\u09be@example.com", "x=ANON"),
        ("\u0b95\u0bca@example.com",
         "a@b.com" + "给a" * 20 + "给" + "\u0b95\u0bc6\u0bbe@example.com",
         "a@b.com" + "给a" * 20 + "给ANON"),
        # Reviewer round-2: glued target whose local itself starts non-ASCII.
        ("émile@example.com", "a@b.com给émile@example.com", "a@b.com给ANON"),
        ("中文@example.com", "a@b.com给中文@example.com", "a@b.com给ANON"),
        ("💩@example.com", "a@b.com给💩@example.com", "a@b.com给ANON"),
        # Reviewer follow-up: direct glue tries must not starve the trim try for a
        # non-ASCII-initial glued target (8 earlier runs exhaust a shared cap).
        ("émile@example.com",
         "a@b.com" + "".join("给" + c for c in "abcdefgh") + "给émile@example.com",
         "a@b.com" + "".join("给" + c for c in "abcdefgh") + "给ANON"),
        ("émile@example.com",
         "a@b.com" + "".join("给" + c for c in "abcdefg") + "给émile@example.com",
         "a@b.com" + "".join("给" + c for c in "abcdefg") + "给ANON"),
    ]:
        canon = service._canonical_token(target)
        assert service._mentions_email({"note": text}, canon), (target, text)
        assert service._scrub_email_text(text, canon, "ANON") == expected, (target, text)


# ---- #270 IDNA2008 A-labels ------------------------------------------------------------------------

def test_delete_scrub_idna2008_punycode_labels(core, saas_db):
    from saas.models.billing import PendingClaim
    from saas.models.security import SecurityEvent, SeenSignal

    from saas.auth import service

    assert service._canon_domain("xn--strae-oqa.de") == "straße.de"
    assert service._canon_domain("XN--STRAE-OQA.DE") == "straße.de"
    assert service._canon_domain("xn--fa-hia.de") == "faß.de"
    assert service._canon_domain("xn--bcher-kva.example") == "bücher.example"
    assert service._canon_domain("xn--e1afmkfd.xn--p1ai") == "пример.рф"
    assert service._canon_domain("xn--n3h.com") == "☃.com"
    assert service._canon_domain("xn--ls8h.la") == "💩.la"
    assert service._canon_domain("xn--abc-.de") == "xn--abc-.de"
    # Reviewer #270 follow-up: non-canonical A-labels that normalise_email rejects at signup
    # (ẞ xn--kkg, Å xn--72g, ligatures ﬁ/ﬀ, ①, ΣΣ, NFD-é) must stay as written, not decode.
    for kept in ("xn--kkg.de", "xn--72g.de", "xn--jm6c.de", "xn--im6c.de", "xn--orh.de",
                 "xn--7waa.de", "xn--e-xbb.de"):
        assert service._canon_domain(kept) == kept, kept
        with pytest.raises(service.ApiError):
            service.normalise_email("u@" + kept)
    # Reviewer round-4 F3: decodes signup's UTS46 fold would change/strip are a third
    # canonical form (xn--hsg decodes to ᾳ but signup stores αι) — stay as written.
    for kept, uni in (("xn--hsg.de", "αι.de"), ("xn--a-i89h.de", "a.de"), ("xn--ab-80o.de", "ab.de"),
                      ("xn--ab-r13a.de", "a.b.de")):  # decodes to a。b: dot-translation is not a fixed point
        assert service._canon_domain(kept) == kept, kept
        with pytest.raises(service.ApiError):
            service.normalise_email("u@" + kept)
        assert service._canonical_token("u@" + kept) != service._canonical_token("u@" + uni), kept
    assert service._canon_domain("xn--zca.de") == "ß.de"  # canonical ß A-label still decodes
    assert service._canon_domain("xn--9ca.de") == "é.de"
    assert service._canonical_token("u@xn--kkg.de") != service._canonical_token("u@ß.de")
    assert service._canonical_token("u@xn--72g.de") != service._canonical_token("u@å.de")
    assert service._scrub_email_text("wrote u@xn--kkg.de here", "u@ß.de", "ANON") == \
        "wrote u@xn--kkg.de here"
    assert service._scrub_email_text("wrote u@xn--jm6c.de here", "u@fi.de", "ANON") == \
        "wrote u@xn--jm6c.de here"
    # Reviewer round-2: unicode labels fold like normalise_email's UTS46 mapping.
    assert service._canon_domain("ſ.de") == "s.de"
    assert service._canon_domain("µ.de") == "μ.de"
    assert service._canon_domain("ａｂｃ.de") == "abc.de"
    assert service._canon_domain("①.de") == "1.de"
    assert service._canon_domain("ﬁ.de") == "fi.de"
    assert service._scrub_email_text("wrote u@ſ.de here", "u@s.de", "ANON") == "wrote ANON here"
    assert service._scrub_email_text("wrote u@①.de here", "u@1.de", "ANON") == "wrote ANON here"
    # Ideographic dots split labels like normalise_email; other separator folds stay written.
    assert service._canon_domain("a。b.de") == "a.b.de"
    assert service._canon_domain("½.de") == "½.de"
    assert service._canon_domain("xn--a/-hia.de") == "xn--a/-hia.de"
    # Reviewer follow-up: the fold must be reachable in free text, not only via _canon_domain.
    dot_canon = service.canonical_email("u@a.b.de")
    for dot in ("。", "．", "｡"):
        text = f"wrote u@a{dot}b.de here"
        assert service._canonical_token(f"u@a{dot}b.de") == dot_canon, dot
        assert service.normalise_email(f"u@a{dot}b.de") == "u@a.b.de", dot
        assert service._mentions_email({"note": text}, dot_canon), dot
        assert service._scrub_email_text(text, dot_canon, "ANON") == "wrote ANON here", dot
        assert service._scrub_email({"note": text}, "u@a.b.de", "ANON") == {"note": "wrote ANON here"}, dot
    # Reviewer follow-up: fold trigger must cover every spelling signup folds (VS, digraph,
    # CJK-compat square word), proven against normalise_email and at scrub level.
    for folded_dom in ("a\ufe0f.de", "\u01c6.de", "\u3300.de"):
        stored = service.normalise_email("u@" + folded_dom)
        assert service._canon_domain(folded_dom) == stored.partition("@")[2], folded_dom
        assert service._canonical_token("u@" + folded_dom) == service.canonical_email(stored), folded_dom
        canon = service._canonical_token(stored)
        assert service._scrub_email_text(f"wrote u@{folded_dom} here", canon, "ANON") == \
            "wrote ANON here", folded_dom
    # Reviewer follow-up: filler/ypogegrammeni/lunate-sigma/Kangxi folds align with signup too.
    for folded_dom in ("a\u3164b.de", "a\u115fb.de", "a\u17b4b.de", "\u1fb3.de", "\u1f88.de",
                       "\u03f2.de", "\u2f00.de", "a\u2f30b.de", "a\u24b6b.de", "a\u2de0b.de",
                       "a\u180fb.de"):
        stored = service.normalise_email("u@" + folded_dom)
        assert service._canon_domain(folded_dom) == stored.partition("@")[2], folded_dom
        canon = service._canonical_token(stored)
        assert service._scrub_email_text(f"wrote u@{folded_dom} here", canon, "ANON") == \
            "wrote ANON here", folded_dom
    # No over-fold: separator-producing folds stay as written (½ kept above).
    assert service._canon_domain("a／b.de") == "a／b.de"
    assert service._canon_domain("a\u3000b.de") == "a\u3000b.de"
    assert service._canon_domain("a：b.de") == "a：b.de"  # folds to ':' separator: kept
    assert service._canon_domain("a\ufe18b.de") == "a\ufe18b.de"  # folds to bracket: kept
    assert service._canon_domain("\u249c.de") == "\u249c.de"  # parenthesised a folds to (a): kept
    assert service.normalise_email("u@xn--strae-oqa.de") == "u@straße.de"
    assert service._canonical_token("u@xn--strae-oqa.de") == service._canonical_token("u@straße.de")
    assert service.canonical_email(service.normalise_email("u@xn--strae-oqa.de")) == "u@straße.de"

    u = make_user(saas_db, "u@straße.de")
    anon = f"deleted-{u.id}@deleted.invalid"
    saas_db.add_all([
        SecurityEvent(kind="idna2008", severity="low", detail={
            "uni": "wrote u@straße.de here",
            "puny": "wrote u@xn--strae-oqa.de here",
            "upper": "wrote U@XN--STRAE-OQA.DE here",
            "neighbour": "wrote other@xn--strae-oqa.de here",
            "neighbour_uni": "wrote u@strasse.de here"}),
        PendingClaim(provider="bmc", external_id="pay:idna2008", email="u@xn--strae-oqa.de",
                     event_type="one_off", status="pending", payload={
                         "note": "paid by u@xn--strae-oqa.de", "email": "u@xn--strae-oqa.de"}),
        SeenSignal(kind="email", value="u@xn--strae-oqa.de", subject_kind="visitor", subject_id="v1"),
        SeenSignal(kind="email", value="U@XN--STRAE-OQA.DE", subject_kind="visitor", subject_id="v2"),
        SeenSignal(kind="email", value="other@xn--strae-oqa.de", subject_kind="visitor", subject_id="v3"),
    ])
    saas_db.commit()
    _delete(saas_db, u)

    ev = saas_db.query(SecurityEvent).filter_by(kind="idna2008").one()
    assert ev.detail == {
        "uni": f"wrote {anon} here", "puny": f"wrote {anon} here", "upper": f"wrote {anon} here",
        "neighbour": "wrote other@xn--strae-oqa.de here", "neighbour_uni": "wrote u@strasse.de here"}
    claim = saas_db.query(PendingClaim).filter_by(external_id="pay:idna2008").one()
    assert claim.email == anon and claim.payload == {"note": f"paid by {anon}", "email": anon}
    assert [s.value for s in saas_db.query(SeenSignal).filter(SeenSignal.kind == "email").all()] == \
        ["other@xn--strae-oqa.de"]

    puny_canon = service._canonical_token("u@xn--strae-oqa.de")
    uni_canon = service._canonical_token("u@straße.de")
    assert service._scrub_email_text("wrote u@straße.de here", puny_canon, "ANON") == "wrote ANON here"
    assert service._scrub_email_text("wrote u@xn--strae-oqa.de here", uni_canon, "ANON") == \
        "wrote ANON here"
    assert service._scrub_email_text("wrote u@xn--fa-hia.de here", "u@faß.de", "ANON") == "wrote ANON here"
    assert service._scrub_email_text("wrote u@xn--n3h.com here", "u@☃.com", "ANON") == "wrote ANON here"


def test_delete_scrub_ideographic_dot_domains(core, saas_db):
    from saas.models.billing import PendingClaim
    from saas.models.security import SecurityEvent, SeenSignal

    u = make_user(saas_db, "u@a.b.de")
    anon = f"deleted-{u.id}@deleted.invalid"
    saas_db.add_all([
        SecurityEvent(kind="dotfold", severity="low", detail={
            "ideo": "wrote u@a。b.de here",
            "full": "wrote u@a．b.de here",
            "half": "wrote u@a｡b.de here",
            "plain": "wrote u@a.b.de here",
            "neighbour": "wrote other@a。b.de here",
            "suffix": "wrote u@a。b.de.evil here"}),
        PendingClaim(provider="bmc", external_id="pay:dotfold", email="u@a。b.de",
                     event_type="one_off", status="pending", payload={
                         "note": "paid by u@a｡b.de", "email": "u@a．b.de"}),
        SeenSignal(kind="email", value="u@a。b.de", subject_kind="visitor", subject_id="vd1"),
        SeenSignal(kind="email", value="other@a。b.de", subject_kind="visitor", subject_id="vd2"),
    ])
    saas_db.commit()
    _delete(saas_db, u)

    ev = saas_db.query(SecurityEvent).filter_by(kind="dotfold").one()
    assert ev.detail == {
        "ideo": f"wrote {anon} here", "full": f"wrote {anon} here", "half": f"wrote {anon} here",
        "plain": f"wrote {anon} here", "neighbour": "wrote other@a。b.de here",
        "suffix": "wrote u@a。b.de.evil here"}
    claim = saas_db.query(PendingClaim).filter_by(external_id="pay:dotfold").one()
    assert claim.email == anon and claim.payload == {"note": f"paid by {anon}", "email": anon}
    assert [s.value for s in saas_db.query(SeenSignal).filter(SeenSignal.kind == "email").all()] == \
        ["other@a。b.de"]


def test_delete_scrub_folded_ascii_and_gmail_dot_db(core, saas_db):
    # Reviewer follow-up: unicode fold spellings of an ASCII inbox (ſ -> s, gmail。com) must
    # survive neither the SecurityEvent LIKE prefilter nor the SeenSignal prefilter.
    from saas.models.security import SecurityEvent, SeenSignal

    u = make_user(saas_db, "u@s.de")
    g = make_user(saas_db, "alice@gmail.com")
    anon_u = f"deleted-{u.id}@deleted.invalid"
    anon_g = f"deleted-{g.id}@deleted.invalid"
    saas_db.add_all([
        SecurityEvent(kind="foldascii", severity="low", detail={
            "fold": "wrote u@ſ.de here", "neighbour": "wrote other@ſ.de here"}),
        SecurityEvent(kind="gmaildot", severity="low", detail={
            "gdot": "paid by alice@gmail。com", "plain": "alice@gmail.com here"}),
        SeenSignal(kind="email", value="u@ſ.de", subject_kind="visitor", subject_id="vf1"),
        SeenSignal(kind="email", value="other@ſ.de", subject_kind="visitor", subject_id="vf2"),
    ])
    saas_db.commit()
    _delete(saas_db, u)
    ev = saas_db.query(SecurityEvent).filter_by(kind="foldascii").one()
    assert ev.detail == {"fold": f"wrote {anon_u} here", "neighbour": "wrote other@ſ.de here"}
    assert [s.value for s in saas_db.query(SeenSignal).filter(SeenSignal.kind == "email").all()] == \
        ["other@ſ.de"]
    _delete(saas_db, g)
    ev = saas_db.query(SecurityEvent).filter_by(kind="gmaildot").one()
    assert ev.detail == {"gdot": f"paid by {anon_g}", "plain": f"{anon_g} here"}


# ---- #271 perf: lane worst shape + dense separator recovery ---------------------------------------

def test_auth_c11_perf_worst_retry_dotless_shape(core):
    from saas.auth import service

    canon = service.canonical_email("alice@example.com")
    unit = "=" * 8 + "a" * 200 + "@" + "y" * 60 + (".b" * 20) + " "
    text = (unit * (100_000 // len(unit) + 1))[:100_000]
    assert len(text) == 100_000
    t0 = time.perf_counter()
    out = service._scrub_email_text(text, canon, "ANON")
    elapsed = time.perf_counter() - t0
    assert out == text
    assert elapsed < 2.0, elapsed
    t0 = time.perf_counter()
    assert not service._mentions_email({"note": text}, canon)
    assert time.perf_counter() - t0 < 2.0

    dense = "email=alice@example.com " * 2000
    t0 = time.perf_counter()
    assert service._scrub_email_text(dense, canon, "ANON") == "email=ANON " * 2000
    assert time.perf_counter() - t0 < 2.0

    # Dense failed tokens ahead of a late glued target: the global retry budget must not be
    # exhausted before reaching it, and the failed maximal span must not swallow it whole.
    late_prefix = "========a@b.co " * 6000
    assert service._scrub_email_text(late_prefix + "email=alice@example.com", canon, "ANON") == \
        late_prefix + "email=ANON"
    assert service._mentions_email({"note": late_prefix + "email=alice@example.com"}, canon)

    # Reviewer #271 follow-up shape: separator retries re-resolving the same expensive domain
    # (b*50.ci + 200 glued CJK) must stay linear and under the 2s bound at 100KB.
    rev_unit = "=" * 8 + "a@" + "b" * 50 + ".ci" + "给" * 200 + " "
    rev_text = (rev_unit * (100_000 // len(rev_unit) + 1))[:100_000]
    t0 = time.perf_counter()
    assert service._scrub_email_text(rev_text, canon, "ANON") == rev_text
    assert time.perf_counter() - t0 < 2.0
    t0 = time.perf_counter()
    assert not service._mentions_email({"note": rev_text}, canon)
    assert time.perf_counter() - t0 < 2.0

    # Reviewer round-3: distinct unicode domains must not defeat the canon path (fold cost
    # is cached per label and gated to compatibility characters).
    uni_text = "".join(f"a@b{i}ſ.de" + "给" * 60 + " " for i in range(3000))[:100_000]
    assert len(uni_text) == 100_000
    t0 = time.perf_counter()
    assert service._scrub_email_text(uni_text, canon, "ANON") == uni_text
    assert time.perf_counter() - t0 < 2.0

    # Reviewer follow-up: distinct punycode labels must not defeat the whole-domain cache
    # when the domain shrinks one glue char at a time (cache is per label).
    puny_text = "".join(f"a@xn--bcher-kva{i}.de" + "给" * 60 + " " for i in range(3000))[:100_000]
    assert len(puny_text) == 100_000
    t0 = time.perf_counter()
    assert service._scrub_email_text(puny_text, canon, "ANON") == puny_text
    assert time.perf_counter() - t0 < 2.0
    t0 = time.perf_counter()
    assert not service._mentions_email({"note": puny_text}, canon)
    assert time.perf_counter() - t0 < 2.0

    # Reviewer round-4 follow-up: repeated multi-run extension spans (non-target) must stay
    # under the bound — per-token candidate tries dominate, so this shapes the try cost.
    adv_unit = "a@b.com" + "给a" * 31 + "给bob@example.com "
    adv_text = (adv_unit * (100_000 // len(adv_unit) + 1))[:100_000]
    assert len(adv_text) == 100_000
    t0 = time.perf_counter()
    assert service._scrub_email_text(adv_text, canon, "ANON") == adv_text
    assert time.perf_counter() - t0 < 2.0
    t0 = time.perf_counter()
    assert not service._mentions_email({"note": adv_text}, canon)
    assert time.perf_counter() - t0 < 2.0
