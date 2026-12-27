"""Cycle-10 auth fixes #259-#261: atext-prefix recovery, punycode TLD tokenising, glued spans."""
from __future__ import annotations

import time

from core_fixtures import core, make_user  # noqa: F401


def _delete(saas_db, user):
    from saas.auth import service

    service.delete_account(saas_db, user)
    saas_db.commit()
    saas_db.expire_all()


def test_delete_scrub_atext_prefix_key_value_and_url_contexts(core, saas_db):
    """#259 regression: email=/to=/?email=/user+tag=/URL-path prefixes are scrubbed again."""
    from saas.models.billing import PendingClaim
    from saas.models.security import SecurityEvent

    u = make_user(saas_db, "alice@example.com")
    anon = f"deleted-{u.id}@deleted.invalid"
    saas_db.add_all([
        SecurityEvent(kind="ctx_mixed", severity="low", detail={
            "key_eq": "email=alice@example.com",
            "query": "GET /x?email=alice@example.com",
            "mail_hdr": "to=alice@example.com, cc=alice@example.com",
            "plus_key": "user+tag=alice@example.com",
            "x_eq": "x=alice@example.com",
            "path": "https://example.com/alice@example.com",
            "path2": "x/alice@example.com",
            "cjk_tail": "email=alice@example.com安排",
            "controls": ["mailto:alice@example.com", "联系alice@example.com安排",
                         "(alice@example.com)", "mail alice@example.com."],
            "neighbours": ["email=xalice@example.com", "xalice@example.com",
                           "alice@example.com.au", "user+alice@example.com"],
            "key_map": {"email=alice@example.com": "seen"},
        }),
        SecurityEvent(kind="ctx_only_eq", severity="low", detail={"note": "email=alice@example.com"}),
        SecurityEvent(kind="ctx_only_url", severity="low",
                      detail={"note": "https://example.com/alice@example.com"}),
        PendingClaim(provider="bmc", external_id="pay:ctx", email="alice@example.com", event_type="one_off",
                     status="pending", payload={
                         "note": "email=alice@example.com",
                         "url": "https://example.com/alice@example.com",
                         "query": "GET /x?email=alice@example.com",
                         "key": {"email=alice@example.com": "seen"},
                         "email": "alice@example.com"}),
    ])
    saas_db.commit()
    _delete(saas_db, u)

    ev = saas_db.query(SecurityEvent).filter_by(kind="ctx_mixed").one()
    assert ev.detail == {
        "key_eq": f"email={anon}",
        "query": f"GET /x?email={anon}",
        "mail_hdr": f"to={anon}, cc={anon}",
        "plus_key": f"user+tag={anon}",
        "x_eq": f"x={anon}",
        "path": f"https://example.com/{anon}",
        "path2": f"x/{anon}",
        "cjk_tail": f"email={anon}安排",
        "controls": [f"mailto:{anon}", f"联系{anon}安排", f"({anon})", f"mail {anon}."],
        "neighbours": ["email=xalice@example.com", "xalice@example.com",
                       "alice@example.com.au", "user+alice@example.com"],
        "key_map": {f"email={anon}": "seen"},
    }
    assert saas_db.query(SecurityEvent).filter_by(kind="ctx_only_eq").one().detail == \
        {"note": f"email={anon}"}
    assert saas_db.query(SecurityEvent).filter_by(kind="ctx_only_url").one().detail == \
        {"note": f"https://example.com/{anon}"}
    claim = saas_db.query(PendingClaim).filter_by(external_id="pay:ctx").one()
    assert claim.email == anon and claim.payload == {
        "note": f"email={anon}", "url": f"https://example.com/{anon}",
        "query": f"GET /x?email={anon}", "key": {f"email={anon}": "seen"}, "email": anon}

    from saas.auth import service

    canon = service.canonical_email("alice@example.com")
    for text, expected in [
        ("email=alice@example.com", f"email={anon}"),
        ("to=alice@example.com, cc=alice@example.com", f"to={anon}, cc={anon}"),
        ("GET /x?email=alice@example.com", f"GET /x?email={anon}"),
        ("user+tag=alice@example.com", f"user+tag={anon}"),
        ("x/alice@example.com", f"x/{anon}"),
        ("https://example.com/alice@example.com", f"https://example.com/{anon}"),
        ("mailto:alice@example.com", f"mailto:{anon}"),
        ("联系alice@example.com安排", f"联系{anon}安排"),
        ("email=xalice@example.com", "email=xalice@example.com"),
    ]:
        assert service._mentions_email({"note": text}, canon) == (anon in expected), text
        assert service._scrub_email_text(text, canon, anon) == expected, text


def test_delete_scrub_punycode_tld_spellings(core, saas_db):
    """#260: xn-- punycode TLD spellings tokenise and IDNA-canonicalise like Unicode TLDs."""
    from saas.models.billing import PendingClaim
    from saas.models.security import SecurityEvent, SeenSignal

    u = make_user(saas_db, "user@пример.рф")
    anon = f"deleted-{u.id}@deleted.invalid"
    saas_db.add_all([
        SecurityEvent(kind="puny_tld", severity="low", detail={
            "puny_all": "wrote user@xn--e1afmkfd.xn--p1ai here",
            "puny_upper": "wrote USER@XN--E1AFMKFD.XN--P1AI here",
            "puny_tld": "wrote user@пример.xn--p1ai here",
            "puny_local": "wrote user@xn--e1afmkfd.рф here",
            "uni_upper": "wrote USER@ПРИМЕР.РФ here",
            "uni_lower": "wrote user@пример.рф here",
            "cjk_tail": "wrote user@xn--e1afmkfd.xn--p1ai安排",
            "keys": {"user@xn--e1afmkfd.xn--p1ai": "seen",
                     "USER@XN--E1AFMKFD.XN--P1AI": "seen"},
            "neighbour": "other@xn--e1afmkfd.xn--p1ai",
            "neighbour_tld": "user@xn--e1afmkfd.xn--p1ai.evil",
        }),
        PendingClaim(provider="bmc", external_id="pay:puny", email="user@xn--e1afmkfd.xn--p1ai",
                     event_type="one_off", status="pending", payload={
                         "note": "paid by user@xn--e1afmkfd.xn--p1ai",
                         "deep": {"list": ["from user@xn--e1afmkfd.xn--p1ai"]},
                         "email": "USER@XN--E1AFMKFD.XN--P1AI",
                         "supporter_email": "user@xn--e1afmkfd.xn--p1ai"}),
        SeenSignal(kind="email", value="user@xn--e1afmkfd.xn--p1ai", subject_kind="visitor", subject_id="v1"),
        SeenSignal(kind="email", value="USER@XN--E1AFMKFD.XN--P1AI", subject_kind="visitor", subject_id="v2"),
        SeenSignal(kind="email", value="other@xn--e1afmkfd.xn--p1ai", subject_kind="visitor", subject_id="v3"),
    ])
    saas_db.commit()
    _delete(saas_db, u)

    ev = saas_db.query(SecurityEvent).filter_by(kind="puny_tld").one()
    assert ev.detail == {
        "puny_all": f"wrote {anon} here",
        "puny_upper": f"wrote {anon} here",
        "puny_tld": f"wrote {anon} here",
        "puny_local": f"wrote {anon} here",
        "uni_upper": f"wrote {anon} here",
        "uni_lower": f"wrote {anon} here",
        "cjk_tail": f"wrote {anon}安排",
        "keys": {anon: "seen"},
        "neighbour": "other@xn--e1afmkfd.xn--p1ai",
        "neighbour_tld": "user@xn--e1afmkfd.xn--p1ai.evil",
    }
    claim = saas_db.query(PendingClaim).filter_by(external_id="pay:puny").one()
    assert claim.email == anon and claim.payload == {
        "note": f"paid by {anon}", "deep": {"list": [f"from {anon}"]},
        "email": anon, "supporter_email": anon}
    assert sorted(s.value for s in saas_db.query(SeenSignal).filter(SeenSignal.kind == "email").all()) == \
        ["other@xn--e1afmkfd.xn--p1ai"]

    from saas.auth import service

    canon = service._canonical_token("user@пример.рф")
    assert service._mentions_email({"note": "wrote user@xn--e1afmkfd.xn--p1ai here"}, canon)
    assert service._scrub_email_text("wrote USER@XN--E1AFMKFD.XN--P1AI here", canon, "ANON") == \
        "wrote ANON here"
    assert service._scrub_email_text("wrote user@xn--e1afmkfd.xn--p1ai.evil here", canon, "ANON") == \
        "wrote user@xn--e1afmkfd.xn--p1ai.evil here"


def test_delete_scrub_glued_two_address_spans(core, saas_db):
    """#261: a failed glued token retries at sub-address boundaries; neighbours stay byte-identical."""
    from saas.models.billing import PendingClaim
    from saas.models.security import SecurityEvent

    u = make_user(saas_db, "alice@example.com")
    anon = f"deleted-{u.id}@deleted.invalid"
    v = make_user(saas_db, "josé@gmail.com")
    vanon = f"deleted-{v.id}@deleted.invalid"
    saas_db.add_all([
        SecurityEvent(kind="glued", severity="low", detail={
            "cjk": "a@b.com给alice@example.com安排",
            "cjk_pair": "alice@example.com给alice@example.com",
            "cjk_then_other": "alice@example.com给bob@example.com安排",
            "neighbour": "a@b.com给xalice@example.com安排",
            "neighbour_tld": "a@b.com给alice@example.com.au安排",
            "key": {"a@b.com给alice@example.com安排": "seen"},
        }),
        SecurityEvent(kind="glued_uni", severity="low", detail={
            "note": "a@b.com给josé@gmail.com安排", "control": "联系josé@gmail.com安排"}),
        PendingClaim(provider="bmc", external_id="pay:glued", email="alice@example.com",
                     event_type="one_off", status="pending", payload={
                         "note": "paid a@b.com给alice@example.com安排", "email": "alice@example.com"}),
    ])
    saas_db.commit()
    _delete(saas_db, u)

    ev = saas_db.query(SecurityEvent).filter_by(kind="glued").one()
    assert ev.detail == {
        "cjk": f"a@b.com给{anon}安排",
        "cjk_pair": f"{anon}给{anon}",
        "cjk_then_other": f"{anon}给bob@example.com安排",
        "neighbour": "a@b.com给xalice@example.com安排",
        "neighbour_tld": "a@b.com给alice@example.com.au安排",
        "key": {f"a@b.com给{anon}安排": "seen"},
    }
    claim = saas_db.query(PendingClaim).filter_by(external_id="pay:glued").one()
    assert claim.email == anon and claim.payload == {
        "note": f"paid a@b.com给{anon}安排", "email": anon}
    assert saas_db.query(SecurityEvent).filter_by(kind="glued_uni").one().detail == {
        "note": "a@b.com给josé@gmail.com安排", "control": "联系josé@gmail.com安排"}

    _delete(saas_db, v)
    assert saas_db.query(SecurityEvent).filter_by(kind="glued_uni").one().detail == {
        "note": f"a@b.com给{vanon}安排", "control": f"联系{vanon}安排"}

    from saas.auth import service

    canon = service.canonical_email("alice@example.com")
    assert service._mentions_email({"note": "a@b.com给alice@example.com安排"}, canon)
    assert service._scrub_email_text("a@b.com给alice@example.com安排", canon, "ANON") == \
        "a@b.com给ANON安排"
    assert service._scrub_email_text("a@b.com+alice@example.com", canon, "ANON") == \
        "a@b.com+alice@example.com"
    assert service._scrub_email_text("a@b.comalice@example.com", canon, "ANON") == \
        "a@b.comalice@example.com"


def test_auth_c10_perf_bounds_on_adversarial_inputs(core):
    """Perf guard for the added prefix/glue recovery: 100KB adversarial shapes finish promptly."""
    from saas.auth import service

    canon = service.canonical_email("alice@example.com")
    xaa = "x@" + "a" * 100_000
    cjk = "联系" * 20_000 + "alice@example.com"
    bad_prefixes = "email=xalice@example.com " * 4000
    good_prefixes = "email=" * 20_000 + "alice@example.com"
    for text, expected in [
        (xaa, xaa),
        (cjk, "联系" * 20_000 + "ANON"),
        (bad_prefixes, bad_prefixes),
        (good_prefixes, "email=" * 20_000 + "ANON"),
    ]:
        t0 = time.perf_counter()
        out = service._scrub_email_text(text, canon, "ANON")
        elapsed = time.perf_counter() - t0
        assert out == expected, len(text)
        assert elapsed < 3.0, (len(text), elapsed)
        assert service._mentions_email({"note": text}, canon) == ("ANON" in expected), len(text)
