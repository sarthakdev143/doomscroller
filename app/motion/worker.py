"""The two heavy steps, run in the motion venv (``MOTION_PYTHON``): Kokoro voice and headless-Chromium frames.

Kept apart from ``app.*`` on purpose: kokoro-onnx and Playwright live in their own venv, so this file imports
only the stdlib-only ``app.winproc``, never ``app.config``. ``python -m app.motion.worker tts|frames job.json``.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from app.winproc import background_subprocess_kwargs  # stdlib-only, safe in the motion venv

# Kokoro voices per language (its phonemizer code, then the voices a customer may pick, the default first, each with
# its label). af_heart is the only grade-A English voice; Hindi has four grade-C voices (VOICES.md). The SaaS offers
# exactly these languages and voices for "Prompt to video" (saas.jobs.service).
VOICES = {
    "en": ("en-us", {"af_heart": "Heart · warm female", "am_michael": "Michael · calm male",
                     "af_bella": "Bella · bright female"}),
    "hi": ("hi", {"hm_omega": "Omega · male", "hf_alpha": "Alpha · female"}),
}


def tts(job: dict) -> dict:
    import soundfile as sf
    from kokoro_onnx import Kokoro

    cache = Path(job["cache"])
    kokoro = Kokoro(str(cache / "kokoro-v1.0.onnx"), str(cache / "voices-v1.0.bin"))
    lang, voices = VOICES[job["lang"]]
    voice = job.get("voice") if job.get("voice") in voices else next(iter(voices))
    out = Path(job["out_dir"])
    out.mkdir(parents=True, exist_ok=True)
    durations = []
    for i, line in enumerate(job["lines"]):
        audio, rate = kokoro.create(line, voice=voice, lang=lang, speed=float(job.get("speed", 1.08)))
        sf.write(out / f"line{i:02d}.wav", audio, rate)
        durations.append(len(audio) / rate)
    return {"durations": durations}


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
