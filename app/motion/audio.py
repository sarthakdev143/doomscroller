"""Everything a motion Short sounds like, after the voice is spoken (docs/saas/motion-audio.md).

- Word timings: Whisper's word timestamps on our OWN voice, mapped letter by letter onto the script's words (the text
  is known exactly, so only the timing is taken from Whisper).
- Delivery: numbers and the words on screen get a small lift; a beat of silence before the #1 name.
- Music: a CC0 track from ``music.json`` picked by mood, fetched once into the cache, its strongest drop placed on the
  reveal, ducked under every spoken word.
  A story (story3d) arcs instead: a build bed, silence for the breath before the twist, then an ironic payoff bed
  entering on its downbeat with the twist line (both picked from tracks a listening model scored for the role).
- SFX: a whoosh into every scene, a riser into the reveal and a hit on it, ticks while a counter runs. A story gets
  real foley (``foley.json``, BigSoundBank, CC0-like): each place's ambience, a footstep for every foot Blender saw
  land (panned to where it is on screen, in the place's reverb), falls, cloth, and the things the narrator names.
- The mix lands at -14 LUFS (two-pass loudnorm, in the final mux).
"""
from __future__ import annotations

import difflib
import hashlib
import json
import math
import re
import subprocess
import time
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Optional

from app.clipper import captions, sfx
from app.clipper.transcribe import Word
from app.winproc import background_subprocess_kwargs

RATE = sfx.RATE
ROOT = Path(__file__).resolve().parent
LIBRARY = json.loads((ROOT / "music.json").read_text(encoding="utf-8"))
_ARCHIVE = "https://archive.org/download/freepd/"

# shortcut: number words are matched from this list, so a Hindi number with no word below in it ("अट्ठाईस" alone) is
# not lifted; add the 1-99 words if numbers ever sound flat.
_NUMBER_WORDS = frozenset(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
    "eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred thousand million billion trillion "
    "percent half dozen "
    "एक दो तीन चार पाँच पांच छह सात आठ नौ दस बीस तीस चालीस पचास साठ सत्तर अस्सी नब्बे सौ हजार लाख करोड अरब प्रतिशत "
    "शंभर एकशे दोनशे तीनशे चारशे पाचशे सहाशे सातशे आठशे नऊशे कोटी टक्के".split())
_JOINERS = frozenset({"and", "point", "और", "दशमलव"})
_DARK = re.compile(r"\b(death|dead|dies?|kill|killer|war|disaster|horror|scary|creepy|murder|apocalypse|extinct|"
                   r"poison|deadly)\b|मौत|मृत्यु|युद्ध|खतरनाक|ख़तरनाक|डरावन|तबाही|ज़हर|जहर", re.I)
MOODS = {"curious": "curious", "dramatic": "epic", "funny": "funny", "inspiring": "upbeat"}


def _norm(text: str) -> str:
    """Letters only, lower case, nukta dropped: Whisper and the script spell the same sound differently."""
    text = unicodedata.normalize("NFC", unicodedata.normalize("NFD", str(text)).replace("\u093c", "")).lower()
    return "".join(c for c in text if c.isalnum() or unicodedata.category(c).startswith("M"))


def estimate(tokens: list[str], start: float, dur: float) -> list[Word]:
    """Words spread over [start, start + dur] by visible length: the fallback when a line could not be aligned."""
    weights = [captions.visual_len(t) + 2 for t in tokens]
    total, at, out = sum(weights) or 1, start, []
    for token, weight in zip(tokens, weights):
        span = dur * weight / total
        out.append(Word(token, at, at + span))
        at += span
    return out


def align(line: str, heard: Optional[list], dur: float) -> tuple[list[Word], float]:
    """The line's caption words timed from Whisper's words on our own audio, and the share of words anchored.

    Both texts are reduced to letters and matched letter by letter, so a word Whisper misspells still anchors on the
    letters it got right. Words with under half their letters matched are spread between their anchored neighbours.
    Under 30% anchored means Whisper heard something else: the whole line falls back to :func:`estimate`."""
    tokens = captions.caption_tokens(line)
    if not tokens:
        return [], 0.0
    known, owner = "", []
    for i, token in enumerate(tokens):
        n = _norm(token)
        known += n
        owner += [(i, k) for k in range(len(n))]
    said, times = "", []
    for text, s, e in heard or []:
        n = _norm(text)
        if not n or not (math.isfinite(s) and math.isfinite(e)) or e < s:
            continue
        said += n
        times += [(s + (e - s) * k / len(n), s + (e - s) * (k + 1) / len(n)) for k in range(len(n))]
    hits: list[list[tuple[int, float, float]]] = [[] for _ in tokens]
    if known and said:
        for a, b, size in difflib.SequenceMatcher(None, known, said, autojunk=False).get_matching_blocks():
            for k in range(size if size >= 2 else 0):  # a lone shared letter is chance, not the same word
                i, pos = owner[a + k]
                hits[i].append((pos, *times[b + k]))
    spans: list[Optional[tuple[float, float]]] = [None] * len(tokens)
    last_end = 0.0
    for i, token in enumerate(tokens):
        size = len(_norm(token))
        if not hits[i] or len(hits[i]) * 2 < size:
            continue
        (p0, s0, _), (p1, _, e1) = hits[i][0], hits[i][-1]
        letter = (e1 - s0) / (p1 - p0 + 1)
        s, e = s0 - p0 * letter, e1 + (size - 1 - p1) * letter
        if s < last_end - 0.05 or e <= s:  # out of order: a repeated word matched the wrong place
            continue
        spans[i] = (max(s, last_end), e)
        last_end = e
    anchored = sum(1 for sp in spans if sp) / len(tokens)
    if anchored < 0.3:
        return estimate(tokens, 0.0, dur), anchored
    words: list[Word] = []
    i = 0
    while i < len(tokens):
        if spans[i]:
            words.append(Word(tokens[i], *spans[i]))
            i += 1
            continue
        j = i
        while j < len(tokens) and not spans[j]:
            j += 1
        lo = words[-1].end if words else 0.0
        hi = spans[j][0] if j < len(tokens) else dur
        words += estimate(tokens[i:j], lo, max(0.0, hi - lo))
        i = j
    out = []
    for k, w in enumerate(words):  # captions hold a word until the next one starts, unless there is a real pause
        s = min(max(0.0, w.start), dur)
        e = min(max(s + 0.05, w.end), dur)
        nxt = words[k + 1].start if k + 1 < len(words) else None
        if nxt is not None and 0 <= nxt - e < 0.3:
            e = max(s + 0.05, nxt)
        out.append(Word(w.text, round(s, 3), round(e, 3)))
    return out, anchored


def shifted(words: list[Word], by: float) -> list[Word]:
    return [Word(w.text, round(w.start + by, 3), round(w.end + by, 3)) for w in words]


def is_number(token: str) -> bool:
    n = _norm(token)
    return bool(n) and (any(c.isdigit() for c in n) or n in _NUMBER_WORDS
                        or any(p in _NUMBER_WORDS for p in re.split(r"[-–]", token.lower().strip(".,!?।"))))


def number_runs(words: list[Word]) -> list[tuple[int, int]]:
    """(first, last) word index of each spoken number: "eight hundred and twenty eight" is one run."""
    runs, k = [], 0
    while k < len(words):
        if not is_number(words[k].text):
            k += 1
            continue
        j = k
        while j + 1 < len(words) and (is_number(words[j + 1].text) or (
                _norm(words[j + 1].text) in _JOINERS and j + 2 < len(words) and is_number(words[j + 2].text))):
            j += 1
        runs.append((k, j))
        k = j + 1
    return runs


_UNITS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen "
                                     "fourteen fifteen sixteen seventeen eighteen nineteen".split())}
_TENS = {w: 10 * (i + 2) for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split())}
_SCALES = {"hundred": 100, "thousand": 1000, "million": 10 ** 6, "billion": 10 ** 9}
_ORDINALS = {"first": "one", "second": "two", "third": "three", "fifth": "five", "eighth": "eight", "ninth": "nine",
             "twelfth": "twelve"}


def spoken_digits(tokens: list[str]) -> Optional[str]:
    """An English spoken number as captions show it: "nineteen forty-two" 1942, "sixty-seventh" 67th, "seven
    hundred and twenty" 720, keeping the last token's punctuation. None when it is not a number, or when it is under 3
    ("one", "first", "second": words read better there, and "second" is also a unit of time)."""
    tail = re.search(r"[^\w-]*$", tokens[-1]).group() if tokens else ""
    parts = [p for t in tokens for p in re.split(r"[-–]", t.lower().strip(".,!?;:'\"")) if p and p != "and"]
    if not parts:
        return None
    ordinal = False
    last = parts[-1]
    if last in _ORDINALS or last.endswith(("th", "ieth")):
        base = _ORDINALS.get(last) or (last[:-4] + "y" if last.endswith("ieth") else last[:-2])
        parts[-1], ordinal = base, True
    groups, total, current = [], 0, None  # groups: the plain "nineteen" "forty-two" pairs of a year said aloud
    for p in parts:
        if p in _UNITS or p in _TENS:
            value = _UNITS.get(p, _TENS.get(p))
            joins = current is not None and ((current >= 100 and current % 100 == 0) or
                                             (current % 100 >= 20 and current % 10 == 0 and value < 10))
            if current is not None and not joins:
                groups.append(current)
                current = value
            else:
                current = (current or 0) + value
        elif p in _SCALES:
            current = (current or 1) * _SCALES[p]
            if _SCALES[p] >= 1000:
                total, current = total + current, None
        else:
            return None
    if groups:  # a year: "nineteen forty-two"
        if len(groups) != 1 or total or not (10 <= groups[0] <= 99 and current is not None and current < 100):
            return None
        value = groups[0] * 100 + current
    else:
        value = total + (current or 0)
    if value < 3:
        return None
    suffix = ""
    if ordinal:
        suffix = "th" if 10 <= value % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(value % 10, "th")
    return f"{value}{suffix}{tail}"


def said_number(words: list[Word]) -> Optional[tuple[float, float]]:
    """When the line's main number is spoken: its longest number run (the later one on a tie), so "number one, eight
    hundred and twenty eight metres" gives the 828, not the "one"."""
    runs = number_runs(words)
    if not runs:
        return None
    i, j = max(runs, key=lambda r: (r[1] - r[0], r[0]))
    return words[i].start, words[j].end


def lifted(words: list[Word], keys: set[str]) -> list[tuple[float, float]]:
    """Spans to lift: every spoken number, and the words also shown on screen (``keys``)."""
    spans = [(words[i].start, words[j].end) for i, j in number_runs(words)]
    return spans + [(w.start, w.end) for w in words if _norm(w.text) in keys]


def screen_words(*texts: str) -> set[str]:
    """The script words a viewer also reads on screen (title, headline, item name), normalised, 3+ letters."""
    return {n for t in texts for n in map(_norm, captions.caption_tokens(t or "")) if len(n) >= 3}


def find(words: list[Word], name: str) -> Optional[int]:
    """Index of the word that starts ``name`` in the line, or None."""
    first = next((n for n in map(_norm, captions.caption_tokens(name)) if n), "")
    return next((k for k, w in enumerate(words) if first and _norm(w.text) == first), None) if first else None


# ------------------------------------------------------------------ voice audio (numpy from here down)

def load(path: Path):
    """A wav as mono float32 at RATE."""
    import numpy as np
    from app.clipper.media import read_ffmpeg
    raw = read_ffmpeg(["-i", str(path), "-ac", "1", "-ar", str(RATE), "-f", "f32le", "-"])
    return np.frombuffer(raw, dtype=np.float32).copy()


def lift(audio, spans: list[tuple[float, float]], db: float = 3.0, ramp: float = 0.02):
    """``audio`` with each span ``db`` louder, eased in and out so the lift never clicks."""
    import numpy as np
    gain = np.ones(len(audio), dtype=np.float32)
    up, edge = 10 ** (db / 20) - 1, max(1, int(RATE * ramp))
    for s, e in spans:
        a, b = max(0, int(s * RATE) - edge), min(len(audio), int(e * RATE) + edge)
        if b <= a:
            continue
        shape = np.ones(b - a, dtype=np.float32)
        r = min(edge, (b - a) // 2)
        if r:
            shape[:r] = np.linspace(0, 1, r)
            shape[-r:] = np.linspace(1, 0, r)
        gain[a:b] = np.maximum(gain[a:b], 1 + up * shape)
    return audio * gain


def pause_before(audio, words: list[Word], index: int, seconds: float):
    """A beat of silence before ``words[index]`` (cut midway in the gap before it); later words move with it."""
    import numpy as np
    prev_end = words[index - 1].end if index > 0 else 0.0
    cut = int(RATE * (prev_end + words[index].start) / 2)
    audio = np.concatenate([audio[:cut], np.zeros(int(RATE * seconds), dtype=audio.dtype), audio[cut:]])
    return audio, words[:index] + shifted(words[index:], seconds)


# ------------------------------------------------------------------ SFX

COUNT_TICKS = 9


def cues(spans: list[tuple[float, float, float]], counts: list[Optional[tuple[float, float]]],
         reveal: Optional[float]) -> list[sfx.Cue]:
    """Whoosh into every cut, ticks across each counter (spaced like its ease-out), riser and hit on the reveal."""
    out = [sfx.Cue(max(0.0, s - 0.1), sfx.WHOOSH) for s, _, _ in spans[1:]]
    for window in counts:
        if window:
            t0, t1 = window
            # The on-screen counter eases out (fast, then settling): tick k lands where it passes k/N of the value.
            out += [sfx.Cue(t0 + (t1 - t0) * (1 - (1 - k / COUNT_TICKS) ** (1 / 3)), sfx.TICK)
                    for k in range(1, COUNT_TICKS)]
            out.append(sfx.Cue(t1, sfx.POP))
    if reveal is not None:
        out += [sfx.Cue(max(0.0, reveal - sfx.RISER_SEC), sfx.RISER), sfx.Cue(reveal, sfx.IMPACT)]
    return out


# ------------------------------------------------------------------ music

def mood(text: str, tone: str) -> str:
    """The library mood for a script: its tone, unless the story itself is dark (and not played for laughs)."""
    if tone != "funny" and _DARK.search(text):
        return "dark"
    return MOODS.get(tone, "curious")


def pick(mood_name: str, seed: str) -> dict:
    tracks = [t for t in LIBRARY["tracks"] if t["mood"] == mood_name] or LIBRARY["tracks"]
    return tracks[int(hashlib.sha1(seed.encode()).hexdigest(), 16) % len(tracks)]


def fetch(track: dict, cache: Path) -> Optional[Path]:
    """The track's mp3 from the cache, downloaded once from archive.org and checked against its SHA-1; None offline."""
    path = cache / "music" / f"{track['sha1']}.mp3"
    if path.is_file():
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    # a named client (archive.org turns away Python's default agent from some hosts), three tries a few seconds apart
    req = urllib.request.Request(_ARCHIVE + urllib.parse.quote(track["file"]),
                                 headers={"User-Agent": "doomscroller-motion/1.0 (+https://github.com/sarthakdev143)"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                tmp.write_bytes(r.read())
            if hashlib.sha1(tmp.read_bytes()).hexdigest() != track["sha1"]:
                raise ValueError(f"checksum mismatch for {track['file']}")
            tmp.replace(path)
            return path
        except (OSError, ValueError):
            tmp.unlink(missing_ok=True)
            if attempt < 2:
                time.sleep(4 * (attempt + 1))
    return None


def drops(path: Path) -> list[tuple[float, float]]:
    """(time, strength) of the track's drops: where the next 2 s are clearly louder than the last 2 s. Cached."""
    import numpy as np
    from app.clipper.media import read_ffmpeg
    memo = path.with_suffix(".drops.json")
    if memo.is_file():
        return [tuple(d) for d in json.loads(memo.read_text(encoding="utf-8"))]
    raw = read_ffmpeg(["-i", str(path), "-ac", "1", "-ar", "8000", "-f", "f32le", "-"])
    y = np.frombuffer(raw, dtype=np.float32)
    hop = 800  # 0.1 s
    energy = np.array([float(np.mean(y[i:i + hop] ** 2)) for i in range(0, len(y) - hop, hop)]) + 1e-9
    found = []
    for i in range(20, len(energy) - 20):
        ratio = energy[i:i + 20].mean() / energy[i - 20:i].mean()
        if ratio > 2.0:  # +3 dB
            found.append((round(i * 0.1, 1), round(float(10 * np.log10(ratio)), 1)))
    peaks = [d for d in found if all(d[1] >= o[1] for o in found if abs(o[0] - d[0]) <= 1.5)]
    memo.write_text(json.dumps(peaks), encoding="utf-8")
    return peaks


def offset_for(track_drops: list[tuple[float, float]], reveal: float, duration: float, length: float) -> tuple[float, Optional[float]]:
    """Where to start the track so its strongest usable drop lands on ``reveal``: (offset, drop time in the video)."""
    usable = [(t, db) for t, db in track_drops if t >= reveal and t - reveal + duration <= length - 0.5]
    if not usable:
        return 0.0, None
    t, _ = max(usable, key=lambda d: (d[1], -d[0]))
    return round(t - reveal, 2), reveal


def bed(path: Path, offset: float, duration: float):
    """``duration`` seconds of the track from ``offset``, stereo at RATE, levelled to a fixed RMS."""
    import numpy as np
    from app.clipper.media import read_ffmpeg
    raw = read_ffmpeg(["-stream_loop", "-1", "-ss", f"{offset:.2f}", "-i", str(path), "-t", f"{duration:.3f}", "-ac", "2", "-ar", str(RATE),
                       "-f", "f32le", "-"])
    music = np.frombuffer(raw, dtype=np.float32).reshape(-1, 2).copy()
    rms = float(np.sqrt(np.mean(music ** 2))) if len(music) else 0.0
    return music * (0.1 / rms) if rms > 0 else music


def downbeat(path: Path, after: float = 1.0) -> float:
    """The track's first clear onset after ``after`` seconds (a note or beat starting): where a cut into it lands
    on the music. Cached beside the file."""
    import numpy as np
    from app.clipper.media import read_ffmpeg
    memo = path.with_suffix(".downbeat.json")
    if memo.is_file():
        return float(json.loads(memo.read_text(encoding="utf-8")))
    raw = read_ffmpeg(["-i", str(path), "-t", "20", "-ac", "1", "-ar", "8000", "-f", "f32le", "-"])
    y = np.frombuffer(raw, dtype=np.float32)
    energy = np.array([float(np.mean(y[i:i + 80] ** 2)) for i in range(0, len(y) - 80, 80)]) + 1e-9  # 10 ms
    rise = energy[1:] / np.maximum(np.convolve(energy, np.ones(50) / 50, "same")[:-1], 1e-9)
    start = int(after * 100)
    hits = [i for i in range(start, len(rise) - 20) if rise[i] > 2.5 and rise[i] == rise[i - 20:i + 20].max()]
    at = round((hits[0] + 1) / 100, 2) if hits else after
    memo.write_text(json.dumps(at), encoding="utf-8")
    return at


def arc(build, payoff, reveal: float, hold: float):
    """The story's music arc: the build bed until the breath before the twist (faded out), silence through the
    breath, then the payoff bed coming in on its downbeat with the twist line. Both beds are stereo at RATE, each
    already starting where it should play from; -> one bed as long as ``build``."""
    import numpy as np
    out = np.zeros_like(build)
    stop, back, fade = int(RATE * max(0.0, reveal - hold)), int(RATE * reveal), int(RATE * 0.3)
    out[:stop] = build[:stop]
    if stop:
        out[max(0, stop - fade):stop] *= np.linspace(1, 0, min(fade, stop))[:, None]
    take = min(len(out) - back, len(payoff))
    if take > 0:
        out[back:back + take] = payoff[:take]
    return out


# ------------------------------------------------------------------ foley (story3d)

FOLEY = json.loads((ROOT / "foley.json").read_text(encoding="utf-8"))


def _foley_sound(key: str, cache: Path):
    """A BigSoundBank recording (foley.json) as stereo float32 at RATE, fetched once into the cache; None offline."""
    import numpy as np
    from app.clipper.media import read_ffmpeg
    path = cache / "foley" / f"{key}.mp3"
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part")
        try:
            urllib.request.urlretrieve(f"https://bigsoundbank.com/UPLOAD/mp3/{key}.mp3", tmp)
            tmp.replace(path)
        except OSError:
            tmp.unlink(missing_ok=True)
            return None
    raw = read_ffmpeg(["-i", str(path), "-ac", "2", "-ar", str(RATE), "-f", "f32le", "-"])
    return np.frombuffer(raw, dtype=np.float32).reshape(-1, 2).copy()


def hits(sound, length: float = 0.38) -> list:
    """The single hits in a take of several (a run of footsteps): ``length`` s from each onset, faded out."""
    import numpy as np
    hop = RATE // 100
    mono = np.abs(sound).mean(axis=1)
    env = np.array([float(mono[i:i + hop].mean()) for i in range(0, len(mono) - hop, hop)])
    if not len(env):
        return []
    thr, out, last = 0.3 * float(env.max()), [], -100
    for i in range(10, len(env) - 10):
        if env[i] > thr and env[i] == env[i - 10:i + 10].max() and i - last > 25:
            a = max(0, (i - 2) * hop)
            clip = sound[a:a + int(RATE * length)].copy()
            clip *= np.linspace(1, 0, len(clip))[:, None] ** 2
            out.append(clip)
            last = i
    return out


def _reverb(sound, seconds: float, rng):
    """``sound`` in a room whose reverb dies away in ``seconds`` (a decaying-noise impulse, 25% wet)."""
    import numpy as np
    if seconds <= 0:
        return sound
    t = np.arange(int(RATE * seconds)) / RATE
    ir = rng.standard_normal((len(t), 2)) * np.exp(-6.9 * t / seconds)[:, None]
    ir /= np.sqrt(np.sum(ir ** 2, axis=0))
    n = len(sound) + len(ir) - 1
    wet = np.stack([np.fft.irfft(np.fft.rfft(sound[:, c], n) * np.fft.rfft(ir[:, c], n), n) for c in (0, 1)], axis=1)
    out = np.zeros((n, 2), dtype=np.float32)
    out[:len(sound)] = sound
    return out + 0.25 * wet.astype(np.float32)


def _lay(track, sound, at: float, peak: float, pan: float = 0.0) -> None:
    """Mix ``sound`` into ``track`` at ``at`` s, its peak at ``peak``, panned (-1 left .. 1 right, equal power)."""
    import numpy as np
    top = float(np.max(np.abs(sound))) if len(sound) else 0.0
    a = max(0, int(RATE * at))
    if top <= 0 or a >= len(track):
        return
    angle = (max(-1.0, min(1.0, pan)) + 1) * math.pi / 4
    gains = np.array([math.cos(angle), math.sin(angle)], dtype=np.float32) * math.sqrt(2)
    part = sound[:len(track) - a] * (peak / top) * gains
    track[a:a + len(part)] += part


def foley(film: dict, steps: list, words: list[Word], duration: float, cache: Path, seed: str):
    """The picture's own sound, stereo at RATE: each place's ambience bed, a footstep for every foot that lands
    (Blender's ``steps``: time, pan, gain, place; the place's floor, its reverb), a body hitting the ground on a fall,
    cloth on a gesture, a whoosh into a new place, and the things the narrator names (a bomb, thunder, a phone).
    Sounds that cannot be fetched are left out."""
    import numpy as np
    rng = np.random.default_rng(int(hashlib.sha1(seed.encode()).hexdigest()[:8], 16))
    out = np.zeros((int(RATE * duration) + 1, 2), dtype=np.float32)
    fps, places, got = film["fps"], FOLEY["places"], {}

    def sound(key):
        if key and key not in got:
            got[key] = _foley_sound(key, cache)
        return got.get(key) if key else None

    for i, beat in enumerate(film["beats"]):
        spec = places.get(beat["place"], {})
        s, e = beat["start"] / fps, beat["end"] / fps
        bed = sound(spec.get("bed"))
        if bed is not None and len(bed):
            need = int(RATE * (e - s + 0.6))
            loop = np.tile(bed, (need // len(bed) + 1, 1))[:need]
            fade = int(RATE * 0.3)
            loop[:fade] *= np.linspace(0, 1, fade)[:, None]
            loop[-fade:] *= np.linspace(1, 0, fade)[:, None]
            rms = float(np.sqrt(np.mean(loop ** 2))) or 1.0
            a = max(0, int(RATE * (s - 0.3)))
            part = loop[:len(out) - a] * ((0.03 if beat["place"] == "sky" else 0.012) / rms)
            out[a:a + len(part)] += part
        if i and beat["place"] != film["beats"][i - 1]["place"]:
            whoosh = sound(FOLEY["whoosh"][int(rng.integers(len(FOLEY["whoosh"])))])
            if whoosh is not None:
                _lay(out, whoosh[:int(RATE * 1.2)], max(0.0, s - 0.35), 0.1)
        for actor in beat["actors"]:
            for action, frac in actor["clips"]:
                key = FOLEY["actions"].get(action)
                clip = sound(key)
                if clip is not None:
                    take = hits(clip, 0.9)
                    if take:
                        _lay(out, _reverb(take[0], spec.get("reverb", 0), rng), s + (e - s) * frac +
                             (0.5 if action == "fall" else 0.05), 0.25 if action == "fall" else 0.05)
    slices: dict = {}
    for at, pan, gain, place in steps:
        surface = places.get(place, {}).get("steps")
        if not surface:
            continue
        if place not in slices:
            take = sound(FOLEY["steps"][surface])
            slices[place] = [_reverb(h, places[place]["reverb"], rng) for h in hits(take)] if take is not None else []
        if slices[place]:
            _lay(out, slices[place][int(rng.integers(len(slices[place])))], at, 0.1 * gain, pan)
    last: dict = {}
    for w in words:
        text = w.text.lower().strip(".,!?;:'\"")
        for rule in FOLEY["words"]:
            if re.match(rf"(?:{rule['match']})", text) and w.start - last.get(rule["sound"], -9) > 3:
                clip = sound(rule["sound"])
                if clip is not None:
                    _lay(out, clip[:int(RATE * 3)] * np.linspace(1, 0, min(len(clip), int(RATE * 3)))[:, None],
                         w.start, rule["gain"])
                    last[rule["sound"]] = w.start
    return out


# ------------------------------------------------------------------ the mix

DUCK_DB, OPEN_DB = -17.0, -9.0  # music under the voice, and between lines; relative to a voice at the same RMS


def duck(talk: list[tuple[float, float]], n: int, attack: float = 0.08, release: float = 0.35):
    """Music gain per sample: down while anyone talks (it starts dipping ``attack`` s before a word), up in pauses."""
    import numpy as np
    frames = n // 480 + 1  # 10 ms
    want = np.full(frames, 10 ** (OPEN_DB / 20))
    for s, e in talk:
        want[max(0, int((s - attack) * 100)):int(e * 100) + 1] = 10 ** (DUCK_DB / 20)
    out, level = np.empty(frames), want[0]
    fall, rise = 1 - math.exp(-1 / (attack * 100)), 1 - math.exp(-1 / (release * 100))
    for i, target in enumerate(want):
        level += (target - level) * (fall if target < level else rise)
        out[i] = level
    return np.interp(np.arange(n) / 480, np.arange(frames), out).astype(np.float32)


def stems(voice, effects, music, talk: list[tuple[float, float]], duration: float, foley=None) -> dict:
    """The voice, SFX (with a story's stereo ``foley``) and ducked music as stereo float32 stems of ``duration``
    seconds, levelled together: their sum is the mix (under 0.9 peak), so an editor (Remotion) can play the three
    files and hear the same thing."""
    import numpy as np
    n = int(RATE * duration)
    vo = np.zeros(n, dtype=np.float32)
    vo[:min(n, len(voice))] = voice[:n]
    rms = float(np.sqrt(np.mean(vo[vo != 0] ** 2))) if np.any(vo) else 0.0
    vo = vo * (0.1 / rms) if rms > 0 else vo
    fx = np.zeros(n, dtype=np.float32)
    fx[:min(n, len(effects))] = effects[:n] * 1.6  # the synth cues are built quiet for clips with loud speech
    fx = np.stack([fx, fx], axis=1)
    if foley is not None:
        fx[:min(n, len(foley))] += foley[:n]
    m = np.zeros((n, 2), dtype=np.float32)
    if music is not None and len(music):
        m[:min(n, len(music))] = music[:n]
        fade_in, fade_out = int(RATE * 0.4), int(RATE * 1.5)
        env = duck(talk, n)
        env[:fade_in] *= np.linspace(0, 1, fade_in)
        env[-fade_out:] *= np.linspace(1, 0, fade_out)
        m *= env[:, None]
    out = {"voice": np.stack([vo, vo], axis=1), "sfx": fx, "music": m}
    peak = float(np.max(np.abs(sum(out.values())))) if n else 0.0
    return {k: v * (0.9 / peak) for k, v in out.items()} if peak > 0.9 else out


def write_wav(path: Path, stereo) -> None:
    import wave
    import numpy as np
    pcm = (np.clip(stereo, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.tobytes())


TARGET_LUFS = -14.0


def loudnorm(path: Path) -> tuple[str, float]:
    """The second-pass loudnorm filter for ``path`` and the gain in dB it applies: measured once, then applied
    linearly, so the mix lands on -14 LUFS without the pumping of single-pass loudnorm."""
    spec = f"I={TARGET_LUFS}:TP=-1.5:LRA=11"
    run = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-af",
                          f"loudnorm={spec}:print_format=json", "-f", "null", "-"],
                         capture_output=True, text=True, encoding="utf-8", errors="replace",
                         stdin=subprocess.DEVNULL, **background_subprocess_kwargs(low_priority=True))
    found = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", run.stderr or "")
    if run.returncode != 0 or not found:
        return f"loudnorm={spec}", 0.0
    m = json.loads(found.group(0))
    gain = TARGET_LUFS - float(m["input_i"]) if math.isfinite(float(m["input_i"])) else 0.0
    return (f"loudnorm={spec}:measured_I={m['input_i']}:measured_TP={m['input_tp']}:measured_LRA={m['input_lra']}:"
            f"measured_thresh={m['input_thresh']}:offset={m['target_offset']}:linear=true", round(gain, 2))
