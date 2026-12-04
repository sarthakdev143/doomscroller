"""Shot-by-shot breakdown of reference Shorts (docs/saas/motion-reference.md). Runs on a GitHub runner only
(.github/workflows/motion-reference.yml): downloads with yt-dlp, then per video measures

- cuts (ffmpeg scene score per frame, thresholded here) -> shot lengths;
- camera motion inside shots (mean frame difference, and zoom from the centre crop's scale change);
- colour (brightness, contrast, saturation, warmth) per shot;
- sound (EBU R128 loudness, onsets per second = sound-design density, speech words per second via faster-whisper);
- the hook: frames every 0.25 s over the first 2 s, and what is said in them;

and writes ``<out>/report.json`` plus a contact sheet per video (one frame per shot) and a hook strip.

    python scripts/motion_reference.py --out ref [--channel URL --prefix NAME] [--urls FILE] [--count 6]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

CUT = 0.3  # cut_scores: a peak this far from similar starts a new shot
MIN_SHOT = 0.3  # seconds: two "cuts" closer than this are one transition, not two shots
W, H = 90, 160  # analysis resolution


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=True, stdin=subprocess.DEVNULL, capture_output=True, text=True, **kw)


def urls(path: Path, channel: str, count: int) -> list[str]:
    listed = [ln.split("#")[0].strip() for ln in path.read_text(encoding="utf-8").splitlines()] if path.is_file() else []
    listed = [u for u in listed if u]
    if len(listed) >= count:
        return listed
    got = run(["yt-dlp", "--flat-playlist", "--playlist-end", str(count * 2), "--print", "url", channel]).stdout.split()
    return (listed + [u for u in got if u not in listed])[:max(count, len(listed))]


# YouTube asks datacenter IPs (GitHub's runners) to sign in on its web client; some other clients still answer.
_CLIENTS = ("", "youtube:player_client=tv_simply", "youtube:player_client=android_vr", "youtube:player_client=web_embedded",
            "youtube:player_client=mweb")


def download(url: str, out: Path) -> Path | None:
    """yt-dlp directly, then through the proxies in REFERENCE_PROXIES (space-separated, e.g. a Tor socks port the
    workflow starts), then an Invidious instance's proxied stream. A file already there (the workflow's cache) is kept."""
    if out.is_file():
        return out
    proxies = ["", *os.environ.get("REFERENCE_PROXIES", "").split()]
    for proxy in proxies:
        for client in _CLIENTS if "youtu" in url else ("",):
            try:
                run(["yt-dlp", "-f", "bv*[height<=1920][ext=mp4]+ba[ext=m4a]/b[ext=mp4]/b", "--merge-output-format",
                     "mp4", *(["--extractor-args", client] if client else []), *(["--proxy", proxy] if proxy else []),
                     "-o", str(out), "--print-to-file", "%(title)s", str(out.with_suffix(".title")), url], timeout=300)
                if out.is_file():
                    print(f"downloaded {url} via {proxy or 'direct'} {client or 'web'}", flush=True)
                    return out
            except subprocess.CalledProcessError as exc:
                print(f"download failed {url} {proxy or 'direct'} {client or 'web'}: {exc.stderr.strip()[-120:]}",
                      file=sys.stderr)
            except subprocess.TimeoutExpired:
                print(f"download timed out {url} {proxy}", file=sys.stderr)
    return invidious(url, out) if "youtu" in url else None


def invidious(url: str, out: Path) -> Path | None:
    import urllib.request

    vid = re.search(r"(?:shorts/|v=|youtu\.be/)([\w-]{11})", url)
    if not vid:
        return None
    try:
        with urllib.request.urlopen("https://api.invidious.io/instances.json?sort_by=health", timeout=30) as r:
            hosts = [h for h, meta in json.load(r) if meta.get("api") and meta.get("type") == "https"]
    except Exception as exc:
        print(f"invidious list failed: {exc}", file=sys.stderr)
        return None
    for host in hosts[:12]:
        try:
            with urllib.request.urlopen(f"https://{host}/api/v1/videos/{vid.group(1)}?local=true", timeout=30) as r:
                meta = json.load(r)
            streams = sorted(meta.get("formatStreams") or [], key=lambda s: int(str(s.get("size", "0x0")).split("x")[-1] or 0))
            if not streams:
                continue
            src = streams[-1]["url"]
            src = src if src.startswith("http") else f"https://{host}{src}"
            urllib.request.urlretrieve(src, out)
            if out.stat().st_size > 100_000:
                out.with_suffix(".title").write_text(meta.get("title", ""), encoding="utf-8")
                print(f"downloaded {url} via invidious {host}", flush=True)
                return out
        except Exception as exc:
            print(f"invidious {host}: {type(exc).__name__} {str(exc)[:80]}", file=sys.stderr)
    return None


def gray_frames(video: Path, fps: float) -> np.ndarray:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), "-vf", f"scale={W}:{H},format=gray", "-r", f"{fps}",
                          "-f", "rawvideo", "-"], check=True, stdin=subprocess.DEVNULL, capture_output=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, H, W).astype(np.float32)


def cut_scores(g: np.ndarray, fps: float, k: int = 3) -> list[tuple[float, float]]:
    """Per frame (time, score): 1 - the structural similarity (zero-mean correlation of 36x64 thumbnails) of the frames
    k before and k after it, kept only where it peaks within 0.2 s. Continuous camera moves stay similar over 0.2 s;
    cuts, dissolves and the motion-blurred match cuts these Shorts use do not. Calibrated by eye on a half-second strip
    (ref1: 14 cuts found in the first 15 s against 14 counted). ffmpeg's scene score and plain frame differences
    found 0-3 there, so neither is used."""
    small = np.stack([np.asarray(Image.fromarray(f).resize((36, 64)), np.float32) for f in g])
    f = small.reshape(len(small), -1)
    f = f - f.mean(1, keepdims=True)
    f /= np.linalg.norm(f, axis=1, keepdims=True) + 1e-6
    # Plus a small share of the step from the frame before, so a hard cut peaks on its first frame, not a 2k-frame plateau.
    s = np.array([1 - float(f[i - k] @ f[i + k]) + 0.1 * (1 - float(f[i - 1] @ f[i])) for i in range(k, len(f) - k)])
    win = int(0.2 * fps)
    return [((i + k) / fps, float(v) if v == s[max(0, i - win):i + win + 1].max() else 0.0) for i, v in enumerate(s)]


def whips(g: np.ndarray, fps: float) -> int:
    """Whip pans and swoops: short bursts (<= 0.3 s) where the picture's detail falls under half its running median
    (motion blur)."""
    sharp = np.abs(np.diff(g, axis=1)).mean(axis=(1, 2)) + np.abs(np.diff(g, axis=2)).mean(axis=(1, 2))
    low = [sharp[i] < 0.5 * np.median(sharp[max(0, i - 30):i + 31]) for i in range(len(sharp))]
    runs, n = 0, 0
    for flag in [*low, False]:
        if flag:
            n += 1
        else:
            runs += 1 if 0 < n <= int(0.3 * fps) else 0
            n = 0
    return runs


def cuts_from(scores: list[tuple[float, float]], threshold: float = CUT) -> list[float]:
    """Shot boundaries: frames scoring above ``threshold``, merged when closer than MIN_SHOT."""
    out: list[float] = []
    for t, s in scores:
        if s >= threshold and (not out or t - out[-1] >= MIN_SHOT):
            out.append(t)
    return out


def zoom_rate(a: np.ndarray, b: np.ndarray) -> float:
    """Scale of b relative to a (>1: pushing in), best of a small search, per frame pair."""
    best, best_err = 1.0, float("inf")
    for s in (0.97, 0.98, 0.99, 1.0, 1.01, 1.02, 1.03):
        h, w = int(H * 0.6), int(W * 0.6)
        sh, sw = int(h / s), int(w / s)
        ca = a[(H - sh) // 2:(H - sh) // 2 + sh, (W - sw) // 2:(W - sw) // 2 + sw]
        ca = np.asarray(Image.fromarray(ca).resize((w, h)))
        cb = b[(H - h) // 2:(H - h) // 2 + h, (W - w) // 2:(W - w) // 2 + w]
        err = float(np.mean(np.abs(ca - cb)))
        if err < best_err:
            best, best_err = s, err
    return best


def colour(video: Path, t: float) -> dict:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1", "-vf",
                          "scale=180:320", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], check=True,
                         stdin=subprocess.DEVNULL, capture_output=True).stdout
    rgb = np.frombuffer(raw, np.uint8).reshape(-1, 3).astype(np.float32) / 255
    luma = rgb @ np.array([0.299, 0.587, 0.114])
    mx, mn = rgb.max(1), rgb.min(1)
    sat = np.where(mx > 0, (mx - mn) / np.maximum(mx, 1e-6), 0)
    return {"bright": round(float(luma.mean()), 3), "contrast": round(float(luma.std()), 3),
            "sat": round(float(sat.mean()), 3), "warm": round(float((rgb[:, 0] - rgb[:, 2]).mean()), 3)}


def sound(video: Path, work: Path) -> dict:
    wav = work / "a.wav"
    run(["ffmpeg", "-y", "-v", "error", "-i", str(video), "-ac", "1", "-ar", "22050", str(wav)])
    err = subprocess.run(["ffmpeg", "-i", str(wav), "-af", "ebur128", "-f", "null", "-"], stdin=subprocess.DEVNULL,
                         capture_output=True, text=True).stderr
    lufs = re.findall(r"I:\s+(-?[\d.]+) LUFS", err)
    import soundfile as sf
    x, rate = sf.read(str(wav), dtype="float32")
    wav.unlink()
    return {"lufs": float(lufs[-1]) if lufs else None, **onsets(x, rate)}


def onsets(x: np.ndarray, rate: int) -> dict:
    """Spectral-flux onsets: every hit, whoosh, footstep and syllable attack. Per second = sound-design density."""
    hop, n = 512, 1024
    frames = np.lib.stride_tricks.sliding_window_view(x, n)[::hop] * np.hanning(n)
    mag = np.log1p(np.abs(np.fft.rfft(frames, axis=1)))
    flux = np.maximum(np.diff(mag, axis=0), 0).sum(1)
    med = np.convolve(flux, np.ones(31) / 31, mode="same")
    peaks = [i for i in range(1, len(flux) - 1) if flux[i] > med[i] * 1.6 + flux.std() * 0.3
             and flux[i] >= flux[i - 1] and flux[i] >= flux[i + 1]]
    keep: list[int] = []
    for p in peaks:
        if not keep or (p - keep[-1]) * hop / rate >= 0.06:
            keep.append(p)
    seconds = len(x) / rate
    # High-band onsets (above 4 kHz) are mostly SFX (whooshes, impacts, clicks), not voice.
    hi = mag[:, int(4000 / (rate / n)):]
    hflux = np.maximum(np.diff(hi, axis=0), 0).sum(1)
    hmed = np.convolve(hflux, np.ones(31) / 31, mode="same")
    hpeaks = sum(1 for i in range(1, len(hflux) - 1) if hflux[i] > hmed[i] * 2.2 + hflux.std() * 0.6
                 and hflux[i] >= hflux[i - 1] and hflux[i] >= hflux[i + 1])
    return {"onsets_per_s": round(len(keep) / seconds, 2), "hf_hits_per_s": round(hpeaks / seconds, 2)}


def speech(video: Path) -> dict:
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        return {}
    model = WhisperModel("small", device="cpu", compute_type="int8")
    segs, _ = model.transcribe(str(video), word_timestamps=True, vad_filter=True)
    words = [w for s in segs for w in (s.words or [])]
    if not words:
        return {"words": 0}
    talk = words[-1].end - words[0].start
    return {"words": len(words), "words_per_s": round(len(words) / max(talk, 1e-6), 2),
            "first_word_at": round(words[0].start, 2), "hook": " ".join(w.word.strip() for w in words if w.start < 3.0),
            "transcript": " ".join(w.word.strip() for w in words)}


def sheet(video: Path, times: list[float], out: Path, cols: int = 6, label=None) -> None:
    tiles = []
    for t in times:
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1", "-vf",
                              "scale=216:384", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], stdin=subprocess.DEVNULL,
                             capture_output=True).stdout
        img = Image.frombytes("RGB", (216, 384), raw) if len(raw) == 216 * 384 * 3 else Image.new("RGB", (216, 384))
        ImageDraw.Draw(img).text((6, 6), label(t) if label else f"{t:.2f}s", fill=(255, 255, 0))
        tiles.append(img)
    rows = (len(tiles) + cols - 1) // cols
    canvas = Image.new("RGB", (cols * 216, max(rows, 1) * 384))
    for i, img in enumerate(tiles):
        canvas.paste(img, ((i % cols) * 216, (i // cols) * 384))
    canvas.save(out, quality=85)


def analyse(video: Path, work: Path, name: str) -> dict:
    duration = float(run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                          str(video)]).stdout)
    fps = 30.0
    g = gray_frames(video, fps)
    scores = cut_scores(g, fps)
    cuts = cuts_from(scores)
    bounds = [0.0, *[c for c in cuts if 0.05 < c < duration - 0.05], duration]
    shots = [round(b - a, 3) for a, b in zip(bounds, bounds[1:]) if b - a > 0.01]
    cut_idx = {int(round(c * fps)) for c in cuts}
    diffs = [float(np.mean(np.abs(g[i] - g[i - 1]))) for i in range(1, len(g)) if i not in cut_idx and i - 1 not in cut_idx]
    per_shot = []
    for a, b in zip(bounds, bounds[1:]):
        i0, i1 = int(a * fps) + 1, int(b * fps) - 1
        steps = range(i0, min(i1, len(g)) - 3, 3)
        z = [zoom_rate(g[i], g[i + 3]) for i in steps]
        zps = float(np.prod(z)) ** (fps / (3 * len(z))) if z else 1.0
        motion = (float(np.mean([np.mean(np.abs(g[i + 1] - g[i])) for i in range(i0, min(i1, len(g) - 1))]))
                  if i1 > i0 else 0.0)
        per_shot.append({"start": round(a, 2), "len": round(b - a, 2), "zoom_per_s": round(zps, 3),
                         "motion": round(motion, 2), **colour(video, (a + b) / 2)})
    mids = [(a + b) / 2 for a, b in zip(bounds, bounds[1:])]
    sheet(video, mids, work / f"{name}_shots.jpg")
    sheet(video, [i * 0.25 for i in range(9)], work / f"{name}_hook.jpg", cols=9)
    # The first 15 s every half second, each tile marked where a cut was detected inside it: checks the detector by eye.
    sheet(video, [i * 0.5 for i in range(int(min(15, duration) * 2))], work / f"{name}_strip.jpg", cols=10,
          label=lambda t: f"{t:.1f}s" + (" CUT" if any(t - 0.5 < c <= t for c in cuts) else ""))
    srt = sorted(shots)
    stats = {"duration": round(duration, 2), "shots": len(shots), "cuts_per_s": round(len(shots) / duration, 2),
             "shot_mean": round(statistics.mean(shots), 2), "shot_median": round(statistics.median(shots), 2),
             "shot_p10": srt[int(len(srt) * 0.1)], "shot_p90": srt[min(len(srt) - 1, int(len(srt) * 0.9))],
             "shots_under_1s": sum(s < 1 for s in shots), "shots_1_2s": sum(1 <= s <= 2 for s in shots),
             "shots_over_2s": sum(s > 2 for s in shots), "first_cut": round(bounds[1], 2),
             "cuts_in_first_3s": sum(1 for c in cuts if c < 3),
             "in_shot_motion": round(statistics.mean(diffs), 2) if diffs else 0,
             "shots_strict": len(cuts_from(scores, 0.5)) + 1,  # the count with a stricter detector, for honesty
             "whips": whips(g, fps), "whips_per_10s": round(10 * whips(g, fps) / duration, 1),
             "push_in_shots": sum(p["zoom_per_s"] > 1.02 for p in per_shot),
             "pull_out_shots": sum(p["zoom_per_s"] < 0.98 for p in per_shot)}
    for k in ("bright", "contrast", "sat", "warm"):
        stats[k] = round(statistics.mean(p[k] for p in per_shot), 3)
    return {"stats": stats, "sound": sound(video, work), "speech": speech(video), "shots": per_shot,
            "score_hist": np.histogram([s for _, s in scores if s], bins=[0, .1, .2, .3, .5, .8, 2.01])[0].tolist()}


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--out", required=True)
    p.add_argument("--urls", default="docs/saas/motion-reference-urls.txt")
    p.add_argument("--channel", default="https://www.youtube.com/@zackdfilms/shorts")
    p.add_argument("--count", type=int, default=6)
    p.add_argument("--prefix", default="ref", help="file and report name prefix (one per channel)")
    p.add_argument("--local", nargs="*", default=[], help="analyse these mp4s instead of downloading (our samples)")
    a = p.parse_args(argv)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    report = {}
    if a.local:
        jobs = [(Path(f).stem, Path(f), str(f)) for f in a.local]
    else:
        jobs = []
        for i, url in enumerate(urls(Path(a.urls), a.channel, a.count)):
            got = download(url, out / f"{a.prefix}{i}.mp4")
            if got:
                jobs.append((f"{a.prefix}{i}", got, url))
    for name, video, src in jobs:
        print(f"analysing {name} {src}", flush=True)
        title = video.with_suffix(".title")
        report[name] = {"url": src, "title": title.read_text(encoding="utf-8").strip() if title.is_file() else "",
                        **analyse(video, out, name)}
        print(json.dumps(report[name]["stats"]), flush=True)
    (out / "report.json").write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    if not report:
        raise SystemExit("no video analysed")


if __name__ == "__main__":
    main()
