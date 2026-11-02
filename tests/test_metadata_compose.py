"""Tests for the metadata finishing pass and provider priority."""
import pytest

from app import metadata
from app.metadata import (
    _TAGS_MAX_COUNT,
    _TITLE_MAX,
    build_tags,
    compose,
    generate_metadata,
    youtube_description,
    youtube_tags,
    youtube_title,
)


# -------------------------------------------------------------------- title
def test_title_carries_no_shorts_hashtag():
    # Eligibility is not based on a hashtag, and one in a title is a link away from the video.
    assert compose(title="A clip", description="", keywords=[]).title == "A clip"
    assert compose(title="A clip #shorts", description="", keywords=[]).title == "A clip"
    assert compose(title="#Shorts A clip", description="", keywords=[]).title == "A clip"
    assert compose(title="#Shorts", description="", keywords=[]).title == "Watch this"


def test_title_can_use_all_of_youtubes_limit():
    title = "x" * _TITLE_MAX
    assert compose(title=title, description="", keywords=[]).title == title


def test_long_title_is_cut_at_a_separator():
    long_tail = "x" * 120
    md = compose(title=f"The Real Headline | {long_tail}", description="", keywords=[])
    assert md.title == "The Real Headline"


def test_very_long_title_is_cut_on_a_word_boundary():
    md = compose(title=" ".join(["word"] * 60), description="", keywords=[])
    assert len(md.title) <= _TITLE_MAX
    assert md.title.endswith("word")  # never cut mid-word


def test_empty_title_falls_back_to_description_then_placeholder():
    from_desc = compose(title="", description="A thing happened", keywords=[])
    assert from_desc.title.startswith("A thing happened")
    empty = compose(title="", description="", keywords=[])
    assert empty.title == "Watch this"


# --------------------------------------------------------------------- tags
def test_tags_are_normalised_and_deduped():
    tags = build_tags(["Keanu Reeves", "keanu reeves", "Stand-Up Comedy!", ""])
    assert "keanu reeves" in tags
    assert "standup comedy" in tags
    assert tags.count("keanu reeves") == 1


def test_single_character_tags_are_dropped():
    # A one-character YouTube tag matches nothing useful.
    assert build_tags(["a", "b", "dancing"]) == ["dancing", "shorts"]


def test_tags_drop_noise_words():
    assert "snapchat" not in build_tags(["snapchat", "dancing"])
    assert "dancing" in build_tags(["snapchat", "dancing"])


def test_tags_keep_the_vowel_signs_of_hindi_and_other_scripts():
    # A \w filter strips combining marks, which turns these words into different ones.
    assert build_tags(["गर्मी", "स्वास्थ्य सुझाव!", "भूमि"])[:3] == ["गर्मी", "स्वास्थ्य सुझाव", "भूमि"]
    md = compose(title="T", description="B", keywords=[], topic_tags=["स्वास्थ्य सुझाव"])
    assert "#स्वास्थ्यसुझाव #Shorts" in md.description


def test_reach_words_are_never_added_or_kept():
    # They say nothing about a clip, and #reels names another platform.
    assert build_tags([]) == ["shorts"]
    assert build_tags(["Viral", "trending", "reels", "fyp", "heat"]) == ["heat", "shorts"]


def test_a_clip_with_no_topics_is_only_hashtagged_shorts():
    md = compose(title="T", description="Body", keywords=[])
    assert md.description == "Body\n\n#Shorts"


def test_default_upload_tags_are_not_reach_words():
    from app.config import Settings
    assert Settings.model_fields["youtube_default_tags"].default == '["shorts"]'


def test_tags_respect_count_and_length_caps():
    tags = build_tags([f"keyword number {i}" for i in range(50)])
    assert len(tags) <= _TAGS_MAX_COUNT
    assert all(len(t) <= 30 for t in tags)
    # Well inside YouTube's 500-char total.
    assert sum(len(t) + 2 for t in tags) < 500


def test_author_becomes_a_tag():
    assert "creator1" in build_tags(["dance"], author="@creator1")


def test_author_is_a_hidden_tag_and_never_a_mangled_hashtag():
    # "ana.k_99" is not their handle once tidied, and would link to unrelated results.
    md = compose(title="T", description="B", keywords=["dancing"], author="ana.k_99")
    assert "anak_99" in md.tags
    assert md.description.startswith("B\n\n#dancing #Shorts\n\nCredit:")
    bare = compose(title="T", description="B", keywords=[], author="ana.k_99")
    assert bare.description.startswith("B\n\n#Shorts\n\nCredit:")


# -------------------------------------------------------------- description
def test_description_carries_credit_and_link():
    md = compose(
        title="T", description="Body text", keywords=["dance"],
        author="@bob", author_name="Bob Smith",
        source_url="https://snap/x", platform="snapchat",
    )
    assert "Body text" in md.description
    assert "Credit: Bob Smith (@bob)" in md.description
    assert "on Snapchat" in md.description
    assert "https://snap/x" in md.description
    # The handle is not double-prefixed.
    assert "@@" not in md.description


def test_a_creator_known_only_by_name_is_still_credited():
    credit = compose(title="T", description="B", keywords=[], author_name="Jane Doe",
                     source_url="https://vimeo.com/1", platform="vimeo", require_credit=True).description
    assert credit.endswith("Credit: Jane Doe on Vimeo\nhttps://vimeo.com/1")
    assert compose(title="T", description="B", keywords=[], author_name="Jane Doe").description.endswith("Credit: Jane Doe")


@pytest.mark.parametrize("platform,name", [
    ("youtube", "YouTube"), ("tiktok", "TikTok"), ("snapchat", "Snapchat"), ("vimeo", "Vimeo"), ("nasa", "NASA"),
])
def test_platform_names_are_spelled_properly(platform, name):
    credited = compose(title="T", description="B", keywords=[], author="bob", platform=platform)
    assert f"on {name}" in credited.description
    unnamed = compose(title="T", description="B", keywords=[], platform=platform, require_credit=True)
    assert f"Originally posted on {name}" in unnamed.description


def test_description_has_hashtags_and_shorts_tag():
    md = compose(title="T", description="Body", keywords=["dance", "pets"])
    assert "#Shorts" in md.description
    assert "#dance" in md.description


def test_description_omits_credit_without_an_author():
    md = compose(title="T", description="Body", keywords=[])
    assert "Credit:" not in md.description


def test_multiword_keywords_are_not_hashtagged():
    md = compose(title="T", description="B", keywords=["street interview"])
    assert "#street interview" not in md.description


def _hashtag_line(md):
    return next(line for line in md.description.split("\n\n") if "#Shorts" in line)


def test_topic_tags_with_spaces_become_joined_hashtags():
    md = compose(title="T", description="B", keywords=[],
                 topic_tags=["extreme heat", "climate change", "public health", "cities"])
    # YouTube shows up to three by the title, and hashtags cannot contain spaces.
    assert _hashtag_line(md) == "#extremeheat #climatechange #publichealth #Shorts"


def test_only_topic_tags_become_hashtags_when_they_are_given():
    md = compose(title="T", description="B", keywords=["the whole long video", "podcast"], topic_tags=["heat"])
    assert _hashtag_line(md) == "#heat #Shorts"
    assert "podcast" in md.tags  # still searchable, just not shown as a topic


def test_a_clip_without_topics_does_not_borrow_whole_video_tags():
    md = compose(title="T", description="B", keywords=["podcast", "interview"], topic_tags=[])
    assert _hashtag_line(md) == "#Shorts"


def test_other_videos_still_hashtag_their_keywords():
    md = compose(title="T", description="B", keywords=["dance", "street interview"])
    assert _hashtag_line(md) == "#dance #streetinterview #Shorts"


def test_a_long_phrase_is_a_tag_but_not_a_hashtag():
    md = compose(title="T", description="B", keywords=[],
                 topic_tags=["how to survive a very hot summer", "heat"])
    assert _hashtag_line(md) == "#heat #Shorts"


def test_a_cut_tag_ends_on_a_whole_word():
    assert build_tags(["public health emergencies across india"])[0] == "public health emergencies"
    assert build_tags(["x" * 40])[0] == "x" * 30


# ---------------------------------------------------------------- providers
def test_platform_copy_wins_without_calling_the_llm(monkeypatch):
    def fail(*_a, **_k):
        raise AssertionError("the LLM must not be called when platform copy exists")

    monkeypatch.setattr(metadata, "_call_llm", fail)
    md = generate_metadata(
        source_title="raw name",
        platform_title="Snapchat SEO Title",
        platform_description="Snapchat wrote this.",
        keywords=["dance"], author="bob", platform="snapchat", language="hi",
    )
    assert md.source == "platform"
    assert md.title.startswith("Snapchat SEO Title")
    assert md.detected_language == "hi"  # the source language is preserved


def test_falls_back_when_llm_returns_nothing(monkeypatch):
    monkeypatch.setattr(metadata, "_call_llm", lambda *_a, **_k: None)
    md = generate_metadata(source_title="Plain title", source_desc="Desc", author="bob")
    assert md.source == "fallback"
    assert "Plain title" in md.title


def test_uses_llm_output_when_available(monkeypatch):
    monkeypatch.setattr(
        metadata, "_call_llm",
        lambda *_a, **_k: '{"title":"LLM Title","description":"LLM desc","tags":["skateboarding","fails"]}',
    )
    monkeypatch.setattr(metadata.settings, "use_llm_metadata", True)
    md = generate_metadata(source_title="raw", source_desc="raw desc", author="bob")
    assert md.source == "llm"
    assert md.title.startswith("LLM Title")
    assert "skateboarding" in md.tags


def test_llm_json_is_extracted_from_chatty_output(monkeypatch):
    monkeypatch.setattr(
        metadata, "_call_llm",
        lambda *_a, **_k: 'Sure! Here you go:\n{"title":"T","description":"D","tags":[]}\nHope that helps',
    )
    monkeypatch.setattr(metadata.settings, "use_llm_metadata", True)
    assert generate_metadata(source_title="x").source == "llm"


@pytest.mark.parametrize("bad", ["", "not json", "{broken", None])
def test_extract_json_rejects_junk(bad):
    assert metadata._extract_json(bad or "") is None


def test_description_is_capped():
    md = compose(title="T", description="x" * 9000, keywords=[])
    assert len(md.description) <= 5000


# ------------------------------------------------------------ YouTube's rules
def _bytes(text):
    return len(text.encode("utf-8"))


def test_angle_brackets_are_stripped_everywhere():
    md = compose(
        title="I <3 heat -> cold", description="Love it <3 <b>bold</b>", keywords=["<tag>"],
        author="bob", author_name="<Bob>", source_url="https://example.com/<x>", platform="vimeo",
    )
    assert md.title == "I ♥ heat - cold"  # a stray 3 would change what it says
    assert "<" not in md.description and ">" not in md.description
    assert "Love it ♥ bbold/b" in md.description and "Credit: Bob (@bob)" in md.description
    assert not any("<" in tag or ">" in tag for tag in md.tags)


def test_a_less_than_sign_before_a_number_is_only_stripped():
    assert youtube_title("Sales <30 this year") == "Sales 30 this year"
    assert youtube_title("a<3") == "a3"


def test_a_title_of_only_brackets_still_gets_a_title():
    assert compose(title="<>", description="", keywords=[]).title == "Watch this"
    assert compose(title="<>", description="A thing happened", keywords=[]).title == "A thing happened"


def test_description_limit_is_counted_in_bytes():
    # 3 bytes a character, so a character count would let this through at 15000 bytes.
    md = compose(title="T", description="हिंदी शब्द " * 800, keywords=["dance"],
                 author="bob", source_url="https://example.com/x", platform="vimeo")
    assert _bytes(md.description) <= 5000
    assert md.description.endswith("Credit: bob (@bob) on Vimeo\nhttps://example.com/x")
    assert "#dance #Shorts" in md.description
    assert "\ufffd" not in md.description


def test_a_body_that_exactly_fits_is_not_cut():
    tail = "\n\n#Shorts"
    body = "x" * (5000 - len(tail))
    assert compose(title="T", description=body, keywords=[]).description == body + tail


def test_a_cut_body_ends_on_a_whole_word():
    md = compose(title="T", description="word " * 2000, keywords=[])
    body = md.description.split("\n\n")[0]
    assert body.endswith("word") and _bytes(md.description) <= 5000


def test_text_python_cannot_encode_is_dropped():
    assert youtube_title("Heat \ud83d kills") == "Heat kills"
    assert youtube_description("Heat \ud83d kills") == "Heat kills"


def test_youtube_title_keeps_to_100_characters():
    assert len(youtube_title("word " * 60)) <= 100
    assert len(youtube_title("x" * 300)) == 100
    assert youtube_title("  <Two>\nlines  ") == "Two lines"


def test_youtube_description_keeps_an_owners_line_breaks():
    assert youtube_description("First <line>\n\nSecond line") == "First line\n\nSecond line"
    assert _bytes(youtube_description("श" * 3000)) <= 5000


def _api_length(tags):
    # As documented: commas between tags count, and a tag with a space counts its quotes.
    return sum(len(t) + (2 if " " in t else 0) for t in tags) + max(len(tags) - 1, 0)


def test_tag_total_is_counted_the_way_youtube_counts_it():
    tags = youtube_tags([f"a long tag about the heat number {i}" for i in range(100)])
    assert 10 < len(tags) < 100 and _api_length(tags) <= 500


def test_tags_lose_what_would_change_how_youtube_reads_them():
    assert youtube_tags(['<heat>', 'a, b', '"quoted"', "", "  ", "HEAT", None]) == ["heat", "a b", "quoted"]


# ------------------------------------------------------------- reach words
@pytest.mark.parametrize("tag", [
    "viral", "viral video", "trending now", "fyp video", "Viral Shorts", "Reels Video", "#viralvideo", "viralshorts",
    "foryoupage", "for you", "for you page", "goes viral",
])
def test_a_reach_word_rules_out_the_whole_tag(tag):
    assert build_tags([tag]) == ["shorts"]
    md = compose(title="T", description="B", keywords=[tag, "dancing"])
    assert md.description.startswith("B\n\n#dancing #Shorts")
    assert compose(title="T", description="B", keywords=[], topic_tags=[tag]).description.startswith("B\n\n#Shorts")


@pytest.mark.parametrize("tag", ["dancing", "real estate", "reel to reel", "virus outbreak", "trend analysis", "tips for your home"])
def test_words_that_only_look_like_reach_words_are_kept(tag):
    assert tag in build_tags([tag])
