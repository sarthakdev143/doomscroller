"""Stills for the cinematic Shorts (docs/saas/motion-ai.md): one generated picture per shot, from free image APIs,
spread through app/balance.py.

Pools: ``img`` holds the providers (a video draws all its shots from one provider while it answers, so the style stays
the same from shot to shot; videos spread over providers), and ``img:<provider>`` holds that provider's keys.

    cloudflare    Workers AI FLUX.1 [schnell]  CLOUDFLARE_AI_API_KEY + CLIP_AI_CLOUDFLARE_ACCOUNT_ID (10,000 Neurons/day)
    gemini        Gemini image model           GEMINI_API_KEY (only where the account's free tier includes it)
    huggingface   HF Inference FLUX.1 [schnell] HF_TOKEN (the free monthly credit)
    pollinations  FLUX on Pollinations         POLLINATIONS_API_KEY, or anonymous where that is still served

Every picture passes :func:`usable` (not blank, not a provider's black "blocked" frame, not a flat smear) or is asked
for again with the next seed, then from the next provider.

    python -m app.motion.images --probe OUT_DIR     # one test picture per configured provider, and what each said
"""
from __future__ import annotations

import base64
import io
import json
import logging
import os
import re
import time
import urllib.parse
from pathlib import Path
from typing import Callable, Optional

from app import apikeys, balance
from app.config import settings

log = logging.getLogger(__name__)

W, H = 1080, 1920  # every still leaves here at the video's size, 9:16
_TIMEOUT = 120
# Pollinations' anonymous tier: one picture per IP every 45 s, refused (402/429) with the wait named.
_SHORT_WAIT, _BUSY_TRIES = 60.0, 12


class Refused(Exception):
    def __init__(self, status: int, detail: str = "", wait: float = 0.0):
        super().__init__(f"HTTP {status} {detail[:160]}")
        self.status, self.wait = status, wait


def _http():
    import httpx
    return httpx.Client(timeout=_TIMEOUT, follow_redirects=True)


def _check(r) -> None:
    if r.status_code >= 400:
        named = re.search(r"[Rr]etry after (\d+)\s*s", r.text)
        wait = (float(r.headers["retry-after"]) if str(r.headers.get("retry-after") or "").isdigit()
                else float(named.group(1)) if named else 0.0)
        raise Refused(r.status_code, r.text, wait)


def _cloudflare(prompt: str, seed: int, key: str) -> bytes:
    account = str(getattr(settings, "clip_ai_cloudflare_account_id", "") or "").strip().lower()
    with _http() as c:
        r = c.post(f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/@cf/black-forest-labs/flux-1-schnell",
                   headers={"Authorization": f"Bearer {key}"}, json={"prompt": prompt[:2000], "steps": 6, "seed": seed})
    _check(r)
    return base64.b64decode(r.json()["result"]["image"])


def _gemini(prompt: str, seed: int, key: str) -> bytes:
    body = {"contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseModalities": ["IMAGE"], "seed": seed, "imageConfig": {"aspectRatio": "9:16"}}}
    with _http() as c:
        r = c.post("https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash-image:generateContent",
                   headers={"x-goog-api-key": key}, json=body)
    _check(r)
    for part in r.json()["candidates"][0]["content"]["parts"]:
        if "inlineData" in part:
            return base64.b64decode(part["inlineData"]["data"])
    raise Refused(422, "no image in the reply")


def _huggingface(prompt: str, seed: int, key: str) -> bytes:
    with _http() as c:
        r = c.post("https://router.huggingface.co/hf-inference/models/black-forest-labs/FLUX.1-schnell",
                   headers={"Authorization": f"Bearer {key}"},
                   json={"inputs": prompt, "parameters": {"width": 768, "height": 1344, "seed": seed,
                                                          "num_inference_steps": 4}})
    _check(r)
    return r.content


_anon_last = [0.0]


def _pollinations(prompt: str, seed: int, key: str) -> bytes:
    if not key:  # the anonymous tier serves one picture per IP every 45 s: pace to it rather than be refused
        time.sleep(max(0.0, _anon_last[0] + 46 - time.time()))
        _anon_last[0] = time.time()
    query = {"width": 1080, "height": 1920, "seed": seed, "model": "flux", "nologo": "true", "private": "true"}
    base = "https://gen.pollinations.ai/image/" if key else "https://image.pollinations.ai/prompt/"
    with _http() as c:
        r = c.get(base + urllib.parse.quote(prompt[:1500], safe=""), params=query,
                  headers={"Authorization": f"Bearer {key}"} if key else {})
    _check(r)
    if not r.headers.get("content-type", "").startswith("image/"):
        raise Refused(422, f"not an image: {r.headers.get('content-type')}")
    return r.content


LOCAL_MODEL = "Lykon/dreamshaper-xl-lightning"  # SDXL fine-tune, CreativeML Open RAIL++-M (commercial use allowed)
LOCAL_NEGATIVE = "text, letters, watermark, logo, nude, naked, gore, deformed, extra limbs, extra fingers, blurry, lowres"
_local_pipe = None


def _local(prompt: str, seed: int, key: str) -> bytes:
    """SDXL on this machine's CPU (a GitHub runner: ~5 min a still at 576x1024, 6 steps). Quota-free and no third
    party, so the workflow fans the stills of one video out over parallel jobs (``--draw``)."""
    global _local_pipe
    import torch
    from diffusers import AutoPipelineForText2Image, DPMSolverMultistepScheduler

    if _local_pipe is None:
        _local_pipe = AutoPipelineForText2Image.from_pretrained(LOCAL_MODEL, torch_dtype=torch.float32)
        _local_pipe.scheduler = DPMSolverMultistepScheduler.from_config(
            _local_pipe.scheduler.config, algorithm_type="sde-dpmsolver++", use_karras_sigmas=True)
    img = _local_pipe(prompt, negative_prompt=LOCAL_NEGATIVE, num_inference_steps=6, guidance_scale=2.0, width=576,
                      height=1024, generator=torch.Generator().manual_seed(seed)).images[0]
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


# name -> (key setting, call, keyless allowed). "local" is switched on by MOTION_LOCAL_IMAGES=1 (not a secret).
PROVIDERS: dict[str, tuple[str, Callable[[str, int, str], bytes], bool]] = {
    "cloudflare": ("CLOUDFLARE_AI_API_KEY", _cloudflare, False),
    "gemini": ("GEMINI_API_KEY", _gemini, False),
    "huggingface": ("HF_TOKEN", _huggingface, False),
    "pollinations": ("POLLINATIONS_API_KEY", _pollinations, True),
    "local": ("MOTION_LOCAL_IMAGES", _local, False),
}


def _keys(name: str) -> list[str]:
    env, _, keyless = PROVIDERS[name]
    if name == "local":
        return ["1"] if os.environ.get(env) == "1" else []
    keys = apikeys.parse(os.environ.get(env) or getattr(settings, env.lower(), ""))
    if name == "cloudflare" and not str(getattr(settings, "clip_ai_cloudflare_account_id", "") or "").strip():
        return []
    return keys or ([""] if keyless else [])


def available() -> list[str]:
    """Configured providers, in the order this video should try them: this machine's own model when it has one (no
    quota to share), then the APIs least used first, resting ones last."""
    names = [n for n in PROVIDERS if _keys(n)]
    ranked = sorted(balance.order("img", names), key=lambda n: balance.wait(f"img:{n}", _keys(n)) > 0) if names else []
    return sorted(ranked, key=lambda n: n != "local")


def to_frame(data: bytes) -> "Image.Image":
    """Any generated picture as a 1080x1920 RGB still: scaled to cover, centre-cropped (a square loses its sides)."""
    from PIL import Image

    img = Image.open(io.BytesIO(data)).convert("RGB")
    scale = max(W / img.width, H / img.height)
    img = img.resize((round(img.width * scale), round(img.height * scale)), Image.LANCZOS)
    left, top = (img.width - W) // 2, (img.height - H) // 2
    return img.crop((left, top, left + W, top + H))


def usable(img) -> Optional[str]:
    """Why this still must be generated again, or None. Blank or one colour, a provider's black "blocked" frame, or
    so smooth there is nothing in it (a failed generation)."""
    import numpy as np

    g = np.asarray(img.convert("L").resize((108, 192)), dtype=np.float32) / 255
    if g.std() < 0.05:
        return "blank"
    if (g < 0.04).mean() > 0.85:
        return "blocked"
    edges = np.abs(np.diff(g, axis=0)).mean() + np.abs(np.diff(g, axis=1)).mean()
    if edges < 0.012:
        return "no detail"
    return None


def generate(prompt: str, seed: int, out: Path, providers: list[str], tries: int = 3) -> Optional[str]:
    """The still for one shot at ``out`` (JPEG, 1080x1920). Tries ``providers`` in order (the caller keeps the one that
    answered first for the rest of the video), each with up to ``tries`` seeds. -> the provider used, or None."""
    for name in providers:
        _, call, _ = PROVIDERS[name]
        pool = f"img:{name}"
        attempt, busy = 0, 0
        while attempt < tries:
            keys = balance.order(pool, _keys(name))
            if not keys or balance.wait(pool, keys) > 0:
                break
            key = keys[0]
            try:
                img = to_frame(call(prompt, seed + attempt * 7919, key))
            except Refused as exc:
                log.warning("%s (%s): %s", name, apikeys.label(key, ",".join(_keys(name))), exc)
                if exc.status in (402, 429, 503) and 0 < exc.wait <= _SHORT_WAIT and busy < _BUSY_TRIES:
                    busy += 1  # a shared free endpoint that names a short wait: wait it out, it is not a refusal
                    time.sleep(exc.wait + 1)
                    continue
                balance.penalize(pool, key, exc.status, exc.wait)
                if exc.status in (401, 402, 403, 404, 429, 503):
                    break
                attempt += 1
                continue
            except Exception as exc:  # a timeout or an undecodable body: the next seed, then the next provider
                log.warning("%s: %s", name, type(exc).__name__)
                attempt += 1
                time.sleep(2)
                continue
            why = usable(img)
            if why:
                log.warning("%s gave an unusable still (%s), asking again", name, why)
                attempt += 1
                continue
            img.save(out, quality=93)
            balance.record(pool, key)
            balance.record("img", name)
            return name
    return None


def probe(out_dir: Path) -> dict:
    """One picture per configured provider: which answer, how fast, and what the others said."""
    out_dir.mkdir(parents=True, exist_ok=True)
    report = {}
    for name in PROVIDERS:
        if not _keys(name):
            report[name] = {"ok": False, "why": f"{PROVIDERS[name][0]} not set"}
            continue
        started = time.time()
        got = generate("3D animated film still, Pixar style, a blue whale swimming beside a tiny diver, cinematic "
                       "lighting, shallow depth of field, vertical 9:16", 42, out_dir / f"{name}.jpg", [name], tries=1)
        report[name] = {"ok": got == name, "why": "" if got else "refused or unusable (see the log)",
                        "seconds": round(time.time() - started, 1)}
    (out_dir / "probe.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    return report


if __name__ == "__main__":
    import sys

    logging.basicConfig(level=logging.INFO)
    if len(sys.argv) == 3 and sys.argv[1] == "--probe":
        print(json.dumps(probe(Path(sys.argv[2])), indent=1))
    else:
        raise SystemExit(__doc__)
