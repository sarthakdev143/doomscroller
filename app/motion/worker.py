"""The voice step, run in the motion venv (``MOTION_PYTHON``): one wav per narration line (Kokoro, or SYSPIN for
Marathi), then Whisper's word timestamps on that audio. The frames are drawn by the Remotion project (app/motion/remotion).

Kept apart from ``app.*`` on purpose: kokoro-onnx, torch and faster-whisper may live in their own venv, so this file
imports only the stdlib-only ``app.winproc``, never ``app.config``. ``python -m app.motion.worker tts job.json``.
The SaaS web process imports it for VOICES (stdlib only at import).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from app.winproc import background_subprocess_kwargs  # stdlib-only, safe in the motion venv

# Chosen by the bake-off (docs/saas/motion-audio.md): every voice here is free for commercial use and runs at least
# twice real time on a 4-core runner. ``speed`` > 1 is the Shorts pace. ``credit`` goes in the video description when
# the licence asks for it (``attribution``: CC BY); Apache-2.0 asks nothing of the audio a model makes.
_KOKORO = "Voice: Kokoro-82M (hexgrad), Apache-2.0"
_SYSPIN_CREDIT = "Voice: SYSPIN, SPIRE Lab, IISc Bengaluru (CC BY 4.0)"
VOICES = {
    "af_heart": {"engine": "kokoro", "model": "af_heart", "code": "en-us", "lang": "en", "speed": 1.1,
                 "label": "Heart: US female, warm", "credit": _KOKORO},
    "af_bella": {"engine": "kokoro", "model": "af_bella", "code": "en-us", "lang": "en", "speed": 1.12,
                 "label": "Bella: US female, energetic", "credit": _KOKORO},
    "am_fenrir": {"engine": "kokoro", "model": "am_fenrir", "code": "en-us", "lang": "en", "speed": 1.12,
                  "label": "Fenrir: US male, energetic", "credit": _KOKORO},
    # The owner's narrator (December 2026), on the CPU, at the owner's faster storytelling pace: about 3.1-3.3 words a
    # second with a short breath at each comma (0.8 with a 0.32 s breath measured 2.6 over a whole Short: too slow)
    "am_michael": {"engine": "kokoro", "model": "am_michael", "code": "en-us", "lang": "en", "speed": 0.97,
                   "clause_pause": 0.12, "label": "Michael: US male, calm storyteller", "credit": _KOKORO},
    # The story narrator (docs/saas/motion-blender.md, "Voice"): Orpheus 3B on the render GPU, Kokoro am_michael
    # without one. Apache-2.0 (its Llama 3.2 base: the Llama community licence); neither asks for credit.
    "orpheus_dan": {"engine": "orpheus", "model": "dan", "repo": "unsloth/orpheus-3b-0.1-ft", "lang": "en",
                    "speed": 1.0, "label": "Dan: US male storyteller, expressive (GPU)", "credit": "", "cpu": "am_michael"},
    "bm_george": {"engine": "kokoro", "model": "bm_george", "code": "en-gb", "lang": "en", "speed": 1.06,
                  "label": "George: British male, calm", "credit": _KOKORO},
    "hm_omega": {"engine": "kokoro", "model": "hm_omega", "code": "hi", "lang": "hi", "speed": 1.1,
                 "label": "Omega: Hindi male", "credit": _KOKORO},
    "hf_alpha": {"engine": "kokoro", "model": "hf_alpha", "code": "hi", "lang": "hi", "speed": 1.1,
                 "label": "Alpha: Hindi female", "credit": _KOKORO},
    "mr_male": {"engine": "syspin", "model": "MarathiMale", "file": "mr_male_vits_30hrs.pt", "lang": "mr",
                "speed": 1.08, "label": "Marathi male", "credit": _SYSPIN_CREDIT, "attribution": True},
    "mr_female": {"engine": "syspin", "model": "MarathiFemale", "file": "mr_female_vits_30hrs.pt", "lang": "mr",
                  "speed": 1.08, "label": "Marathi female", "credit": _SYSPIN_CREDIT, "attribution": True},
}
DEFAULT_VOICE = {"en": "am_michael", "hi": "hm_omega", "mr": "mr_male"}
# The voices per language, its default first: what the SaaS form, API and MCP offer for "Prompt to video" (its CPU
# runners: the GPU-only story narrator is not offered).
LANGUAGES = {lang: {v: VOICES[v]["label"] for v in sorted(VOICES, key=lambda v: v != default)
                    if VOICES[v]["lang"] == lang and "cpu" not in VOICES[v]}
             for lang, default in DEFAULT_VOICE.items()}


def credits(voice: str) -> list[str]:
    """The attribution a video made with ``voice`` must carry in its description (empty when its licence asks none)."""
    v = VOICES.get(voice) or {}
    return [v["credit"]] if v.get("attribution") else []
ALIGN_MODEL = "large-v3-turbo"  # the model the render runners already cache for local speech-to-text
# A pause after each sentence, by how it ends: questions and exclamations breathe a little longer.
_PAUSE = {"?": 0.24, "!": 0.2, ".": 0.18, "।": 0.18}
_SENTENCE = re.compile(r"(?<=[.!?।])\s+")
_CLAUSE = re.compile(r"(?<=[,;])\s+")


def sentences(line: str, clause_pause: float = 0.0) -> list[tuple[str, float]]:
    """A line as (sentence, pause after it): each sentence is voiced on its own, so a long line never runs on. With
    ``clause_pause`` a voice also breathes at commas: each clause voiced on its own, that much silence after it."""
    parts = [p.strip() for p in _SENTENCE.split(line.strip()) if p.strip()]
    out = []
    for k, p in enumerate(parts):
        clauses = [c for c in _CLAUSE.split(p) if c] if clause_pause else [p]
        out += [(c, clause_pause) for c in clauses[:-1]]
        out.append((clauses[-1], _PAUSE.get(p[-1], 0.15) if k < len(parts) - 1 else 0.0))
    return out


def trim(audio, rate: int, floor_db: float = -42.0, pad: float = 0.03):
    """Silence cut from both ends (TTS models pad every call), keeping a few milliseconds so no consonant is clipped."""
    import numpy as np
    peak = float(np.max(np.abs(audio))) if len(audio) else 0.0
    if peak <= 0:
        return audio[:0]
    loud = np.flatnonzero(np.abs(audio) > peak * 10 ** (floor_db / 20))
    keep = int(rate * pad)
    return audio[max(0, loud[0] - keep):loud[-1] + keep + 1]


def _kokoro(cache: Path, voice: dict):
    from kokoro_onnx import Kokoro
    kokoro = Kokoro(str(cache / "kokoro-v1.0.onnx"), str(cache / "voices-v1.0.bin"))
    return lambda text: kokoro.create(text, voice=voice["model"], lang=voice["code"], speed=voice["speed"])


_SYSPIN = "https://huggingface.co/SYSPIN/tts_vits_coquiai_{}/resolve/main/"
_NUKTA = "क़ख़ग़ज़ड़ढ़फ़य़"


def _syspin(cache: Path, voice: dict):
    """A SYSPIN (IISc) VITS voice: TorchScript model plus its character tokenizer (``extra.py``), CC-BY-4.0.

    The model has no speed input, so ``speed`` is applied afterwards with ffmpeg's atempo (see :func:`tts`)."""
    import unicodedata
    import urllib.request

    import numpy as np
    import torch
    folder = cache / "syspin" / voice["model"]
    folder.mkdir(parents=True, exist_ok=True)
    # extra.py is the same tokenizer in every SYSPIN repo, and some repos leave it out.
    for name, url in (("chars.txt", _SYSPIN.format(voice["model"]) + "chars.txt"),
                      ("model.pt", _SYSPIN.format(voice["model"]) + voice["file"]),
                      ("extra.py", _SYSPIN.format("HindiMale") + "extra.py")):
        if not (folder / name).is_file():
            urllib.request.urlretrieve(url, folder / f"{name}.part")
            (folder / f"{name}.part").replace(folder / name)
    sys.path.insert(0, str(folder))
    try:
        from extra import CharactersConfig, TTSTokenizer, VitsCharacters, VitsConfig
    finally:
        sys.path.pop(0)
    letters = (folder / "chars.txt").read_text(encoding="utf-8").strip("\n")
    tokenizer, _ = TTSTokenizer.init_from_config(VitsConfig(text_cleaner="multilingual_cleaners", characters=CharactersConfig(
        characters_class=VitsCharacters, pad="<PAD>", eos="<EOS>", bos="<BOS>", blank="<BLNK>", characters=letters,
        punctuations="!¡'(),-.:;¿? ", phonemes=None)))
    net = torch.jit.load(str(folder / "model.pt"))
    torch.set_num_threads(os.cpu_count() or 4)

    def say(text: str):
        text = unicodedata.normalize("NFC", text)
        for pre in _NUKTA:  # the vocabulary holds either the precomposed nukta letter or base + nukta
            dec = unicodedata.normalize("NFD", pre)
            text = text.replace(dec, pre) if pre in letters else text.replace(pre, dec)
        ids = torch.from_numpy(np.array(tokenizer.text_to_ids(text))).unsqueeze(0)
        with torch.no_grad():
            return net(ids).squeeze().cpu().numpy(), 22050
    return say


def _orpheus(cache: Path, voice: dict):
    """Orpheus TTS (an LLM that speaks in SNAC audio codes) on the GPU: prompt "<voice>: <text>" between its
    start and end tokens, sample the codes, decode them with SNAC at 24 kHz. Seeded per sentence: the same
    script always sounds the same."""
    import torch
    from snac import SNAC
    from transformers import AutoModelForCausalLM, AutoTokenizer
    tok = AutoTokenizer.from_pretrained(voice["repo"])
    # bfloat16 where the GPU has it (L4); a T4 has no bfloat16 and runs the model in float16
    dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
    model = AutoModelForCausalLM.from_pretrained(voice["repo"], torch_dtype=dtype).cuda().eval()
    snac = SNAC.from_pretrained("hubertsiuzdak/snac_24khz").cuda().eval()

    def say(text: str):
        torch.manual_seed(7)
        ids = tok(f"{voice['model']}: {text}", return_tensors="pt").input_ids
        x = torch.cat([torch.tensor([[128259]]), ids, torch.tensor([[128009, 128260]])], 1).cuda()
        with torch.inference_mode():
            y = model.generate(x, max_new_tokens=2400, do_sample=True, temperature=0.5, top_p=0.9,
                               repetition_penalty=1.1, eos_token_id=128258)
        return snac_audio(y[0, x.shape[1]:].tolist(), snac), 24000
    return say


def snac_codes(tokens: list[int]) -> tuple[list[int], list[int], list[int]]:
    """Orpheus' generated tokens as SNAC's three code layers: the audio after the last start-of-speech token, in
    frames of seven (one coarse, two middle, four fine codes)."""
    if 128257 in tokens:
        tokens = tokens[len(tokens) - tokens[::-1].index(128257):]
    codes = [t - 128266 for t in tokens if 128266 <= t <= 156937]
    codes = codes[:len(codes) // 7 * 7]
    l1, l2, l3 = [], [], []
    for i in range(0, len(codes), 7):
        s = [c % 4096 for c in codes[i:i + 7]]
        l1.append(s[0])
        l2 += [s[1], s[4]]
        l3 += [s[2], s[3], s[5], s[6]]
    return l1, l2, l3


def snac_audio(tokens: list[int], snac):
    import torch
    layers = snac_codes(tokens)
    if not layers[0]:
        return torch.zeros(1).numpy()
    with torch.inference_mode():
        codes = [torch.tensor(layer, device="cuda").unsqueeze(0) for layer in layers]
        audio = snac.decoder(snac.quantizer.from_codes(codes))[0, 0].float().cpu().numpy()
    return audio[2048:]  # the decoder's warm-up


def tts(job: dict) -> dict:
    import numpy as np
    import soundfile as sf

    name = job["voice"]
    if VOICES[name]["engine"] == "orpheus":  # a GPU voice: Kokoro's on a machine without one
        try:
            import torch
            if not torch.cuda.is_available():
                raise ImportError("no CUDA")
            import snac  # noqa: F401
        except ImportError:
            name = VOICES[name]["cpu"]
    voice = VOICES[name]
    say = {"kokoro": _kokoro, "syspin": _syspin, "orpheus": _orpheus}[voice["engine"]](Path(job["cache"]), voice)
    out = Path(job["out_dir"])
    out.mkdir(parents=True, exist_ok=True)
    durations = []
    for i, line in enumerate(job["lines"]):
        pieces, rate = [], 24000
        for text, pause in sentences(line, voice.get("clause_pause", 0.0)):
            audio, rate = say(text)
            pieces += [trim(np.asarray(audio, dtype="float32"), rate), np.zeros(int(rate * pause), dtype="float32")]
        path = out / f"line{i:02d}.wav"
        sf.write(path, np.concatenate(pieces), rate)
        if voice["engine"] == "syspin" and voice["speed"] != 1:
            sped = path.with_suffix(".tempo.wav")
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(path), "-af", f"atempo={voice['speed']}",
                            str(sped)], check=True, stdin=subprocess.DEVNULL,
                           **background_subprocess_kwargs(low_priority=True))
            sped.replace(path)
        durations.append(sf.info(str(path)).duration)
    spoken = time.time()
    heard = _heard(out, len(job["lines"]), job["lines"], voice["lang"])
    return {"durations": durations, "heard": heard, "align_seconds": round(time.time() - spoken, 1), "voice": name}


def _heard(out: Path, count: int, lines: list[str], lang: str) -> list | None:
    """Whisper's word timestamps on our own voice, per line, as [text, start, end]; None when Whisper is missing.

    The text is known exactly, so these are used only for timing (app.motion.audio.align maps them onto the script)."""
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        return None
    # One call per line, prompted with that line. Joining lines into one or a few calls was 2-3x faster but lost
    # whole lines (an English line anchored 0%, Hindi lines ~25% fewer words), so it is not worth the ~40 s.
    model = WhisperModel(ALIGN_MODEL, device="cpu", compute_type="int8", cpu_threads=os.cpu_count() or 4)
    heard = []
    for i in range(count):
        segments, _ = model.transcribe(str(out / f"line{i:02d}.wav"), language=lang, word_timestamps=True,
                                       beam_size=1, initial_prompt=lines[i], condition_on_previous_text=False,
                                       vad_filter=False)
        heard.append([[w.word.strip(), round(w.start, 3), round(w.end, 3)] for s in segments for w in s.words])
    return heard


if __name__ == "__main__":
    kind, job_path = sys.argv[1], Path(sys.argv[2])
    if kind != "tts":
        raise SystemExit(f"unknown step {kind!r}")
    job = json.loads(job_path.read_text(encoding="utf-8"))
    job_path.with_suffix(".out.json").write_text(json.dumps(tts(job)), encoding="utf-8")
