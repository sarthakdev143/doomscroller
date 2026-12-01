"""Upload names keep every script intact (2026-11-30: "वीडियो.mp4" became "व_ड_य_.mp4", and that was the job's title)."""
from saas.jobs.uploads import clean_name


def test_devanagari_names_keep_their_vowel_signs():
    assert clean_name("वीडियो.mp4") == "वीडियो.mp4"
    assert clean_name("मेरा पहला वीडियो (भाग 2).mp4") == "मेरा पहला वीडियो (भाग 2).mp4"


def test_other_scripts_and_plain_names_survive():
    assert clean_name("Podcast ep 12 - final.mp4") == "Podcast ep 12 - final.mp4"
    assert clean_name("café_ünïcode.mov") == "café_ünïcode.mov"
    assert clean_name("தமிழ் வீடியோ.mp4") == "தமிழ் வீடியோ.mp4"


def test_paths_and_separators_never_survive():
    assert clean_name(r"C:\Users\x\..\secret.mp4") == "secret.mp4"
    assert clean_name("../../etc/passwd") == "passwd"
    assert "/" not in clean_name("a/b") and "\\" not in clean_name(r"a\b")
    assert clean_name("bad\x00name\n.mp4") == "bad_name_.mp4"
    assert clean_name("...") == "video" and clean_name("") == "video"
