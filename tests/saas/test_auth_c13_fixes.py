"""Cycle-13 auth fixes #287/#288/#289: extension eligibility vs domain-internal runs,
frag0 lookback across a label dot, and the bare U+0345 canonical form."""
from __future__ import annotations

import pytest

from core_fixtures import core, make_user  # noqa: F401


def _delete(saas_db, user):
    from saas.auth import service

    service.delete_account(saas_db, user)
    saas_db.commit()
    saas_db.expire_all()


# ---- #287: a domain-internal run never opens prose for extension eligibility ------------------------

def test_c13_domain_internal_run_never_opens_prose(core, saas_db):
    from saas.models.security import SecurityEvent

    from saas.auth import service

    alice = service.canonical_email("alice@example.com")
    # Protected other mailbox 123ab给alice@... : the CJK label 给 inside the first domain
    # must not let the extension clause treat the letter fragment 123ab as prose glue.
    for text in ("a@b.给x.com123ab给alice@example.com",   # CJK domain label
                 "a@b.x.com123ab给alice@example.com",    # ASCII twin
                 "a@b.💩x.com123ab给alice@example.com",   # emoji label mirror
                 "a@b.💩x.com123ab💩alice@example.com",   # emoji label + emoji glue
                 "a@b.x.com123ab💩alice@example.com"):   # ASCII twin, emoji glue
        assert not service._mentions_email({"note": text}, alice), text
        assert service._scrub_email_text(text, alice, "ANON") == text, text
    # Documented judgement (#287): a@b.com123给jos给alice@ reads as prose
    # ("give jos give alice@") once an eligible extension run has opened the glue, so the
    # target scrubs — identically for ASCII and CJK-label first domains.
    for text, expected in [
            ("a@b.com123给jos给alice@example.com", "a@b.com123给jos给ANON"),
            ("a@b.x.com123给jos给alice@example.com", "a@b.x.com123给jos给ANON"),
            ("a@b.给x.com123给jos给alice@example.com", "a@b.给x.com123给jos给ANON")]:
        assert service._mentions_email({"note": text}, alice), text
        assert service._scrub_email_text(text, alice, "ANON") == expected, text
    # Round-4 protections preserved: emoji after a letter fragment stays protected.
    for text in ("a@b.com给jos💩alice@example.com", "a@b.com123给jos💩alice@example.com",
                 "a@b.com123jos\U0001f600alice@example.com"):
        assert service._scrub_email_text(text, alice, "ANON") == text, text

    # DB level: the protected mailbox survives delete_account byte-for-byte.
    u = make_user(saas_db, "alice@example.com")
    anon = f"deleted-{u.id}@deleted.invalid"
    saas_db.add_all([SecurityEvent(kind="c13_287", severity="low", detail={
        "protected": "a@b.给x.com123ab给alice@example.com",
        "twin": "a@b.x.com123ab给alice@example.com",
        "target": "a@b.com123给alice@example.com"})])
    saas_db.commit()
    _delete(saas_db, u)
    ev = saas_db.query(SecurityEvent).filter_by(kind="c13_287").one()
    assert ev.detail == {
        "protected": "a@b.给x.com123ab给alice@example.com",
        "twin": "a@b.x.com123ab给alice@example.com",
        "target": f"a@b.com123给{anon}"}


# ---- #288: frag0 must not be measured from inside an earlier domain label --------------------------

def test_c13_frag0_never_looks_back_across_a_label_dot(core, saas_db):
    from saas.models.security import SecurityEvent

    from saas.auth import service

    alice = service.canonical_email("alice@example.com")
    # Digit-only fragment after a non-ASCII first label is eligible exactly as the ASCII twin.
    for text, expected in [
            ("a@中文.com123给alice@example.com", "a@中文.com123给ANON"),
            ("a@привет.com123给alice@example.com", "a@привет.com123给ANON"),  # Cyrillic label
            ("a@中文.com123💩alice@example.com", "a@中文.com123💩ANON"),       # emoji glue
            ("a@中文。com123给alice@example.com", "a@中文。com123给ANON"),     # ideographic dot
            ("a@中文.com1给alice@example.com", "a@中文.com1给ANON"),
            ("a@中文.com123给456给alice@example.com", "a@中文.com123给456给ANON"),
            ("a@b。com给alice@example.com", "a@b。com给ANON"),                  # ideographic internal glue
            ("a@b.com123给alice@example.com", "a@b.com123给ANON")]:           # ASCII twin
        assert service._mentions_email({"note": text}, alice), text
        assert service._scrub_email_text(text, alice, "ANON") == expected, text
    # Digit+letter fragments stay protected, identically for both label kinds.
    for text in ("a@中文.com123a给alice@example.com", "a@b.com123a给alice@example.com",
                 "a@中文.com123ab给alice@example.com", "a@b.com123ab给alice@example.com",
                 "a@b。com123ab给alice@example.com"):
        assert service._scrub_email_text(text, alice, "ANON") == text, text

    u = make_user(saas_db, "alice@example.com")
    anon = f"deleted-{u.id}@deleted.invalid"
    saas_db.add_all([SecurityEvent(kind="c13_288", severity="low", detail={
        "missed": "a@中文.com123给alice@example.com",
        "neighbour": "bob@中文.com123给alice@example.com"})])
    saas_db.commit()
    _delete(saas_db, u)
    ev = saas_db.query(SecurityEvent).filter_by(kind="c13_288").one()
    assert ev.detail == {"missed": f"a@中文.com123给{anon}",
                         "neighbour": f"bob@中文.com123给{anon}"}


# ---- #289: bare U+0345 folds to ι, A-labels of it stay rejected -------------------------------------

def test_c13_bare_ypogegrammeni_folds_to_iota(core):
    from saas.auth import service

    # Infix/trailing/digit/double positions: canon domain == normalise_email's stored domain.
    for dom in ("a\u0345b.de", "ab\u0345.de", "a\u0345.de", "1\u0345.de",
                "a\u0345\u0345b.de", "ι\u0345.de"):
        stored = service.normalise_email("u@" + dom)
        assert service._canon_domain(dom) == stored.partition("@")[2], dom
        canon = service._canonical_token(stored)
        assert service._scrub_email_text(f"wrote u@{dom} here", canon, "ANON") == "wrote ANON here", dom
        assert service._mentions_email({"note": f"wrote u@{dom} here"}, canon), dom
    # Leading: signup rejects the 0345 spelling but stores ιb when written directly;
    # the fold maps the (unstorable) leading spelling onto it, like leading VS strips.
    with pytest.raises(service.ApiError):
        service.normalise_email("u@\u0345b.de")
    assert service._canon_domain("\u0345b.de") == "ιb.de"
    canon = service._canonical_token("u@ιb.de")
    assert service._scrub_email_text("wrote u@\u0345b.de here", canon, "ANON") == "wrote ANON here"
    # Neighbour untouched.
    assert service._scrub_email_text("wrote other@a\u0345b.de here", canon, "ANON") == \
        "wrote other@a\u0345b.de here"
    # A-label gate: canonical aιb A-label decodes; the aͅb A-label is a third form signup
    # rejects, so it stays as written and never matches the ι stored form.
    assert service._canon_domain("xn--ab-09b.de") == "aιb.de"
    assert service.normalise_email("u@xn--ab-09b.de") == "u@aιb.de"
    kept = "xn--ab-2zb.de"
    assert service._canon_domain(kept) == kept
    with pytest.raises(service.ApiError):
        service.normalise_email("u@" + kept)
    assert service._canonical_token("u@" + kept) != service._canonical_token("u@aιb.de")
    assert service._scrub_email_text("wrote u@xn--ab-2zb.de here",
                                     service._canonical_token("u@aιb.de"), "ANON") == \
        "wrote u@xn--ab-2zb.de here"
    # Reviewer follow-up: a combining mark after bare U+0345 attaches to the ι it becomes
    # (signup's mapping order), not to the preceding base — canon must equal normalise's
    # stored form and must not collide with the áιc/äιc neighbours.
    for dom, neighbour in (("a\u0345\u0301c.de", "u@áιc.de"), ("a\u0345\u0308c.de", "u@äιc.de")):
        stored = service.normalise_email("u@" + dom)
        assert service._canon_domain(dom) == stored.partition("@")[2], dom
        assert service._scrub_email_text(f"wrote u@{dom} here",
                                         service._canonical_token(stored), "ANON") == "wrote ANON here", dom
        assert service._scrub_email_text(f"wrote u@{dom} here",
                                         service._canonical_token(neighbour), "ANON") == \
            f"wrote u@{dom} here", dom
    # No over-fold of the precomposed letters (already covered by #270 matrix, pinned here).
    assert service._canon_domain("\u1fb3.de") == "αι.de"
    assert service._canon_domain("a\u1fb3.de") == "aαι.de"
