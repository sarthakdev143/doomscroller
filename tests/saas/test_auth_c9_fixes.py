"""Cycle-9 auth fixes #251-#253: deletion-scrub tokeniser + non-ASCII prefilter residuals."""
from __future__ import annotations

import time

from core_fixtures import core, make_user  # noqa: F401


def _delete(saas_db, user):
    from saas.auth import service

    service.delete_account(saas_db, user)
    saas_db.commit()
    saas_db.expire_all()


# ---- #251 CJK/Unicode-letter neighbours no longer hide address tokens ------------------------------

def test_delete_scrub_cjk_adjacent_ascii_and_unicode_addresses(core, saas_db):
    """#251 regression: addresses glued to CJK prose on either side are scrubbed; neighbours survive."""
    from saas.models.billing import PendingClaim
    from saas.models.security import SecurityEvent

    u = make_user(saas_db, "alice@example.com")
    anon = f"deleted-{u.id}@deleted.invalid"
    make_user(saas_db, "xalice@example.com")
    saas_db.add_all([
        SecurityEvent(kind="cjk_ascii", severity="low", detail={
            "note": "联系alice@example.com安排", "both": "联系alice@example.com安排谢谢",
            "tail": "alice@example.com安排", "head": "联系alice@example.com",
            "neighbour_head": "联系xalice@example.com安排",
            "neighbour_tld": "联系alice@example.com.au安排",
            "other": "keep@example.com"}),
        PendingClaim(provider="bmc", external_id="pay:cjk", email="alice@example.com", event_type="one_off",
                     status="pending", payload={"note": "联系alice@example.com安排", "email": "alice@example.com"}),
    ])
    saas_db.commit()
    _delete(saas_db, u)

    ev = saas_db.query(SecurityEvent).filter_by(kind="cjk_ascii").one()
    assert ev.detail == {
        "note": f"联系{anon}安排", "both": f"联系{anon}安排谢谢",
        "tail": f"{anon}安排", "head": f"联系{anon}",
        "neighbour_head": "联系xalice@example.com安排",
        "neighbour_tld": "联系alice@example.com.au安排",
        "other": "keep@example.com"}
    claim = saas_db.query(PendingClaim).filter_by(external_id="pay:cjk").one()
    assert claim.email == anon and claim.payload == {"note": f"联系{anon}安排", "email": anon}


def test_delete_scrub_cjk_adjacent_unicode_address(core, saas_db):
    from saas.models.security import SecurityEvent

    u = make_user(saas_db, "josé@gmail.com")
    anon = f"deleted-{u.id}@deleted.invalid"
    saas_db.add(SecurityEvent(kind="cjk_uni", severity="low", detail={
        "note": "邮箱josé@gmail.com", "both": "联系josé@gmail.com安排",
        "alias": "联系j.osé+x@googlemail.com安排", "neighbour": "联系ajosé@gmail.com安排"}))
    saas_db.commit()
    _delete(saas_db, u)

    ev = saas_db.query(SecurityEvent).filter_by(kind="cjk_uni").one()
    assert ev.detail == {"note": f"邮箱{anon}", "both": f"联系{anon}安排",
                         "alias": f"联系{anon}安排", "neighbour": "联系ajosé@gmail.com安排"}


def test_tokeniser_mentions_gate_and_shared_spans(core):
    from saas.auth import service

    canon = service.canonical_email("alice@example.com")
    assert service._mentions_email({"note": "联系alice@example.com安排"}, canon)
    assert service._mentions_email({"联系alice@example.com安排": 1}, canon)
    assert not service._mentions_email({"note": "联系xalice@example.com安排"}, canon)
    assert service._scrub_email_text("联系alice@example.com安排", canon, "ANON") == "联系ANON安排"


# ---- #252 uppercase/mixed-case non-ASCII spellings + SeenSignal selection ---------------------------

def test_delete_scrub_uppercase_non_ascii_local_and_domain(core, saas_db):
    from saas.models.core import User
    from saas.models.security import SecurityEvent

    u = make_user(saas_db, "josé@gmail.com")
    anon = f"deleted-{u.id}@deleted.invalid"
    make_user(saas_db, "ajosé@gmail.com")
    make_user(saas_db, "otro@example.com")
    saas_db.add_all([
        SecurityEvent(kind="upper_gmail", severity="low", detail={
            "a": "from JOSÉ@gmail.com",
            "b": "J.OSÉ+x@GOOGLEMAIL.COM wrote",
            "control": "from josé@gmail.com and j.osé+x@googlemail.com",
            "other": "OTRO@example.com"}),
        SecurityEvent(kind="upper_mixed", severity="low", detail={
            "note": "wrote jOsÉ+x@Gmail.COM and JOSé@gmail.com"}),
    ])
    saas_db.commit()
    _delete(saas_db, u)

    ev = saas_db.query(SecurityEvent).filter_by(kind="upper_gmail").one()
    assert ev.detail == {"a": f"from {anon}", "b": f"{anon} wrote",
                         "control": f"from {anon} and {anon}", "other": "OTRO@example.com"}
    mixed = saas_db.query(SecurityEvent).filter_by(kind="upper_mixed").one()
    assert mixed.detail == {"note": f"wrote {anon} and {anon}"}
    assert saas_db.query(User).filter_by(email="ajosé@gmail.com").count() == 1


def test_delete_scrub_uppercase_non_ascii_domain(core, saas_db):
    from saas.models.security import SecurityEvent, SeenSignal

    u = make_user(saas_db, "user@пример.рф")
    anon = f"deleted-{u.id}@deleted.invalid"
    saas_db.add_all([
        SecurityEvent(kind="upper_dom", severity="low", detail={
            "email": "user@ПРИМЕР.РФ", "control": "user@пример.рф",
            "other": "other@ПРИМЕР.РФ", "neighbour": "user@дпример.рф"}),
        SeenSignal(kind="email", value="user@ПРИМЕР.РФ", subject_kind="visitor", subject_id="v_up"),
        SeenSignal(kind="email", value="USER@пример.рф", subject_kind="visitor", subject_id="v_mixed"),
        SeenSignal(kind="email", value="other@ПРИМЕР.РФ", subject_kind="visitor", subject_id="v_other"),
    ])
    saas_db.commit()
    _delete(saas_db, u)

    ev = saas_db.query(SecurityEvent).filter_by(kind="upper_dom").one()
    assert ev.detail == {"email": anon, "control": anon,
                         "other": "other@ПРИМЕР.РФ", "neighbour": "user@дпример.рф"}
    assert [s.value for s in saas_db.query(SeenSignal).filter(SeenSignal.kind == "email").all()] == \
        ["other@ПРИМЕР.РФ"]


def test_delete_seen_signal_uppercase_gmail_and_other_user_untouched(core, saas_db):
    from saas.models.security import SeenSignal

    u = make_user(saas_db, "josé@gmail.com")
    saas_db.add_all([
        SeenSignal(kind="email", value="J.OSÉ@GMAIL.COM", subject_kind="visitor", subject_id="v1"),
        SeenSignal(kind="email", value="AJOSÉ@gmail.com", subject_kind="visitor", subject_id="v2"),
        SeenSignal(kind="email", value="otro@example.com", subject_kind="visitor", subject_id="v3"),
    ])
    saas_db.commit()
    _delete(saas_db, u)
    assert sorted(s.value for s in saas_db.query(SeenSignal).filter(SeenSignal.kind == "email").all()) == \
        ["AJOSÉ@gmail.com", "otro@example.com"]


# ---- #253 RFC-special / emoji / NFD / punycode spellings in free text ------------------------------

def test_delete_scrub_rfc_special_and_emoji_locals(core, saas_db):
    from saas.models.billing import PendingClaim
    from saas.models.security import SecurityEvent

    addrs = ["o'brien@example.com", "alice!b@example.com", "alice/b@example.com", "😀@example.com"]
    anons = {}
    for i, addr in enumerate(addrs):
        u = make_user(saas_db, addr)
        anon = f"deleted-{u.id}@deleted.invalid"
        anons[anon] = addr
        saas_db.add_all([
            SecurityEvent(kind=f"special_{i}", severity="low",
                          detail={"email": addr, "note": f"x {addr} y and ({addr})"}),
            PendingClaim(provider="bmc", external_id=f"pay:special_{i}", email=addr, event_type="one_off",
                         status="pending", payload={"note": f"paid by {addr}", "email": addr}),
        ])
        saas_db.commit()
        _delete(saas_db, u)
        ev = saas_db.query(SecurityEvent).filter_by(kind=f"special_{i}").one()
        assert ev.detail == {"email": anon, "note": f"x {anon} y and ({anon})"}, addr
        claim = saas_db.query(PendingClaim).filter_by(external_id=f"pay:special_{i}").one()
        assert claim.email == anon and claim.payload == {"note": f"paid by {anon}", "email": anon}, addr


def test_delete_scrub_rfc_special_other_user_neighbour_untouched(core, saas_db):
    from saas.models.security import SecurityEvent

    u = make_user(saas_db, "b@example.com")
    anon = f"deleted-{u.id}@deleted.invalid"
    saas_db.add(SecurityEvent(kind="special_neighbour", severity="low",
                              detail={"note": "alice!b@example.com wrote", "email": "o'brien@example.com"}))
    saas_db.commit()
    _delete(saas_db, u)
    ev = saas_db.query(SecurityEvent).filter_by(kind="special_neighbour").one()
    assert ev.detail == {"note": "alice!b@example.com wrote", "email": "o'brien@example.com"}


def test_delete_scrub_nfd_and_punycode_spellings(core, saas_db):
    from saas.models.billing import PendingClaim
    from saas.models.security import SecurityEvent

    u = make_user(saas_db, "josé@gmail.com")
    anon = f"deleted-{u.id}@deleted.invalid"
    saas_db.add_all([
        SecurityEvent(kind="nfd", severity="low", detail={
            "note": "wrote jose\u0301@gmail.com", "key": {"jose\u0301@gmail.com": "seen"}}),
        PendingClaim(provider="bmc", external_id="pay:nfd", email="jose\u0301@gmail.com", event_type="one_off",
                     status="pending", payload={"note": "paid by jose\u0301@gmail.com"}),
    ])
    saas_db.commit()
    _delete(saas_db, u)
    ev = saas_db.query(SecurityEvent).filter_by(kind="nfd").one()
    assert ev.detail == {"note": f"wrote {anon}", "key": {anon: "seen"}}
    claim = saas_db.query(PendingClaim).filter_by(external_id="pay:nfd").one()
    assert claim.email == anon and claim.payload == {"note": f"paid by {anon}"}

    v = make_user(saas_db, "a@bücher.example")
    vanon = f"deleted-{v.id}@deleted.invalid"
    saas_db.add_all([
        SecurityEvent(kind="puny", severity="low", detail={
            "note": "wrote a@xn--bcher-kva.example", "nfd": "wrote a@bu\u0308cher.example"}),
        PendingClaim(provider="bmc", external_id="pay:puny", email="a@xn--bcher-kva.example", event_type="one_off",
                     status="pending", payload={"note": "paid by a@xn--bcher-kva.example"}),
    ])
    saas_db.commit()
    _delete(saas_db, v)
    ev = saas_db.query(SecurityEvent).filter_by(kind="puny").one()
    assert ev.detail == {"note": f"wrote {vanon}", "nfd": f"wrote {vanon}"}
    claim = saas_db.query(PendingClaim).filter_by(external_id="pay:puny").one()
    assert claim.email == vanon and claim.payload == {"note": f"paid by {vanon}"}


# ---- parity / boundaries / long-input guard ---------------------------------------------------------

def test_ascii_parity_sweep_tokenises_old_spans(core):
    from saas.auth import service

    cases = [
        ("alice@example.com", "mail alice@example.com here", "mail {a} here"),
        ("alice@example.com", "mail alice@example.com.", "mail {a}."),
        ("alice+news@example.com", "ref Alice+Other@Example.com", "ref {a}"),
        ("jdoe@gmail.com", "wrote j.doe@gmail.com and J.Doe+clips@Gmail.com",
         "wrote {a} and {a}"),
        ("ann@example.com", "text key ann@example.com", "text key {a}"),
        ("user@пример.рф", "wrote user+alt@пример.рф and USER@пример.рф", "wrote {a} and {a}"),
    ]
    for addr, text, expected in cases:
        canon = service.canonical_email(addr)
        assert service._mentions_email({"note": text}, canon), (addr, text)
        assert service._scrub_email_text(text, canon, "ANON") == expected.format(a="ANON"), (addr, text)

    # #239 boundaries: longer / different addresses are never trimmed to the target.
    canon = service.canonical_email("an@gmail.com")
    for text in ("xan@gmail.com", "johan@gmail.com", "an@gmail.com.au", "an@gmail.com.evil",
                 "invite to johan@gmail.com"):
        assert not service._mentions_email({"note": text}, canon), text
        assert service._scrub_email_text(text, canon, "ANON") == text
    assert service._scrub_email_text("mail an@gmail.com.", canon, "ANON") == "mail ANON."


def test_scrub_long_adversarial_token_is_prompt(core):
    from saas.auth import service

    canon = service.canonical_email("alice@example.com")
    for text in ("x@" + "a" * 100_000, "x@" + "é" * 50_000, "é" * 50_000 + "@example.com"):
        t0 = time.perf_counter()
        out = service._scrub_email_text(text, canon, "ANON")
        elapsed = time.perf_counter() - t0
        assert elapsed < 2.0, (len(text), elapsed)
        assert out == text
        assert not service._mentions_email({"note": text}, canon)
    # A long unbroken CJK prefix still yields the ASCII address in the last legal local-part window.
    glued = "联系" * 20_000 + "alice@example.com"
    t0 = time.perf_counter()
    assert service._scrub_email_text(glued, canon, "ANON") == "联系" * 20_000 + "ANON"
    assert time.perf_counter() - t0 < 2.0
