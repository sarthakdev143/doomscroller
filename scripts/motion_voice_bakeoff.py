"""Voice bake-off for the motion Shorts (docs/saas/motion-audio.md). Runs on GitHub Actions only, never a laptop.

    python scripts/motion_voice_bakeoff.py synth <engine> OUT   # one engine's voices -> OUT/<engine>/<voice>/*.wav
    python scripts/motion_voice_bakeoff.py score OUT            # Whisper round-trip WER/CER, pitch range -> results.md

Every voice speaks the same lines per language, so the listening samples compare like for like. Speed is the real-time
factor on the runner's CPU (synthesis seconds / audio seconds, model load and one warm-up line excluded).
"""
from __future__ import annotations

import json
import re
import sys
import time
import unicodedata
import urllib.request
from pathlib import Path

LINES = {
    "hi": ["क्या आप जानते हैं कौन सी इमारत सबसे ऊँची है? आखिरी वाली देखकर चौंक जाओगे!",
           "और नंबर वन, बुर्ज खलीफा, आठ सौ अट्ठाईस मीटर, यहाँ एक दिन में दो बार सूर्यास्त दिखता है।",
           "सोचो, अगर पृथ्वी एक सेकंड के लिए घूमना बंद कर दे, तो हवा की रफ़्तार हज़ार मील प्रति घंटा होगी।"],
    "en": ["Which building is the tallest on Earth? The last one will shock you!",
           "And number one, the Burj Khalifa, eight hundred twenty eight meters tall.",
           "If the Moon vanished tonight, the tides would shrink to a third of their size."],
    "bn": ["আপনি কি জানেন পৃথিবীর সবচেয়ে উঁচু বাড়ি কোনটি? শেষেরটা দেখে চমকে যাবেন!",
           "আর এক নম্বরে, বুর্জ খলিফা, আটশো আটাশ মিটার উঁচু।",
           "ভাবুন তো, চাঁদ যদি আজ রাতে হারিয়ে যায়, তাহলে কী হবে?"],
    "mr": ["जगातील सर्वात उंच इमारत कोणती आहे माहीत आहे का? शेवटची पाहून थक्क व्हाल!",
           "आणि नंबर एक, बुर्ज खलिफा, आठशे अठ्ठावीस मीटर उंच.",
           "विचार करा, जर चंद्र आज रात्री गायब झाला, तर काय होईल?"],
}
WARMUP = {"hi": "नमस्ते दोस्तों।", "en": "Hello there.", "bn": "নমস্কার।", "mr": "नमस्कार मित्रांनो."}


def _get(url: str, dest: Path, token: str = "") -> Path:
    if not dest.is_file():
        dest.parent.mkdir(parents=True, exist_ok=True)
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"} if token else {})
        with urllib.request.urlopen(req) as r, open(dest.with_suffix(".part"), "wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
        dest.with_suffix(".part").replace(dest)
    return dest


def _run(out: Path, engine: str, voice: str, lang: str, licence: str, say, load_s: float) -> None:
    """say(text) -> (float32 mono numpy array, sample rate). Writes the wavs and meta.json for one voice."""
    import soundfile as sf
    folder = out / engine / f"{voice}-{lang}"
    folder.mkdir(parents=True, exist_ok=True)
    say(WARMUP[lang])
    synth = audio = 0.0
    for i, line in enumerate(LINES[lang]):
        t = time.time()
        wav, rate = say(line)
        synth += time.time() - t
        audio += len(wav) / rate
        sf.write(folder / f"{i}.wav", wav, rate)
    meta = {"engine": engine, "voice": voice, "lang": lang, "licence": licence, "load_s": round(load_s, 1),
            "synth_s": round(synth, 2), "audio_s": round(audio, 2), "rtf": round(synth / max(audio, 1e-6), 3)}
    (folder / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(meta, ensure_ascii=False), flush=True)


def kokoro(out: Path, cache: Path) -> None:
    from kokoro_onnx import Kokoro
    base = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
    t = time.time()
    k = Kokoro(str(_get(base + "kokoro-v1.0.onnx", cache / "kokoro-v1.0.onnx")),
               str(_get(base + "voices-v1.0.bin", cache / "voices-v1.0.bin")))
    load = time.time() - t
    for voice in ("hm_omega", "hm_psi", "hf_alpha", "hf_beta"):
        _run(out, "kokoro", voice, "hi", "Apache-2.0", lambda s, v=voice: k.create(s, voice=v, lang="hi", speed=1.0), load)
    # Kokoro has no Marathi voice, but Marathi is written in Devanagari and espeak-ng phonemises it: the Hindi voices
    # reading Marathi is the cheapest second Indian language, if Whisper understands it.
    for voice in ("hm_omega", "hf_alpha"):
        _run(out, "kokoro", voice, "mr", "Apache-2.0", lambda s, v=voice: k.create(s, voice=v, lang="mr", speed=1.0), load)
    for voice, code in (("af_heart", "en-us"), ("af_bella", "en-us"), ("af_nicole", "en-us"), ("am_fenrir", "en-us"),
                        ("am_michael", "en-us"), ("am_puck", "en-us"), ("bf_emma", "en-gb"), ("bm_george", "en-gb")):
        _run(out, "kokoro", voice, "en", "Apache-2.0", lambda s, v=voice, c=code: k.create(s, voice=v, lang=c, speed=1.0), load)


def _syspin_text(text: str, chars: set[str]) -> str:
    # The vocab holds precomposed nukta letters (ज़) while NFC text holds base + nukta, or the other way round.
    out = unicodedata.normalize("NFC", text)
    for pre in "क़ख़ग़ज़ड़ढ़फ़य़":
        dec = unicodedata.normalize("NFD", pre)
        if pre in chars:
            out = out.replace(dec, pre)
        elif pre in out:
            out = out.replace(pre, dec)
    return out


def syspin(out: Path, cache: Path) -> None:
    import numpy as np
    import torch
    torch.set_num_threads(4)
    for name, lang in (("HindiMale", "hi"), ("HindiFemale", "hi"), ("BengaliFemale", "bn"), ("MarathiFemale", "mr"),
                       ("MarathiMale", "mr")):
        repo = f"https://huggingface.co/SYSPIN/tts_vits_coquiai_{name}/resolve/main/"
        folder = cache / "syspin" / name
        tree = json.loads(urllib.request.urlopen(f"https://huggingface.co/api/models/SYSPIN/tts_vits_coquiai_{name}/tree/main").read())
        model = next(f["path"] for f in tree if f["path"].endswith(".pt"))
        for f in ("chars.txt", model):
            _get(repo + f, folder / f)
        # The tokenizer code is the same in every SYSPIN repo, and some repos (BengaliFemale) leave it out.
        _get("https://huggingface.co/SYSPIN/tts_vits_coquiai_HindiMale/resolve/main/extra.py", folder / "extra.py")
        sys.path.insert(0, str(folder))
        sys.modules.pop("extra", None)
        from extra import CharactersConfig, TTSTokenizer, VitsCharacters, VitsConfig
        letters = (folder / "chars.txt").read_text(encoding="utf-8").strip("\n")
        cfg = VitsConfig(text_cleaner="multilingual_cleaners", characters=CharactersConfig(
            characters_class=VitsCharacters, pad="<PAD>", eos="<EOS>", bos="<BOS>", blank="<BLNK>",
            characters=letters, punctuations="!¡'(),-.:;¿? ", phonemes=None))
        tok, _ = TTSTokenizer.init_from_config(cfg)
        t = time.time()
        net = torch.jit.load(str(folder / model))
        load = time.time() - t
        sys.path.pop(0)

        def say(s, tok=tok, net=net, letters=set(letters)):
            ids = torch.from_numpy(np.array(tok.text_to_ids(_syspin_text(s, letters)))).unsqueeze(0)
            with torch.no_grad():
                return net(ids).squeeze().cpu().numpy().astype("float32"), 22050
        _run(out, "syspin", name, lang, "CC-BY-4.0", say, load)


def mms(out: Path, cache: Path) -> None:
    import torch
    from transformers import AutoTokenizer, VitsModel
    t = time.time()
    model, tok = VitsModel.from_pretrained("facebook/mms-tts-hin"), AutoTokenizer.from_pretrained("facebook/mms-tts-hin")
    load = time.time() - t

    def say(s):
        with torch.no_grad():
            return model(**tok(s, return_tensors="pt")).waveform[0].numpy(), model.config.sampling_rate
    _run(out, "mms", "mms-tts-hin", "hi", "CC-BY-NC-4.0 (non-commercial)", say, load)


def piper(out: Path, cache: Path) -> None:
    import io
    import wave
    import numpy as np
    from piper import PiperVoice
    for name in ("rohan", "pratham", "priyamvada"):
        base = f"https://huggingface.co/rhasspy/piper-voices/resolve/main/hi/hi_IN/{name}/medium/hi_IN-{name}-medium.onnx"
        _get(base + ".json", cache / "piper" / f"{name}.onnx.json")
        t = time.time()
        voice = PiperVoice.load(str(_get(base, cache / "piper" / f"{name}.onnx")))
        load = time.time() - t

        def say(s, voice=voice):
            buf = io.BytesIO()
            with wave.open(buf, "wb") as w:
                voice.synthesize_wav(s, w)
            buf.seek(0)
            with wave.open(buf) as r:
                return np.frombuffer(r.readframes(r.getnframes()), "<i2").astype("float32") / 32768, r.getframerate()
        lic = "engine GPL-3.0; voice data " + ("IndicTTS (licence unconfirmed)" if name == "rohan" else "CC BY-NC-SA 4.0")
        _run(out, "piper", name, "hi", lic, say, load)


F5_REF_TEXT = ("उसके दोस्त, प्रेमिकाएँ, और रिश्तेदार, उसे इसी नाम से बुलाते थे, और वो भी, अक्सर समझ जाता था, "
               "कि क्वैं उसी को संबोधित है")


def f5hindi(out: Path, cache: Path) -> None:
    from f5_tts.api import F5TTS
    repo = "https://huggingface.co/SPRINGLab/F5-Hindi-24KHz/resolve/main/"
    ckpt = _get(repo + "model_2500000.safetensors", cache / "f5hi" / "model.safetensors")
    vocab = _get(repo + "vocab.txt", cache / "f5hi" / "vocab.txt")
    ref = _get(repo + "samples/output1.wav", cache / "f5hi" / "ref.wav")
    t = time.time()
    tts = F5TTS(model="F5TTS_Small", ckpt_file=str(ckpt), vocab_file=str(vocab), device="cpu")
    load = time.time() - t

    def say(s):
        wav, rate, _ = tts.infer(str(ref), F5_REF_TEXT, s, nfe_step=16, show_info=lambda *a: None, seed=7)
        return wav, rate
    _run(out, "f5hindi", "spring-f5-hindi-nfe16", "hi", "CC-BY-4.0 (model card: research intent)", say, load)


def parler(out: Path, cache: Path) -> None:
    import os
    import torch
    from parler_tts import ParlerTTSForConditionalGeneration
    from transformers import AutoTokenizer
    tok_kw = {"token": os.environ["HF_TOKEN"]}
    t = time.time()
    model = ParlerTTSForConditionalGeneration.from_pretrained("ai4bharat/indic-parler-tts", **tok_kw)
    tok = AutoTokenizer.from_pretrained("ai4bharat/indic-parler-tts", **tok_kw)
    dtok = AutoTokenizer.from_pretrained(model.config.text_encoder._name_or_path)
    load = time.time() - t
    for speaker, lang in (("Rohit", "hi"), ("Divya", "hi"), ("Arjun", "bn")):
        desc = (f"{speaker} speaks with an energetic, expressive tone at a slightly fast pace, very clear audio "
                "recorded close to the microphone, no background noise.")

        def say(s, desc=desc):
            d, p = dtok(desc, return_tensors="pt"), tok(s, return_tensors="pt")
            with torch.no_grad():
                g = model.generate(input_ids=d.input_ids, attention_mask=d.attention_mask,
                                   prompt_input_ids=p.input_ids, prompt_attention_mask=p.attention_mask)
            return g.cpu().numpy().squeeze().astype("float32"), model.config.sampling_rate
        _run(out, "parler", speaker, lang, "Apache-2.0 (gated)", say, load)


def indicf5(out: Path, cache: Path) -> None:
    import os
    import numpy as np
    from transformers import AutoModel
    token = os.environ["HF_TOKEN"]
    t = time.time()
    model = AutoModel.from_pretrained("ai4bharat/IndicF5", trust_remote_code=True, token=token)
    load = time.time() - t
    # The same Hindi reference voice the SPRING F5 model is given, so the two F5 models compare like for like.
    ref = _get("https://huggingface.co/SPRINGLab/F5-Hindi-24KHz/resolve/main/samples/output1.wav", cache / "f5hi" / "ref.wav")

    def say(s):
        wav = np.asarray(model(s, ref_audio_path=str(ref), ref_text=F5_REF_TEXT), dtype="float32")
        return (wav / 32768.0 if np.abs(wav).max() > 2 else wav), 24000
    _run(out, "indicf5", "spring-ref", "hi", "MIT (gated)", say, load)


def veena(out: Path, cache: Path) -> None:
    import torch
    from snac import SNAC
    from transformers import AutoModelForCausalLM, AutoTokenizer
    torch.set_num_threads(4)
    t = time.time()
    model = AutoModelForCausalLM.from_pretrained("maya-research/Veena", torch_dtype=torch.bfloat16)
    tok = AutoTokenizer.from_pretrained("maya-research/Veena")
    snac = SNAC.from_pretrained("hubertsiuzdak/snac_24khz").eval()
    load = time.time() - t
    base = 128266

    def say(s):
        ids = [128259, *tok.encode(f"<spk_kavya> {s}", add_special_tokens=False), 128260, 128261, 128257]
        with torch.no_grad():
            gen = model.generate(torch.tensor([ids]), max_new_tokens=min(int(len(s) * 1.3) * 7 + 21, 700), do_sample=True,
                                 temperature=0.4, top_p=0.9, repetition_penalty=1.05, eos_token_id=[128258, 128262])
        codes = [c - base for c in gen[0, len(ids):].tolist() if base <= c < base + 7 * 4096]
        codes = codes[:len(codes) // 7 * 7]
        lv = [[], [], []]
        for j in range(0, len(codes), 7):
            f = codes[j:j + 7]
            lv[0].append(f[0])
            lv[1] += [f[1] - 4096, f[4] - 4 * 4096]
            lv[2] += [f[2] - 2 * 4096, f[3] - 3 * 4096, f[5] - 5 * 4096, f[6] - 6 * 4096]
        with torch.no_grad():
            audio = snac.decode([torch.tensor([x]).clamp(0, 4095) for x in lv])
        return audio.squeeze().float().numpy(), 24000
    _run(out, "veena", "kavya", "hi", "Apache-2.0", say, load)
    # int8 weights for the linear layers: the cheapest CPU speed-up that needs no new runtime.
    model = torch.ao.quantization.quantize_dynamic(model.float(), {torch.nn.Linear}, dtype=torch.qint8)
    _run(out, "veena", "kavya-int8", "hi", "Apache-2.0", say, load)


# ------------------------------------------------------------------ scoring

# Whisper writes "828" for "eight hundred and twenty eight": the spoken number words in LINES are left out of the
# reference and digits out of the transcript, so a number is not scored as five wrong words.
_NUMBER_WORDS = set("eight hundred twenty आठ सौ अट्ठाईस आटशे अठ्ठावीस आठशे আটশো আটাশ".split())


def _norm(text: str, ref: bool = False) -> list[str]:
    text = unicodedata.normalize("NFC", text.lower()).replace("\u093c", "")  # nukta spellings vary; not a voice error
    words = re.sub(r"[^\w\s]|_", " ", text).split()
    return [w for w in words if not (w in _NUMBER_WORDS if ref else any(c.isdigit() for c in w))]


def _edits(a: list, b: list) -> int:
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        prev, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (x != y))
    return row[-1]


def error_rates(ref: str, hyp: str) -> tuple[float, float]:
    """(WER, CER) of a transcript against the line the voice was given."""
    r, h = _norm(ref, ref=True), _norm(hyp)
    rc, hc = list("".join(r)), list("".join(h))
    return _edits(r, h) / max(1, len(r)), _edits(rc, hc) / max(1, len(rc))


def score(out: Path) -> None:
    import librosa
    import numpy as np
    from faster_whisper import WhisperModel
    asr = WhisperModel("large-v3", device="cpu", compute_type="int8", cpu_threads=4)
    rows = []
    for meta_path in sorted(out.glob("*/*/meta.json")):
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        wers, cers, pitch, said = [], [], [], []
        for wav in sorted(meta_path.parent.glob("*.wav"), key=lambda p: int(p.stem)):
            ref = LINES[meta["lang"]][int(wav.stem)]
            segs, _ = asr.transcribe(str(wav), language=meta["lang"], beam_size=5, vad_filter=False)
            hyp = " ".join(s.text.strip() for s in segs)
            w, c = error_rates(ref, hyp)
            wers.append(w)
            cers.append(c)
            said.append(hyp)
            y, sr = librosa.load(str(wav), sr=16000)
            f0, voiced, _ = librosa.pyin(y, fmin=60, fmax=500, sr=sr)
            f0 = f0[voiced & ~np.isnan(f0)]
            if len(f0) > 10:  # pitch range in semitones: the "flat voice" number
                pitch.append(float(np.std(12 * np.log2(f0 / np.median(f0)))))
        rows.append({**meta, "wer": round(float(np.mean(wers)), 3), "cer": round(float(np.mean(cers)), 3),
                     "pitch_st": round(float(np.mean(pitch)), 2) if pitch else None, "heard": said})
        print(json.dumps(rows[-1], ensure_ascii=False), flush=True)
    (out / "results.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    md = ["| Engine | Voice | Lang | RTF (lower is faster) | Load s | WER | CER | Pitch range (st) | Licence |",
          "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for r in sorted(rows, key=lambda r: (r["lang"], r["cer"])):
        md.append(f"| {r['engine']} | {r['voice']} | {r['lang']} | {r['rtf']} | {r['load_s']} | {r['wer']:.1%} | "
                  f"{r['cer']:.1%} | {r['pitch_st']} | {r['licence']} |")
    (out / "results.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md))


if __name__ == "__main__":
    cmd, *rest = sys.argv[1:]
    if cmd == "score":
        score(Path(rest[0]))
    else:
        engine, out = rest
        globals()[engine](Path(out), Path(out).parent / ".voice-cache")
