"""Cycle-11 auth fixes #269-#271: retry boundaries, IDNA2008 A-labels, scrub perf."""
from __future__ import annotations

import time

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
                 "x联系alice@example.com", "a@b.com给joséalice@example.com"):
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
    for target, text, expected in [
        ("josé@example.com", "x josé@example.com", "x ANON"),
        ("josé@gmail.com", "联系josé@gmail.com", "联系ANON"),
        ("josé@gmail.com", "a@b.com给josé@gmail.com安排", "a@b.com给ANON安排"),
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


# ---- #271 perf: lane worst shape + dense separator recovery ---------------------------------------

def test_auth_c11_perf_worst_retry_dotless_shape(core):
    from saas.auth import service

    canon = service.canonical_email("alice@example.com")
    unit = "=" * 8 + "a" * 200 + "@" + "y" * 60 + (".b" * 20) + " "
    text = (unit * (100_000 // len(unit) + 1))[:99_820]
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
