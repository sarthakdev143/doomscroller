"""The two heavy steps, run in the motion venv (``MOTION_PYTHON``): Kokoro voice and headless-Chromium frames.

Kept apart from ``app.*`` on purpose: kokoro-onnx and Playwright live in their own venv, so this file imports
only the stdlib-only ``app.winproc``, never ``app.config``. ``python -m app.motion.worker tts|frames job.json``.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from app.winproc import background_subprocess_kwargs  # stdlib-only, safe in the motion venv

# Chosen by the bake-off (docs/saas/motion-audio.md): every voice here is free for commercial use and runs at least
# twice real time on a 4-core runner. ``speed`` > 1 is the Shorts pace. ``credit`` goes in the video description.
_KOKORO = "Voice: Kokoro-82M (hexgrad), Apache-2.0"
_SYSPIN_CREDIT = "Voice: SYSPIN, SPIRE Lab, IISc Bengaluru (CC BY 4.0)"
VOICES = {
    "af_heart": {"engine": "kokoro", "model": "af_heart", "code": "en-us", "lang": "en", "speed": 1.1,
                 "label": "Heart: US female, warm", "credit": _KOKORO},
    "af_bella": {"engine": "kokoro", "model": "af_bella", "code": "en-us", "lang": "en", "speed": 1.12,
                 "label": "Bella: US female, energetic", "credit": _KOKORO},
    "am_fenrir": {"engine": "kokoro", "model": "am_fenrir", "code": "en-us", "lang": "en", "speed": 1.12,
                  "label": "Fenrir: US male, energetic", "credit": _KOKORO},
    "am_michael": {"engine": "kokoro", "model": "am_michael", "code": "en-us", "lang": "en", "speed": 1.06,
                   "label": "Michael: US male, calm", "credit": _KOKORO},
    "bm_george": {"engine": "kokoro", "model": "bm_george", "code": "en-gb", "lang": "en", "speed": 1.06,
                  "label": "George: British male, calm", "credit": _KOKORO},
    "hm_omega": {"engine": "kokoro", "model": "hm_omega", "code": "hi", "lang": "hi", "speed": 1.1,
                 "label": "Omega: Hindi male", "credit": _KOKORO},
    "hf_alpha": {"engine": "kokoro", "model": "hf_alpha", "code": "hi", "lang": "hi", "speed": 1.1,
                 "label": "Alpha: Hindi female", "credit": _KOKORO},
    "mr_male": {"engine": "syspin", "model": "MarathiMale", "file": "mr_male_vits_30hrs.pt", "lang": "mr",
                "speed": 1.08, "label": "Marathi male", "credit": _SYSPIN_CREDIT},
    "mr_female": {"engine": "syspin", "model": "MarathiFemale", "file": "mr_female_vits_30hrs.pt", "lang": "mr",
                  "speed": 1.08, "label": "Marathi female", "credit": _SYSPIN_CREDIT},
}
DEFAULT_VOICE = {"en": "af_heart", "hi": "hm_omega", "mr": "mr_male"}
ALIGN_MODEL = "large-v3-turbo"  # the model the render runners already cache for local speech-to-text
# A pause after each sentence, by how it ends: questions and exclamations breathe a little longer.
_PAUSE = {"?": 0.24, "!": 0.2, ".": 0.18, "।": 0.18}
_SENTENCE = re.compile(r"(?<=[.!?।])\s+")


def sentences(line: str) -> list[tuple[str, float]]:
    """A line as (sentence, pause after it): each sentence is voiced on its own, so a long line never runs on."""
    parts = [p.strip() for p in _SENTENCE.split(line.strip()) if p.strip()]
    return [(p, _PAUSE.get(p[-1], 0.15) if k < len(parts) - 1 else 0.0) for k, p in enumerate(parts)]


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


def tts(job: dict) -> dict:
    import numpy as np
    import soundfile as sf

    voice = VOICES[job["voice"]]
    say = (_kokoro if voice["engine"] == "kokoro" else _syspin)(Path(job["cache"]), voice)
    out = Path(job["out_dir"])
    out.mkdir(parents=True, exist_ok=True)
    durations = []
    for i, line in enumerate(job["lines"]):
        pieces, rate = [], 24000
        for text, pause in sentences(line):
            audio, rate = say(text)
            pieces += [trim(np.asarray(audio, dtype="float32"), rate), np.zeros(int(rate * pause), dtype="float32")]
        path = out / f"line{i:02d}.wav"
        sf.write(path, np.concatenate(pieces), rate)
        if voice["engine"] != "kokoro" and voice["speed"] != 1:
            sped = path.with_suffix(".tempo.wav")
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(path), "-af", f"atempo={voice['speed']}",
                            str(sped)], check=True, stdin=subprocess.DEVNULL,
                           **background_subprocess_kwargs(low_priority=True))
            sped.replace(path)
        durations.append(sf.info(str(path)).duration)
    spoken = time.time()
    heard = _heard(out, len(job["lines"]), job["lines"], voice["lang"])
    return {"durations": durations, "heard": heard, "align_seconds": round(time.time() - spoken, 1)}


def _heard(out: Path, count: int, lines: list[str], lang: str) -> list | None:
    """Whisper's word timestamps on our own voice, per line, as [text, start, end]; None when Whisper is missing.

    The text is known exactly, so these are used only for timing (app.motion.audio.align maps them onto the script)."""
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        return None
    import numpy as np
    import soundfile as sf
    # Lines are joined (0.6 s of silence between) into groups of up to ~25 s: Whisper pads every call to a 30 s
    # window, so one call per line costs about three times as much. Each group is prompted with its own lines (the
    # prompt keeps Whisper on our words; one prompt for the whole video lost ~25% of the Hindi anchors).
    gap, window = 0.6, 25.0
    rate = sf.info(str(out / "line00.wav")).samplerate
    sounds = [sf.read(str(out / f"line{i:02d}.wav"), dtype="float32")[0] for i in range(count)]
    groups: list[list[int]] = []
    for i, sound in enumerate(sounds):
        size = sum(len(sounds[k]) / rate + gap for k in groups[-1]) if groups else window
        if size + len(sound) / rate > window:
            groups.append([i])
        else:
            groups[-1].append(i)
    model = WhisperModel(ALIGN_MODEL, device="cpu", compute_type="int8", cpu_threads=os.cpu_count() or 4)
    heard: list[list] = [[] for _ in range(count)]
    path = out / "group.wav"
    for group in groups:
        starts, joined = {}, []
        for i in group:
            starts[i] = sum(len(a) for a in joined) / rate
            joined += [sounds[i], np.zeros(int(rate * gap), "float32")]
        sf.write(path, np.concatenate(joined), rate)
        segments, _ = model.transcribe(str(path), language=lang, word_timestamps=True, beam_size=1,
                                       initial_prompt=" ".join(lines[i] for i in group),
                                       condition_on_previous_text=False, vad_filter=False)
        for w in (w for s in segments for w in s.words):
            i = max((k for k in group if starts[k] <= (w.start + w.end) / 2 + 1e-6), default=group[0])
            heard[i].append([w.word.strip(), round(w.start - starts[i], 3), round(w.end - starts[i], 3)])
    path.unlink(missing_ok=True)
    return heard


# WebGL on SwiftShader (no GPU on runners); the page compositor on the CPU, which roughly halves screenshot time.
_ARGS = ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist", "--disable-gpu-compositing",
         "--allow-file-access-from-files", "--force-color-profile=srgb", "--font-render-hinting=none"]


async def _chunk(browser, job: dict, frames: range, out: Path) -> None:
    page = await browser.new_page(viewport={"width": 1080, "height": 1920}, device_scale_factor=1)
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    await page.goto(Path(job["html"]).as_uri())
    await page.evaluate("d => window.init(d)", job["data"])
    await page.evaluate("window.seek(0)")
    if errors:  # a template bug must fail the render, not ship blank frames
        raise RuntimeError(f"template error: {errors[0]}")
    fps = job["fps"]
    enc = subprocess.Popen(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "image2pipe", "-framerate", str(fps), "-c:v", "mjpeg",
         "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", "15", "-pix_fmt", "yuv420p", str(out)],
        stdin=subprocess.PIPE, stderr=open(out.with_suffix(".log"), "wb"), **background_subprocess_kwargs(low_priority=True))
    for f in frames:
        await page.evaluate(f"window.seek({f / fps:.5f})")
        enc.stdin.write(await page.screenshot(type="jpeg", quality=93))
    enc.stdin.close()
    if enc.wait() != 0:
        raise RuntimeError(f"ffmpeg failed on {out.name}")
    await page.close()


async def _frames(job: dict) -> dict:
    from playwright.async_api import async_playwright

    total = int(round(job["duration"] * job["fps"]))
    workers = max(1, int(job.get("workers") or os.cpu_count() or 2))
    step = -(-total // workers)
    out = Path(job["out_mp4"]).resolve()  # the concat list resolves relative paths against its own folder
    parts = [out.with_name(f"{out.stem}.part{i}.mp4") for i in range(workers)]
    started = time.time()
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(args=_ARGS)
        await asyncio.gather(*(_chunk(browser, job, range(i * step, min(total, (i + 1) * step)), parts[i])
                               for i in range(workers) if i * step < total))
        await browser.close()
    listing = out.with_suffix(".txt")
    listing.write_text("".join(f"file '{p.as_posix()}'\n" for p in parts if p.exists()), encoding="utf-8")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(listing),
                    "-c", "copy", str(out)], check=True, stdin=subprocess.DEVNULL,
                   **background_subprocess_kwargs(low_priority=True))
    for p in parts:
        p.unlink(missing_ok=True)
    listing.unlink(missing_ok=True)
    return {"frames": total, "seconds": round(time.time() - started, 1), "workers": workers}


if __name__ == "__main__":
    kind, job_path = sys.argv[1], Path(sys.argv[2])
    job = json.loads(job_path.read_text(encoding="utf-8"))
    result = tts(job) if kind == "tts" else asyncio.run(_frames(job))
    job_path.with_suffix(".out.json").write_text(json.dumps(result), encoding="utf-8")
