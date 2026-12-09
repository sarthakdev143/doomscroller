"""Motion audio's pure logic: word alignment on our own voice, number runs, SFX beats, music choice and drop placement."""
import numpy as np

from app.clipper import sfx
from app.clipper.transcribe import Word
from app.motion import audio, worker


def test_align_maps_whisper_words_onto_the_script_even_when_misspelt():
    line = "और नंबर वन, बुर्ज खलीफा, आठ सौ मीटर।"
    heard = [["और", 0.0, 0.2], ["नंबर", 0.25, 0.6], ["वन", 0.6, 0.8], ["बूर्च", 1.0, 1.4], ["कलीपा", 1.4, 1.9],
             ["आठ", 2.1, 2.3], ["सौ", 2.3, 2.6], ["मीटर", 2.6, 3.0]]
    words, share = audio.align(line, heard, 3.2)
    assert [w.text for w in words] == line.split()
    assert share > 0.8
    # बुर्ज खलीफा anchored on the letters Whisper got right; a word is held on screen up to the next one (gap < 0.3 s).
    assert abs(words[3].start - 1.0) < 0.1 and abs(words[4].start - 1.4) < 0.15 and words[4].end == words[5].start
    assert all(a.start <= a.end <= b.start + 1e-9 for a, b in zip(words, words[1:]))


def test_align_spreads_unheard_words_and_falls_back_when_whisper_heard_nothing():
    words, share = audio.align("one two three four", [["one", 0.0, 0.3], ["four", 1.5, 1.8]], 2.0)
    assert share == 0.5
    assert words[1].start >= words[0].end - 1e-9 and words[2].end <= words[3].start + 1e-9
    fallback, share = audio.align("one two three", [["completely", 0.0, 1.0], ["different", 1.0, 2.0]], 3.0)
    assert share < 0.3 and fallback[0].start == 0.0 and abs(fallback[-1].end - 3.0) < 1e-9
    assert audio.align("one two", None, 1.0)[1] == 0.0


def test_the_main_number_is_the_longest_run():
    words = [Word(t, i, i + 1) for i, t in enumerate(
        "And number one, the Burj Khalifa, eight hundred and twenty-eight metres.".split())]
    assert audio.said_number(words) == (6, 10)
    assert audio.number_runs(words) == [(2, 2), (6, 9)]
    hindi = [Word(t, i, i + 1) for i, t in enumerate("मक्का क्लॉक टावर, छह सौ एक मीटर,".split())]
    assert audio.said_number(hindi) == (3, 6)


def test_cues_whoosh_every_cut_tick_through_counters_and_rise_into_the_reveal():
    spans = [(0, 0.25, 3.0), (3.0, 3.1, 6.0), (6.0, 6.1, 9.0)]
    cues = audio.cues(spans, [None, (3.0, 4.2), None], 7.5)
    kinds = [c.sound for c in cues]
    assert kinds.count(sfx.WHOOSH) == 2 and kinds.count(sfx.TICK) == audio.COUNT_TICKS - 1
    ticks = [c.at for c in cues if c.sound == sfx.TICK]
    assert ticks == sorted(ticks) and 3.0 < ticks[0] and ticks[-1] < 4.2
    assert ticks[1] - ticks[0] < ticks[-1] - ticks[-2]  # the counter slows down, so do its ticks
    riser = next(c for c in cues if c.sound == sfx.RISER)
    assert abs(riser.at + sfx.RISER_SEC - 7.5) < 1e-9 and any(c.sound == sfx.IMPACT and c.at == 7.5 for c in cues)


def test_mood_pick_and_drop_offset():
    assert audio.mood("the tallest buildings", "dramatic") == "epic"
    assert audio.mood("the deadliest war in history", "curious") == "dark"
    assert audio.mood("the deadliest war in history", "funny") == "funny"
    assert {t["mood"] for t in audio.LIBRARY["tracks"]} == {"epic", "curious", "funny", "dark", "upbeat", "story_build",
                                                            "story_payoff", "setup_payoff"}
    assert 25 <= len(audio.LIBRARY["tracks"]) <= 40
    assert audio.pick("epic", "a")["mood"] == "epic" and audio.pick("epic", "a") == audio.pick("epic", "a")
    # The strongest drop that leaves room for the whole video wins; none usable means start at 0 with no drop.
    assert audio.offset_for([(10.0, 4.0), (40.0, 9.0), (100.0, 12.0)], 30.0, 40.0, 100.0) == (10.0, 30.0)
    assert audio.offset_for([(5.0, 9.0)], 30.0, 40.0, 120.0) == (0.0, None)


def test_mix_ducks_music_under_the_voice_and_lift_is_smooth():
    n = audio.RATE * 2
    env = audio.duck([(0.5, 1.0)], n)
    assert env[int(0.75 * audio.RATE)] < env[int(1.9 * audio.RATE)] / 2
    lifted = audio.lift(np.ones(n, dtype=np.float32), [(0.5, 1.0)], db=6.0)
    assert abs(lifted[int(0.75 * audio.RATE)] - 10 ** (6 / 20)) < 1e-3 and lifted[0] == 1.0
    assert np.max(np.abs(np.diff(lifted))) < 0.1
    voice = np.ones(n, dtype=np.float32) * 0.5
    parts = audio.stems(voice, np.zeros(n, dtype=np.float32), np.ones((n, 2), dtype=np.float32), [(0.5, 1.0)], 2.0)
    assert set(parts) == {"voice", "sfx", "music"} and all(p.shape == (n, 2) for p in parts.values())
    assert np.max(np.abs(sum(parts.values()))) <= 0.9 + 1e-6
    assert parts["music"][int(0.75 * audio.RATE), 0] < parts["music"][int(0.3 * audio.RATE), 0]  # ducked under words


def test_timing_props_and_beats_follow_the_engine_contract():
    from app.motion import pipeline
    script = {"template": "ranking", "title": "T", "hook": "h", "outro": "o",
              "items": [{"name": "A", "say": "A, six hundred one metres."},
                        {"name": "Burj Khalifa", "say": "And number one, Burj Khalifa, eight hundred metres."}]}
    spans = pipeline.timeline([1.0, 2.0, 3.0, 1.0])
    words = [[Word("h", spans[0][1], spans[0][1] + 0.5)],
             audio.shifted(audio.estimate(script["items"][0]["say"].split(), 0, 2.0), spans[1][1]),
             audio.shifted(audio.estimate(script["items"][1]["say"].split(), 0, 3.0), spans[2][1]),
             [Word("o", spans[3][1], spans[3][1] + 0.5)]]
    counts, reveal = pipeline.beats(script, spans, words)
    assert counts[0] is None and counts[3] is None
    assert counts[2][1] == round(words[2][6].end, 3)  # the counter ends as "eight hundred" is said
    assert reveal == round(words[2][3].start, 3)  # the #1 name
    props = pipeline.timing_props({"duration": spans[-1][2], "spans": spans, "counts": counts, "line_words": words,
                                   "reveal": reveal, "drop": None})
    assert set(props["scenes_t"][1]) == {"start", "voice", "end", "count"}
    assert props["words"][0] == {"text": "h", "start": spans[0][1], "end": spans[0][1] + 0.5}
    assert len(props["words"]) == sum(map(len, words))


def test_caption_words_stay_apart_whatever_whisper_hears():
    """The "THEBIGGEST" / "REXSTRETCHED" review finding: Whisper may hear two words as one (or one as two); the caption
    words are always the script's own, one per space-separated word, in en, hi and mr. (The render side of the same
    bug, words drawn touching, is caught per frame by the overlap gate: every caption word is its own box.)"""
    cases = {
        "en": ("And the biggest, T. rex stretched twelve metres.",
               [["Andthebiggest", 0.0, 0.9], ["T.", 1.0, 1.1], ["rexstretched", 1.1, 1.9], ["twelve", 2.0, 2.3],
                ["metres.", 2.3, 2.7]]),
        "hi": ("और नंबर वन, बुर्ज खलीफा।", [["औरनंबर", 0.0, 0.6], ["वन", 0.6, 0.8], ["बुर्जखलीफा", 0.9, 1.8]]),
        "mr": ("आणि नंबर एक, बुर्ज खलिफा.", [["आणिनंबर", 0.0, 0.6], ["एक", 0.6, 0.8], ["बुर्ज", 0.9, 1.2],
                                           ["खलि", 1.2, 1.5], ["फा", 1.5, 1.8]]),
    }
    from app.clipper import captions
    from app.motion import pipeline
    for lang, (line, heard) in cases.items():
        words, _ = audio.align(line, heard, 3.0)
        assert [w.text for w in words] == line.split() == captions.caption_tokens(line), lang
        assert all(a.end <= b.start + 1e-9 for a, b in zip(words, words[1:])), lang
        props = pipeline.timing_props({"duration": 3.0, "spans": [(0.0, 0.0, 3.0)], "counts": [None],
                                       "line_words": [words], "reveal": None, "drop": None})
        assert [w["text"] for w in props["words"]] == line.split(), lang


def test_every_template_gets_counters_on_its_numbers_and_a_reveal():
    from app.motion import pipeline
    spans = pipeline.timeline([1.0, 2.0, 2.0, 1.0])

    def said(line, at):
        return audio.shifted(audio.estimate(line.split(), 0, 2.0), at)

    globe = {"template": "globe", "title": "T", "hook": "h", "outro": "o",
             "places": [{"name": "Vostok", "say": "Vostok hit minus eighty nine degrees."},
                        {"name": "Death Valley", "say": "Death Valley reached fifty six degrees."}]}
    words = [[Word("h", 0.3, 0.6)], said(globe["places"][0]["say"], spans[1][1]),
             said(globe["places"][1]["say"], spans[2][1]), [Word("o", spans[3][1], spans[3][1] + .5)]]
    counts, reveal = pipeline.beats(globe, spans, words)
    assert counts[0] is None and counts[3] is None and counts[1][1] == round(words[1][4].end, 3)
    assert reveal == round(spans[1][0], 3)  # the cut after the hook
    assert pipeline._screen_text(globe, 1) == ["Vostok"] and pipeline._screen_text(globe, 0) == ["T"]
    sizes = {"template": "sizes", "title": "T", "hook": "h", "outro": "o",
             "items": [{"name": "Car", "say": "A car is four metres."}, {"name": "Blue whale", "say": "The blue whale is thirty metres."}]}
    words[1:3] = [said(sizes["items"][0]["say"], spans[1][1]), said(sizes["items"][1]["say"], spans[2][1])]
    _, reveal = pipeline.beats(sizes, spans, words)
    assert reveal == round(words[2][1].start, 3)  # the biggest's name, as in a ranking
    race = {"template": "barrace", "title": "T", "hook": "h", "outro": "o", "beats": [{"say": "a"}, {"say": "b"}]}
    assert pipeline.beats(race, spans, words)[0] == [None] * 4


def test_worker_splits_sentences_and_trims_padding():
    assert worker.sentences("Is it? Yes! It is.") == [("Is it?", 0.24), ("Yes!", 0.2), ("It is.", 0.0)]
    line = "He was fishing when it hit him, and set his hair on fire. Then, nothing."
    assert worker.sentences(line) == [("He was fishing when it hit him, and set his hair on fire.", 0.18),
                                      ("Then, nothing.", 0.0)]  # no clause pause: commas stay inside
    assert worker.sentences(line, 0.28) == [("He was fishing when it hit him,", 0.28),
                                            ("and set his hair on fire.", 0.18), ("Then,", 0.28), ("nothing.", 0.0)]
    sound = np.concatenate([np.zeros(2400), np.ones(100), np.zeros(4800)]).astype(np.float32)
    assert len(worker.trim(sound, 24000)) == 100 + 2 * 720
    for name, v in worker.VOICES.items():
        assert v["lang"] in worker.DEFAULT_VOICE, name
    assert all(worker.VOICES[v]["lang"] == lang for lang, v in worker.DEFAULT_VOICE.items())


def test_foley_lays_beds_panned_footsteps_falls_and_the_things_the_narrator_names(monkeypatch, tmp_path):
    rate = audio.RATE
    tick = np.zeros((rate, 2), dtype=np.float32)
    for k in range(4):  # a take of four steps, 0.25 s apart
        tick[k * rate // 4:k * rate // 4 + 200] = 0.5
    asked = []

    def fake(key, cache):
        asked.append(key)
        return tick.copy() if key in ("0514", "2452") else np.full((rate, 2), 0.05, dtype=np.float32)

    monkeypatch.setattr(audio, "_foley_sound", fake)
    film = {"fps": 24, "beats": [
        {"place": "street", "start": 0, "end": 48, "actors": [{"clips": [["walk", 0.0]]}]},
        {"place": "room", "start": 48, "end": 96, "actors": [{"clips": [["fall", 0.5]]}]}]}
    out = audio.foley(film, [[0.5, -1.0, 1.0, "street"]], [Word("The", 2.1, 2.3), Word("bomb.", 2.3, 2.6)], 4.0,
                      tmp_path, "seed")
    assert out.shape == (rate * 4 + 1, 2)
    step = out[int(0.5 * rate):int(0.55 * rate)]
    assert np.abs(step[:, 0]).max() > 3 * np.abs(step[:, 1]).max()  # panned hard left
    assert "1713" in asked and "2387" in asked and "2452" in asked and "1807" in asked  # beds, the fall, the bomb
    assert np.abs(out[int(1.0 * rate)]).max() > 0  # the street's bed plays under the beat


def test_the_story_music_arc_stops_for_the_breath_and_lands_the_payoff_on_the_twist():
    rate = audio.RATE
    build, payoff = np.ones((rate * 10, 2), dtype=np.float32), np.full((rate * 6, 2), 0.5, dtype=np.float32)
    out = audio.arc(build, payoff, 5.0, 0.45)
    assert out[int(4.0 * rate), 0] == 1.0 and out[int(4.8 * rate), 0] == 0.0 and out[int(5.1 * rate), 0] == 0.5
    assert len(out) == len(build)


def test_orpheus_tokens_become_snac_layers_and_the_gpu_voice_is_not_offered_to_cpu_customers():
    frame = [128266 + c for c in (1, 4096 + 2, 8192 + 3, 12288 + 4, 16384 + 5, 20480 + 6, 24576 + 7)]
    tokens = [128259, 999, 128257, *frame, *frame, 128266, 128258]  # a stray eighth code is dropped
    assert worker.snac_codes(tokens) == ([1, 1], [2, 5, 2, 5], [3, 4, 6, 7, 3, 4, 6, 7])
    assert worker.VOICES["orpheus_dan"]["cpu"] in worker.VOICES
    assert "orpheus_dan" not in worker.LANGUAGES["en"]
