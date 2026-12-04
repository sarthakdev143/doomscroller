"""Pictures for the cinematic Shorts (docs/saas/motion-ai.md): background plates, character action sheets and insert
shots, from free image APIs, spread through app/balance.py.

Pools: ``img`` holds the providers (a video draws all its pictures from one provider while it answers, so the style
stays the same; videos spread over providers), and ``img:<provider>`` holds that provider's keys, with soft caps
(:data:`app.balance.DEFAULT_CAPS`) well under each free tier.

    cloudflare    Workers AI FLUX.2 [klein] 4B (reference images; FLUX.1 [schnell] if klein is refused)
                  CLOUDFLARE_AI_API_KEY + CLIP_AI_CLOUDFLARE_ACCOUNT_ID; 10,000 Neurons a day per account, shared
                  with the text routes; a 720x1280 picture is ~97 Neurons (26.05 an output tile, 5.37 an input tile)
    gemini        Gemini image model, GEMINI_API_KEY (only where the account's free tier includes it)
    huggingface   HF Inference FLUX.1 [schnell], HF_TOKEN
    pollinations  Pollinations FLUX, POLLINATIONS_API_KEY only (the keyless tier stamps a logo: never used)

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

W, H = 1080, 1920  # a full-frame picture leaves here at the video's size, 9:16
FRAME, SHEET = (720, 1280), (1024, 1024)  # what is asked for: a 9:16 plate or insert, a square 2x2 action sheet
_TIMEOUT = 150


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


def _small_png(data: bytes) -> bytes:
    """A reference image as Cloudflare takes it: a PNG inside 512x512."""
    from PIL import Image

    img = Image.open(io.BytesIO(data)).convert("RGB")
    img.thumbnail((512, 512))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _cloudflare(prompt: str, seed: int, key: str, size: tuple[int, int], ref: Optional[bytes]) -> bytes:
    account = str(getattr(settings, "clip_ai_cloudflare_account_id", "") or "").strip().lower()
    base = f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/@cf/black-forest-labs"
    fields = {"prompt": (None, prompt[:2000]), "width": (None, str(size[0])), "height": (None, str(size[1])),
              "seed": (None, str(seed))}
    if ref:
        fields["input_image_0"] = ("ref.png", _small_png(ref), "image/png")
    with _http() as c:
        r = c.post(f"{base}/flux-2-klein-4b", headers={"Authorization": f"Bearer {key}"}, files=fields)
        if r.status_code in (400, 404, 422):  # klein not offered on this account: FLUX.1, square, no reference
            log.warning("cloudflare klein refused (HTTP %s), using FLUX.1 schnell", r.status_code)
            r = c.post(f"{base}/flux-1-schnell", headers={"Authorization": f"Bearer {key}"},
                       json={"prompt": prompt[:2000], "steps": 6, "seed": seed})
    _check(r)
    return base64.b64decode(r.json()["result"]["image"])


def _gemini(prompt: str, seed: int, key: str, size: tuple[int, int], ref: Optional[bytes]) -> bytes:
    parts = [{"text": prompt}]
    if ref:
        parts.insert(0, {"inlineData": {"mimeType": "image/png", "data": base64.b64encode(_small_png(ref)).decode()}})
    body = {"contents": [{"parts": parts}], "generationConfig": {
        "responseModalities": ["IMAGE"], "seed": seed,
        "imageConfig": {"aspectRatio": "9:16" if size[1] > size[0] else "1:1"}}}
    with _http() as c:
        r = c.post("https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash-image:generateContent",
                   headers={"x-goog-api-key": key}, json=body)
    _check(r)
    for part in r.json()["candidates"][0]["content"]["parts"]:
        if "inlineData" in part:
            return base64.b64decode(part["inlineData"]["data"])
    raise Refused(422, "no image in the reply")


def _huggingface(prompt: str, seed: int, key: str, size: tuple[int, int], ref: Optional[bytes]) -> bytes:
    with _http() as c:
        r = c.post("https://router.huggingface.co/hf-inference/models/black-forest-labs/FLUX.1-schnell",
                   headers={"Authorization": f"Bearer {key}"},
                   json={"inputs": prompt, "parameters": {"width": size[0], "height": size[1], "seed": seed,
                                                          "num_inference_steps": 4}})
    _check(r)
    return r.content


def _pollinations(prompt: str, seed: int, key: str, size: tuple[int, int], ref: Optional[bytes]) -> bytes:
    with _http() as c:
        r = c.get("https://gen.pollinations.ai/image/" + urllib.parse.quote(prompt[:1500], safe=""),
                  params={"width": size[0], "height": size[1], "seed": seed, "model": "flux", "nologo": "true",
                          "private": "true"}, headers={"Authorization": f"Bearer {key}"})
    _check(r)
    if not r.headers.get("content-type", "").startswith("image/"):
        raise Refused(422, f"not an image: {r.headers.get('content-type')}")
    return r.content


# name -> (key setting, call). Every provider needs its key: no keyless tier is used.
PROVIDERS: dict[str, tuple[str, Callable[..., bytes]]] = {
    "cloudflare": ("CLOUDFLARE_AI_API_KEY", _cloudflare),
    "gemini": ("GEMINI_API_KEY", _gemini),
    "huggingface": ("HF_TOKEN", _huggingface),
    "pollinations": ("POLLINATIONS_API_KEY", _pollinations),
}


def _keys(name: str) -> list[str]:
    env = PROVIDERS[name][0]
    if name == "cloudflare" and not str(getattr(settings, "clip_ai_cloudflare_account_id", "") or "").strip():
        return []
    return apikeys.parse(os.environ.get(env) or getattr(settings, env.lower(), ""))


def available() -> list[str]:
    """Configured providers, in the order this video should try them: least used first, resting or capped ones last."""
    names = [n for n in PROVIDERS if _keys(n)]
    return sorted(balance.order("img", names), key=lambda n: balance.wait(f"img:{n}", _keys(n)) > 0) if names else []


def to_frame(data: bytes) -> "Image.Image":
    """A generated picture as a 1080x1920 RGB still: scaled to cover, centre-cropped (a square loses its sides)."""
    from PIL import Image

    img = Image.open(io.BytesIO(data)).convert("RGB")
    scale = max(W / img.width, H / img.height)
    img = img.resize((round(img.width * scale), round(img.height * scale)), Image.LANCZOS)
    left, top = (img.width - W) // 2, (img.height - H) // 2
    return img.crop((left, top, left + W, top + H))


def usable(img) -> Optional[str]:
    """Why this picture must be generated again, or None. Blank or one colour, a provider's black "blocked" frame, or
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


def generate(prompt: str, seed: int, out: Path, providers: list[str], tries: int = 3, size: tuple[int, int] = FRAME,
             ref: Optional[bytes] = None) -> Optional[str]:
    """One picture at ``out``: a full frame (1080x1920 JPEG) for a 9:16 ``size``, else as drawn (PNG, an action
    sheet). Tries ``providers`` in order, each with up to ``tries`` seeds; ``ref`` is a reference picture (the
    character) for the providers that take one. -> the provider used, or None."""
    from PIL import Image

    for name in providers:
        call = PROVIDERS[name][1]
        pool = f"img:{name}"
        for attempt in range(tries):
            keys = balance.order(pool, _keys(name))
            if not keys or balance.wait(pool, keys) > 0:
                break
            key = keys[0]
            try:
                data = call(prompt, seed + attempt * 7919, key, size, ref)
                img = to_frame(data) if size[1] > size[0] else Image.open(io.BytesIO(data)).convert("RGB")
            except Refused as exc:
                log.warning("%s (%s): %s", name, apikeys.label(key, ",".join(_keys(name))), exc)
                balance.penalize(pool, key, exc.status, exc.wait)
                if exc.status in (401, 402, 403, 404, 429, 503):
                    break
                continue
            except Exception as exc:  # a timeout or an undecodable body: the next seed, then the next provider
                log.warning("%s: %s", name, type(exc).__name__)
                time.sleep(2)
                continue
            why = usable(img)
            if why:
                log.warning("%s gave an unusable picture (%s), asking again", name, why)
                continue
            img.save(out, **({"quality": 93} if out.suffix == ".jpg" else {}))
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
        got = generate("3D animated film still, semi-realistic Pixar-like style, a blue whale gliding past a small "
                       "scuba diver in a yellow wetsuit, sunlit blue ocean, cinematic lighting, fully clothed, no text",
                       42, out_dir / f"{name}.jpg", [name], tries=1)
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
