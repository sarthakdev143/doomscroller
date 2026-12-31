"""Cycle-14 auth fix #298: only an all-script-prose extension run may open the
letter-fragment bypass (seen_prose); emoji/punctuation runs must not, however
their own digit/single-letter fragment eligibility still reaches true targets."""
from __future__ import annotations

from core_fixtures import core, make_user  # noqa: F401


def _delete(saas_db, user):
    from saas.auth import service

    service.delete_account(saas_db, user)
    saas_db.commit()
    saas_db.expire_all()


def test_c14_emoji_or_punct_opener_never_opens_letter_fragment_bypass(core, saas_db):
    from saas.models.security import SecurityEvent

    from saas.auth import service

    alice = service.canonical_email("alice@example.com")
    # Reviewer shapes (#298) + mirrors: an emoji/ideographic-punct first run must
    # not licence a following multi-letter fragment before a script-prose run,
    # exactly as the emoji-final mirrors (pinned since cycle 13) already keep.
    for text in (
            "a@b.com123💩jos给alice@example.com",        # emoji-first (mirror 给jos💩 keeps)
            "a@b.com123给jos💩alice@example.com",        # pinned mirror
            "a@b.com123💩456jos给alice@example.com",     # emoji-first, digit+letter frag
            "a@b.com123给456jos💩alice@example.com",     # mirror
            "a@b.com。x123给alice@example.com",          # ideographic dot opener
            "a@b.com.x123给alice@example.com",           # ASCII-dot twin
            "a@b.com．x123给alice@example.com",          # fullwidth dot opener
            "a@b.com｡x123给alice@example.com",          # halfwidth ideographic dot opener
            # Pinned round-4 protections (cycle 13), unchanged:
            "a@b.com给jos💩alice@example.com",
            "a@b.com123给jos💩alice@example.com",
            "a@b.com123jos\U0001f600alice@example.com"):
        assert not service._mentions_email({"note": text}, alice), text
        assert service._scrub_email_text(text, alice, "ANON") == text, text
    # Mixed emoji+script runs: a run opens prose only when EVERY char is
    # script-prose (same predicate as the bypass clause itself), in either order.
    for text in ("a@b.com123💩给jos给alice@example.com",
                 "a@b.com123给💩jos给alice@example.com"):
        assert not service._mentions_email({"note": text}, alice), text
        assert service._scrub_email_text(text, alice, "ANON") == text, text
    # Documented judgement (#287) preserved: all-script openers still scrub.
    for text, expected in [
            ("a@b.com123给jos给alice@example.com", "a@b.com123给jos给ANON"),
            ("a@b.x.com123给jos给alice@example.com", "a@b.x.com123给jos给ANON")]:
        assert service._mentions_email({"note": text}, alice), text
        assert service._scrub_email_text(text, alice, "ANON") == expected, text

    # DB level: protected mailbox survives byte-for-byte beside a true target.
    u = make_user(saas_db, "alice@example.com")
    anon = f"deleted-{u.id}@deleted.invalid"
    saas_db.add_all([SecurityEvent(kind="c14_298", severity="low", detail={
        "protected": "a@b.com123💩jos给alice@example.com",
        "protected2": "a@b.com。x123给alice@example.com",
        "target": "a@b.com123💩456给alice@example.com"})])
    saas_db.commit()
    _delete(saas_db, u)
    ev = saas_db.query(SecurityEvent).filter_by(kind="c14_298").one()
    assert ev.detail == {
        "protected": "a@b.com123💩jos给alice@example.com",
        "protected2": "a@b.com。x123给alice@example.com",
        "target": f"a@b.com123💩456给{anon}"}


def test_c14_emoji_punct_openers_still_reach_true_targets(core):
    from saas.auth import service

    alice = service.canonical_email("alice@example.com")
    # The opener run's own eligibility (no-letter / single-letter fragment) is
    # untouched: a true target right behind emoji/punct/mixed glue still scrubs.
    for text, expected in [
            ("a@b.com123💩alice@example.com", "a@b.com123💩ANON"),
            ("a@b.com123💩456给alice@example.com", "a@b.com123💩456给ANON"),
            ("a@b.com123💩给alice@example.com", "a@b.com123💩给ANON"),
            ("a@b.com123给💩alice@example.com", "a@b.com123给💩ANON"),
            ("a@b.com。123给alice@example.com", "a@b.com。123给ANON"),
            ("a@b.com。x给alice@example.com", "a@b.com。x给ANON")]:
        assert service._mentions_email({"note": text}, alice), text
        assert service._scrub_email_text(text, alice, "ANON") == expected, text
