"""Reading a source's licence, whatever words the source used for it."""
import pytest

from app.licenses import parse_license
from app.metadata import compose, credit_block


@pytest.mark.parametrize("raw,name,url,kind", [
    # yt-dlp's labels, as its extractors set them.
    ("Creative Commons Attribution license (reuse allowed)", "CC BY", "https://creativecommons.org/licenses/by/", "attribution"),
    ("Creative Commons Attribution 4.0", "CC BY 4.0", "https://creativecommons.org/licenses/by/4.0/", "attribution"),
    ("by", "CC BY", "https://creativecommons.org/licenses/by/", "attribution"),
    ("by-sa", "CC BY-SA", "https://creativecommons.org/licenses/by-sa/", "share_alike"),
    ("by-nc", "CC BY-NC", "https://creativecommons.org/licenses/by-nc/", "restricted"),
    ("by-nc-nd", "CC BY-NC-ND", "https://creativecommons.org/licenses/by-nc-nd/", "restricted"),
    ("cc-by-nc-sa", "CC BY-NC-SA", "https://creativecommons.org/licenses/by-nc-sa/", "restricted"),
    ("attribution-cc", "CC BY", "https://creativecommons.org/licenses/by/", "attribution"),
    ("Attribution-ShareAlike", "CC BY-SA", "https://creativecommons.org/licenses/by-sa/", "share_alike"),
    ("Attribution-NoDerivs", "CC BY-ND", "https://creativecommons.org/licenses/by-nd/", "restricted"),
    ("https://creativecommons.org/licenses/by-nc-nd/3.0/", "CC BY-NC-ND 3.0", "https://creativecommons.org/licenses/by-nc-nd/3.0/", "restricted"),
    ("http://creativecommons.org/licenses/publicdomain/", "Public domain", "http://creativecommons.org/licenses/publicdomain/", "public_domain"),
    ("United States government work", "U.S. government work", "", "us_government"),
    ("Public Domain Dedication (CC0)", "CC0 1.0", "https://creativecommons.org/publicdomain/zero/1.0/", "public_domain"),
    ("Creative Commons Zero, Public Domain Dedication", "CC0 1.0", "https://creativecommons.org/publicdomain/zero/1.0/", "public_domain"),
    ("Public Domain Work", "Public domain", "", "public_domain"),
    # How Wikimedia Commons and NASA word theirs.
    ("CC BY-SA 4.0", "CC BY-SA 4.0", "https://creativecommons.org/licenses/by-sa/4.0/", "share_alike"),
    ("CC-BY-3.0", "CC BY 3.0", "https://creativecommons.org/licenses/by/3.0/", "attribution"),
    ("Creative Commons Attribution-Share Alike 3.0", "CC BY-SA 3.0", "https://creativecommons.org/licenses/by-sa/3.0/", "share_alike"),
    ("Attribution-NonCommercial 2.0 Generic", "CC BY-NC 2.0", "https://creativecommons.org/licenses/by-nc/2.0/", "restricted"),
    ("Public domain", "Public domain", "", "public_domain"),
    ("Public Domain Mark 1.0", "Public Domain Mark 1.0", "https://creativecommons.org/publicdomain/mark/1.0/", "public_domain"),
    ("PD-USGov-NASA", "U.S. government work", "", "us_government"),
    ("Work of the U.S. Government", "U.S. government work", "", "us_government"),
    ("PD-USGov", "U.S. government work", "", "us_government"),
    ("CC0 1.0 Universal (CC0 1.0) Public Domain Dedication", "CC0 1.0", "https://creativecommons.org/publicdomain/zero/1.0/", "public_domain"),
    ("cc zero", "CC0 1.0", "https://creativecommons.org/publicdomain/zero/1.0/", "public_domain"),
    ("Public Domain Dedication", "Public domain", "", "public_domain"),
    ("pd", "Public domain", "", "public_domain"),
])
def test_licenses_are_recognised(raw, name, url, kind):
    license_ = parse_license(raw)
    assert (license_.name, license_.url, license_.kind) == (name, url, kind)


# Real values from yt-dlp's extractors, among others.
@pytest.mark.parametrize("raw", [
    "", None, "   ", "Standard YouTube License", "Standard License", "None", "none", "Unknown", "N/A", "-", "Not specified",
])
def test_no_open_license_means_none(raw):
    assert parse_license(raw) is None


def test_a_placeholder_label_does_not_hide_what_the_link_says():
    assert parse_license("Unknown", "https://creativecommons.org/licenses/by/4.0/").name == "CC BY 4.0"
    assert parse_license("Standard YouTube License", "https://creativecommons.org/licenses/by/4.0/") is None


@pytest.mark.parametrize("raw,link", [
    ("All rights reserved", ""), ("all-rights-reserved", ""), ("All Rights Reserved.", ""),
    ("Copyrighted (contact publisher)", ""), ("PRIVATE", ""), ("Attribution required, all rights reserved", ""),
    ("All rights reserved", "https://creativecommons.org/licenses/by/4.0/"),
    ("Attribution required, all rights reserved", "https://creativecommons.org/licenses/by/4.0/"),
])
def test_reserved_rights_wait_for_review_and_are_not_quoted_as_a_license(raw, link):
    license_ = parse_license(raw, link)
    assert license_.kind == "reserved" and license_.needs_review and license_.name == raw
    assert license_.notice == f"source license: {raw} offers no reuse without permission, so clips wait for review"
    credit = credit_block(license=raw, license_url=link, author="jane", author_name="Jane",
                          source_url="https://x/1", platform="soundcloud", original_title="T", changes="cut")
    assert credit == "Credit: Jane (@jane) on Soundcloud\nhttps://x/1"


@pytest.mark.parametrize("raw", ["None", "Unknown", "-"])
def test_a_placeholder_label_gets_an_ordinary_credit(raw):
    credit = credit_block(license=raw, author="jane", author_name="Jane", source_url="https://x/1", platform="soundcloud")
    assert credit == "Credit: Jane (@jane) on Soundcloud\nhttps://x/1"


def test_a_reserved_sources_own_credit_text_is_still_carried():
    assert credit_block(license="All rights reserved", author="bob", source_credit="Used with permission.") == (
        "Credit: bob (@bob)\n\nUsed with permission.")


@pytest.mark.parametrize("raw", [
    "Some rights reserved", "Open Government Licence v3.0",
    "Licensed by Getty", "Creative Commons", "No known copyright restrictions",
    # Ported licences have their own legal text, so the usual link would be wrong.
    "CC BY-SA 3.0 de", "CC BY 3.0 IGO",
    # Negated or qualified wording is a claim only a person can check.
    "Not public domain", "Not a U.S. government work", "Not CC0", "No Public Domain Mark",
    "PD-US", "PD-US-expired", "PD-old", "Public domain in the United States",
])
def test_anything_unclear_is_not_guessed_at(raw):
    license_ = parse_license(raw)
    assert license_.kind == "other" and license_.name == raw and license_.needs_review


_CC_BY_4 = "https://creativecommons.org/licenses/by/4.0/"


@pytest.mark.parametrize("raw,link", [
    # Ported and IGO licences have their own legal text, whichever way they are given.
    ("CC BY 3.0 de", "https://creativecommons.org/licenses/by/3.0/de/"),
    ("CC BY 3.0 IGO", "https://creativecommons.org/licenses/by/3.0/igo/"),
    ("CC BY 2.5 au", "https://creativecommons.org/licenses/by/2.5/au/"),
    ("CC BY-NC-SA 3.0 IGO", "https://creativecommons.org/licenses/by-nc-sa/3.0/igo/"),
    ("CC BY 3.0", "https://creativecommons.org/licenses/by/3.0/de/"),
    ("", "https://creativecommons.org/licenses/by/3.0/igo/"),
    ("", "https://creativecommons.org/licenses/by-sa/3.0/de/deed.en"),
    # A label and a link that disagree.
    ("Personal use only, no commercial use", _CC_BY_4),
    ("Some rights reserved", _CC_BY_4),
    ("Public domain", _CC_BY_4),
    ("CC0", _CC_BY_4),
    ("PD-USGov", _CC_BY_4),
    ("CC BY 4.0", "https://creativecommons.org/publicdomain/zero/1.0/"),
    ("CC BY 4.0", "https://creativecommons.org/licenses/by/3.0/"),
    ("CC0", "https://creativecommons.org/publicdomain/mark/1.0/"),
    ("", "https://creativecommons.org/about/cclicenses/"),
])
def test_a_link_cannot_clear_what_the_label_or_the_address_leaves_in_doubt(raw, link):
    license_ = parse_license(raw, link)
    assert license_.kind == "other" and license_.needs_review
    assert license_.name == (raw or link) and license_.url == link


@pytest.mark.parametrize("raw,link,name", [
    ("CC BY 4.0", "https://creativecommons.org/licenses/by/4.0/deed.fr", "CC BY 4.0"),
    ("", "https://creativecommons.org/licenses/by/4.0/legalcode.en", "CC BY 4.0"),
    ("", "https://creativecommons.org/licenses/by-sa/3.0/deed", "CC BY-SA 3.0"),
    ("", "https://creativecommons.org/licenses/by/4.0/?ref=chooser-v1", "CC BY 4.0"),
    ("Creative Commons", _CC_BY_4, "CC BY 4.0"),
    ("Attribution", "https://creativecommons.org/licenses/by-nc/2.0/", "CC BY-NC 2.0"),
    ("Public domain", "https://creativecommons.org/publicdomain/zero/1.0/", "CC0 1.0"),
    ("CC0", "https://creativecommons.org/publicdomain/zero/1.0/", "CC0 1.0"),
])
def test_a_deed_or_legal_code_in_any_language_is_the_same_license(raw, link, name):
    license_ = parse_license(raw, link)
    assert license_.name == name and license_.url == link


def test_a_given_link_wins_over_the_usual_one():
    license_ = parse_license("CC BY 4.0", "https://creativecommons.org/licenses/by/4.0/deed.fr")
    assert license_.url == "https://creativecommons.org/licenses/by/4.0/deed.fr"
    assert parse_license("", "https://creativecommons.org/licenses/by-sa/3.0/").name == "CC BY-SA 3.0"


def test_only_licenses_that_allow_a_monetised_edit_skip_review():
    for raw in ("CC BY 4.0", "Public domain", "CC0", "U.S. government work"):
        assert not parse_license(raw).needs_review, raw
    assert "same license" in parse_license("CC BY-SA 4.0").note
    assert "commercial" in parse_license("CC BY-NC 4.0").note
    assert "edits" in parse_license("CC BY-ND 4.0").note


def test_a_domain_or_word_is_not_read_as_a_license_element():
    # A foreign link is only a link: ".sa" is not share-alike.
    assert parse_license("CC BY 4.0", "https://example.sa/nc/terms").kind == "attribution"


# ------------------------------------------------------------------- credit
_JANE = dict(
    author="@janedoe", author_name="Jane Doe", source_url="https://www.youtube.com/watch?v=abc",
    platform="youtube", original_title="The Heat Problem",
    changes="cut down and reframed to vertical, with captions and graphics added",
)


def test_cc_by_credit_has_title_author_link_license_and_edit_note():
    assert credit_block(license="Creative Commons Attribution license (reuse allowed)", **_JANE) == (
        'Source: "The Heat Problem" by Jane Doe (@janedoe) on YouTube\n'
        "https://www.youtube.com/watch?v=abc\n"
        "Licensed under CC BY: https://creativecommons.org/licenses/by/\n"
        "Edited from the original: cut down and reframed to vertical, with captions and graphics added. "
        "This does not imply endorsement by Jane Doe."
    )


def test_share_alike_credit_says_the_edit_is_shared_the_same_way():
    credit = credit_block(license="CC BY-SA 4.0", **_JANE)
    assert "Licensed under CC BY-SA 4.0: https://creativecommons.org/licenses/by-sa/4.0/" in credit
    assert "This edited version is shared under the same license." in credit


def test_us_government_work_is_not_called_licensed_and_implies_no_endorsement():
    credit = credit_block(
        license="PD-USGov-NASA", author="NASA", author_name="NASA", platform="nasa",
        source_url="https://images.nasa.gov/details/apollo11", original_title="Apollo 11 Launch",
        source_credit="Credit: NASA/JSC", changes="cut down and reframed to vertical, with graphics added",
    )
    assert credit == (
        'Source: "Apollo 11 Launch" by NASA\n'
        "https://images.nasa.gov/details/apollo11\n"
        "Credit: NASA/JSC\n"
        "U.S. government work, not subject to copyright in the United States.\n"
        "Edited from the original: cut down and reframed to vertical, with graphics added. "
        "This does not imply endorsement by NASA."
    )
    assert "Licensed under" not in credit


def test_public_domain_lines_are_worded_for_what_they_are():
    assert "Dedicated to the public domain under CC0 1.0: https://creativecommons.org/publicdomain/zero/1.0/" in (
        credit_block(license="CC0", **_JANE))
    assert "Marked as public domain (Public Domain Mark 1.0): https://creativecommons.org/publicdomain/mark/1.0/" in (
        credit_block(license="Public Domain Mark 1.0", **_JANE))
    assert "\nPublic domain.\n" in credit_block(license="Public domain", **_JANE)


def test_an_unknown_license_is_quoted_rather_than_interpreted():
    credit = credit_block(license="Some Museum Open Access", license_url="https://museum.example/terms", **_JANE)
    assert "License: Some Museum Open Access https://museum.example/terms" in credit


def test_a_licensed_source_with_little_known_still_gets_a_credit():
    credit = credit_block(license="CC BY 4.0")
    assert credit == (
        "Source footage\n"
        "Licensed under CC BY 4.0: https://creativecommons.org/licenses/by/4.0/\n"
        "Edited from the original. This does not imply endorsement by the creator."
    )


def test_a_sources_own_credit_text_is_carried_without_a_license():
    credit = credit_block(author="bob", platform="vimeo", source_credit="Used with permission of Bob Ltd.")
    assert credit == "Credit: bob (@bob) on Vimeo\n\nUsed with permission of Bob Ltd."


def test_runaway_source_text_cannot_crowd_out_the_description():
    md = compose(title="T", description="Body text", keywords=[], license="CC BY 4.0",
                 original_title="y " * 500, source_credit="z " * 3000, author="bob")
    assert len(md.description.encode("utf-8")) <= 5000
    assert md.description.startswith("Body text") and "Licensed under CC BY 4.0" in md.description


def test_runaway_stock_credit_cannot_crowd_out_the_description():
    stock = "Stock video from Pexels: " + ", ".join(f"Author {i}" for i in range(400)) + "."
    assert len(stock.encode("utf-8")) > 1000
    credit = credit_block(author="bob", stock_credit=stock)
    assert len(credit.split("\n\n")[-1].encode("utf-8")) <= 1000
    assert credit.split("\n\n")[-1].startswith("Stock video from Pexels: Author 0")
    md = compose(title="T", description="w " * 3000, keywords=[], author="bob", stock_credit=stock)
    assert len(md.description.encode("utf-8")) <= 5000 and md.description.count("w ") > 1000


def test_compose_appends_the_licensed_credit_to_clip_copy():
    md = compose(title="Heat Is a Silent Killer", description="Why heat kills.", keywords=[], topic_tags=["extreme heat"],
                 license="CC BY 4.0", **_JANE)
    assert md.description.startswith("Why heat kills.\n\n#extremeheat #Shorts\n\nSource: \"The Heat Problem\"")
    assert "Credit:" not in md.description
