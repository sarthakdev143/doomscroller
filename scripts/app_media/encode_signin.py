"""Encode the sign-in pages' moving background from landing D's film (saas/web/static/media/d, read only).

The sign-in pages used to show one still of the film. This turns a stretch of the same film into a short muted
loop: the camera sways along the strip of tiles, forward and back on a cosine, so the loop has no seam and no
dissolve. It starts and ends on frame 49, the frame the stills desk-s1.jpg / phone-s1.jpg were taken from, so the
still (the page's first paint) and the video's first frame are the same picture and the swap is invisible.

Between the film's 24 fps frames the motion is filled in with ffmpeg's motion-compensated interpolation, because
the sway runs at about a third of the film's speed and repeated frames would stutter.

    python scripts/app_media/encode_signin.py            # writes saas/web/static/media/app/signin-{desk,phone}.mp4

Needs ffmpeg on PATH and Pillow. Writes nothing into media/d (its files are the landing's; tests check them).
"""
from __future__ import annotations

import argparse
import io
import json
import math
import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
FILM = ROOT / "saas" / "web" / "static" / "media" / "d"
OUT = ROOT / "saas" / "web" / "static" / "media" / "app"

LO, MID, HI = 14, 49, 84  # the sway's ends and its middle (the stills' frame)
HALF_S = 12.0  # one pass, end to end; the loop is two passes
FPS = 30
SUB = 6  # interpolated frames per film frame
CAMS = {
    # name: (film camera, output width, output height, crf)
    "desk": ("desk", 1280, 720, 30),
    "phone": ("phone", 540, 960, 31),
}


def frames(cam: dict, packs: list[bytes], order: list[int], out: Path) -> None:
    for i, f in enumerate(order):
        pack, off, length = cam["frames"][f - 1]
        Image.open(io.BytesIO(packs[pack][off:off + length])).convert("RGB").save(out / f"{i:04d}.png")


def ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], check=True,
                   stdin=subprocess.DEVNULL)


def one_pass(src: Path, dst: Path, count: int, w: int, h: int) -> None:
    """count film frames -> HALF_S seconds, eased in and out (position follows (1 - cos)/2), at FPS, lossless-ish."""
    n = (count - 1) * SUB  # the last interpolated frame's index
    # frame k of the interpolated stream sits at u = k / n of the way; it is shown at t = HALF_S * acos(1 - 2u) / pi
    pts = f"({HALF_S}*acos(1-2*min(N/{n}\\,1))/PI)/TB"
    ffmpeg("-framerate", "24", "-i", str(src / "%04d.png"),
           "-vf", f"minterpolate=fps={24 * SUB}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1,"
                  f"setpts='{pts}',fps={FPS},scale={w}:{h}:flags=lanczos,format=yuv420p",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "8", "-an", str(dst))


def encode(name: str, work: Path) -> Path:
    film = json.loads((FILM / "film.json").read_text(encoding="utf-8"))
    cam_name, w, h, crf = CAMS[name]
    cam = film["cams"][cam_name]
    packs = [(FILM / p["file"]).read_bytes() for p in cam["packs"]]
    fwd, back = work / f"{name}-fwd", work / f"{name}-back"
    fwd.mkdir()
    back.mkdir()
    order = list(range(LO, HI + 1))
    frames(cam, packs, order, fwd)
    frames(cam, packs, order[::-1], back)
    a, b = work / f"{name}-a.mkv", work / f"{name}-b.mkv"
    one_pass(fwd, a, len(order), w, h)
    one_pass(back, b, len(order), w, h)
    half = round(HALF_S * FPS)
    mid = half // 2  # frame MID sits half way through the forward pass
    out = OUT / f"signin-{name}.mp4"
    # MID -> HI, HI -> LO, LO -> MID: one full sway that starts and ends on the stills' frame.
    ffmpeg("-i", str(a), "-i", str(b), "-filter_complex",
           f"[0:v]trim=start_frame={mid}:end_frame={half},setpts=PTS-STARTPTS[x];"
           f"[1:v]trim=start_frame=1:end_frame={half},setpts=PTS-STARTPTS[y];"
           f"[0:v]trim=start_frame=1:end_frame={mid},setpts=PTS-STARTPTS[z];"
           f"[x][y][z]concat=n=3:v=1:a=0,fps={FPS},format=yuv420p[v]",
           "-map", "[v]", "-c:v", "libx264", "-preset", "slow", "-crf", str(crf), "-profile:v", "high",
           "-tune", "film", "-g", str(FPS * 4), "-movflags", "+faststart", "-an", str(out))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=list(CAMS))
    args = ap.parse_args()
    if not shutil.which("ffmpeg"):
        raise SystemExit("ffmpeg is not on PATH")
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="signin-film-") as tmp:
        for name in CAMS:
            if args.only and name != args.only:
                continue
            out = encode(name, Path(tmp))
            print(f"{out.relative_to(ROOT)}  {out.stat().st_size / 1024:.0f} KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
