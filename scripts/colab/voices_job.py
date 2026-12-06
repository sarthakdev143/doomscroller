"""One narration line in several candidate narrators, for the owner to pick by ear, on a rented Colab T4:

    python scripts/colab_job.py scripts/colab/voices_job.py --gpu T4 --upload src.tar.gz --upload line.txt \
        --upload prompt.wav --download out.tgz --out DIR

line.txt is the line; prompt.wav a male narrator sample for Chatterbox's voice cloning (used only when its built-in
voice is not male). Writes out/<n>_<name>.mp3 for each narrator (each levelled to -16 LUFS so none wins by being
louder), out/voices.json (seconds, median pitch, errors). Orpheus (Apache-2.0) and Kokoro (Apache-2.0) run through
app.motion.worker in one Python 3.12 venv; Chatterbox (MIT) in its own Python 3.11 venv (its pins clash with
Orpheus's). A narrator that fails is reported, the others still delivered.
"""
import json
import subprocess
import sys
import tarfile
import time
from pathlib import Path

CONTENT, SRC, OUT = Path("/content"), Path("/tmp/voices_src"), Path("/content/out")
MAIN, CB = Path("/tmp/venv_main"), Path("/tmp/venv_cb")
NARRATORS = [("1_orpheus_tara", "orpheus", "tara"), ("2_orpheus_leo", "orpheus", "leo"),
             ("3_orpheus_zac", "orpheus", "zac"), ("4_kokoro_am_michael", "kokoro", "am_michael"),
             ("5_kokoro_am_fenrir", "kokoro", "am_fenrir"), ("6_chatterbox", "chatterbox", "")]
NARRATORS = [n for n in NARRATORS if len(sys.argv) < 2 or n[0] in sys.argv[1:]]  # names given: only those
started = time.time()


def sh(cmd, check=True):
    print("$", cmd, flush=True)
    return subprocess.run(cmd, shell=True, check=check, stdin=subprocess.DEVNULL)


OUT.mkdir(exist_ok=True)
SRC.mkdir(exist_ok=True)
with tarfile.open(CONTENT / "src.tar.gz") as t:
    t.extractall(SRC, filter="data")
line = (CONTENT / "line.txt").read_text(encoding="utf-8").strip()
sh(f"{sys.executable} -m pip install -q uv")
main = [n for n in NARRATORS if n[1] != "chatterbox"]
cache = Path("/tmp/voices_cache")
if main:
    sh(f"uv venv -q --python 3.12 {MAIN} && uv pip install -q --python {MAIN}/bin/python soundfile==0.14.0 numpy "
       "torch==2.6.0 'transformers>=4.48,<4.57' accelerate==1.2.1 snac==1.2.1 kokoro-onnx==0.6.1")
    base = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
    cache.mkdir(exist_ok=True)
    for f in ("kokoro-v1.0.onnx", "voices-v1.0.bin"):
        sh(f"curl -fsSL -o {cache / f} {base}{f}")
# Orpheus and Kokoro through the worker's own engines: the same code the films use
runner = """
import json, sys, time
import numpy as np, soundfile as sf
from pathlib import Path
from app.motion import worker
line, cache, out = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
done = {}
for name, engine, model in json.loads(sys.argv[4]):
    t = time.time()
    try:
        if engine == "orpheus":
            say = worker._orpheus(cache, {"model": model, "repo": "unsloth/orpheus-3b-0.1-ft"})
        else:
            say = worker._kokoro(cache, worker.VOICES[model])
        pieces, rate = [], 24000
        for text, pause in worker.sentences(line):
            audio, rate = say(text)
            pieces += [worker.trim(np.asarray(audio, dtype="float32"), rate), np.zeros(int(rate * pause), "float32")]
        sf.write(out / f"{name}.wav", np.concatenate(pieces), rate)
        done[name] = {"seconds": round(time.time() - t, 1)}
    except Exception as exc:
        done[name] = {"error": f"{type(exc).__name__}: {str(exc)[:300]}"}
    print("@@", name, done[name], flush=True)
(out / "main.json").write_text(json.dumps(done))
"""
(OUT / "run_main.py").write_text(runner)
if main:
    sh(f"cd {SRC} && PYTHONPATH={SRC} {MAIN}/bin/python {OUT / 'run_main.py'} \"{line}\" {cache} {OUT} "
       f"'{json.dumps(main)}'", check=False)
# Chatterbox: its built-in voice when that is a man's (median pitch under 165 Hz), else cloned from prompt.wav
cb = """
import json, sys, time
import librosa, numpy as np, torch, torchaudio as ta
from chatterbox.tts import ChatterboxTTS
line, out, prompt = sys.argv[1], sys.argv[2], sys.argv[3]
t = time.time()
m = ChatterboxTTS.from_pretrained(device="cuda")
def pitch(wav):
    f0, _, _ = librosa.pyin(wav.squeeze(0).numpy(), fmin=60, fmax=400, sr=m.sr)
    return float(np.nanmedian(f0))
wav = m.generate(line, exaggeration=0.5, cfg_weight=0.5)
hz, voice = pitch(wav), "built-in"
if hz >= 165:
    wav = m.generate(line, audio_prompt_path=prompt, exaggeration=0.5, cfg_weight=0.5)
    hz, voice = pitch(wav), "cloned from prompt.wav (the built-in voice is not male)"
ta.save(f"{out}/6_chatterbox.wav", wav, m.sr)
json.dump({"seconds": round(time.time() - t, 1), "voice": voice, "pitch_hz": round(hz)}, open(f"{out}/cb.json", "w"))
print("@@ 6_chatterbox", voice, round(hz), flush=True)
"""
(OUT / "run_cb.py").write_text(cb)
# setuptools < 81: its watermarker (perth) needs pkg_resources, else it loads as None and Chatterbox will not start
report = json.loads((OUT / "main.json").read_text()) if (OUT / "main.json").is_file() else {}
if any(n[1] == "chatterbox" for n in NARRATORS):
    got = sh(f"uv venv -q --python 3.11 {CB} && uv pip install -q --python {CB}/bin/python chatterbox-tts==0.1.7 "
             f"'setuptools<81' && {CB}/bin/python {OUT / 'run_cb.py'} \"{line}\" {OUT} {CONTENT / 'prompt.wav'}",
             check=False)
    report["6_chatterbox"] = json.loads((OUT / "cb.json").read_text()) if (OUT / "cb.json").is_file() else {
        "error": f"install or run failed (exit {got.returncode}), see job.log"}
for name, *_ in NARRATORS:
    wav = OUT / f"{name}.wav"
    if wav.is_file():
        sh(f"ffmpeg -y -v error -i {wav} -af loudnorm=I=-16:TP=-1.5:LRA=11 -ar 44100 -b:a 160k {OUT / name}.mp3")
        report.setdefault(name, {})["duration"] = float(subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(wav)],
            capture_output=True, text=True).stdout.strip() or 0)
(OUT / "voices.json").write_text(json.dumps(report, indent=1))
sh(f"tar -czf {CONTENT / 'out.tgz'} -C {OUT} $(cd {OUT} && ls *.mp3 voices.json)", check=False)
print(f"@@done in {time.time() - started:.0f} s", json.dumps(report), flush=True)
