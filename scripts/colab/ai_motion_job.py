"""Open-weights AI shots on a rented Colab L4, started by scripts/colab_job.py (app/motion/ai_scene.py plans them):

    python scripts/colab_job.py scripts/colab/ai_motion_job.py --gpu L4 --upload plan.json [--upload key.png] \
        --download out.tgz --out DIR

plan.json is a list of tasks run in order, each model loaded once:
  {"kind": "image", "name", "prompt", "seed", "size": [w, h]}                     FLUX.1-schnell (Apache-2.0)
  {"kind": "refine", "name", "src", "crop": [x0, y0, x1, y1], "prompt", "seed", "strength", "size"}
      a crop of an earlier image (or an uploaded one) re-detailed by FLUX.1-schnell image-to-image (strength 0: the
      plain crop, no model loaded)
  {"kind": "video", "name", "image", "prompt", "frames", "seed", "steps", "avoid"?}  Wan 2.2 TI2V-5B (Apache-2.0),
      704x1280; "avoid" is added to the negative prompt (", hat" keeps a lost hat lost)
Writes out/<name>.png or out/<name>.mp4 (24 fps) plus out/<name>_last.png and out/<name>_sheet.jpg (every 4th frame)
for videos, and out/timing.json: the GPU seconds each task took.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

CONTENT = Path("/content")
OUT = CONTENT / "out"
NEG = ("blurry, low quality, worst quality, jpeg artifacts, deformed, disfigured, extra fingers, extra limbs, fused "
       "fingers, poorly drawn hands, poorly drawn face, mutated, morphing, warped objects, flicker, static, still "
       "picture, text, subtitles, watermark, logo, photorealistic, dark, gloomy")


def sh(cmd):
    print("$", cmd, flush=True)
    subprocess.run(cmd, shell=True, check=True, stdin=subprocess.DEVNULL)


def find(name):
    return OUT / name if (OUT / name).is_file() else CONTENT / name


OUT.mkdir(exist_ok=True)
sh(f"{sys.executable} -m pip install -q -U git+https://github.com/huggingface/diffusers transformers accelerate "
   "ftfy sentencepiece protobuf imageio imageio-ffmpeg hf_transfer bitsandbytes")
sh("free -g | head -2; nvidia-smi --query-gpu=name,memory.total --format=csv,noheader")
os.environ["HF_HUB_ENABLE_HF_TRANSFER"] = "1"
import numpy as np  # noqa: E402
import torch  # noqa: E402
from PIL import Image  # noqa: E402

plan = json.loads((CONTENT / "plan.json").read_text())
timing = {}
for t in [t for t in plan if t["kind"] == "refine" and not t["strength"]]:  # a plain crop: no model needed
    Image.open(find(t["src"])).convert("RGB").crop(tuple(t["crop"])).resize(tuple(t["size"]), Image.LANCZOS).save(
        OUT / f"{t['name']}.png")
stills = [t for t in plan if t["kind"] == "image" or t["kind"] == "refine" and t["strength"]]
if stills:
    from diffusers import FluxImg2ImgPipeline, FluxPipeline
    from diffusers.quantizers import PipelineQuantizationConfig
    from huggingface_hub import snapshot_download
    t0 = time.time()
    # the official weights, mirrored ungated (black-forest-labs' repo needs a signed-in token); only the diffusers
    # folders, not the 24 GB single-file copy beside them
    local = snapshot_download("unsloth/FLUX.1-schnell", allow_patterns=["*.json", "*.txt", "*.model", "*/*"],
                              ignore_patterns=["flux1-schnell.safetensors", "ae.safetensors"])
    # 4-bit transformer and T5 straight onto the GPU: bf16 with CPU offload overflowed the machine's RAM
    quant = PipelineQuantizationConfig(quant_backend="bitsandbytes_4bit", quant_kwargs={
        "load_in_4bit": True, "bnb_4bit_quant_type": "nf4", "bnb_4bit_compute_dtype": torch.bfloat16},
        components_to_quantize=["transformer", "text_encoder_2"])
    flux = FluxPipeline.from_pretrained(local, quantization_config=quant, torch_dtype=torch.bfloat16).to("cuda")
    # beside the 4-bit parts the VAE loads with mixed float32/bf16 tensors and image-to-image crashes on them: encode
    # wholly in float32, hand the pipeline bf16 latents
    flux.vae.to(torch.float32)
    encode = flux.vae.encode

    def encode_f32(x, *a, **k):
        out = encode(x.float(), *a, **k)
        d = out.latent_dist
        for n in ("parameters", "mean", "logvar", "std", "var"):
            setattr(d, n, getattr(d, n).to(torch.bfloat16))
        return out
    flux.vae.encode = encode_f32
    decode = flux.vae.decode
    flux.vae.decode = lambda z, *a, **k: decode(z.float(), *a, **k)
    refine = FluxImg2ImgPipeline.from_pipe(flux)
    print(f"@@flux loaded in {time.time() - t0:.0f} s", flush=True)
    for t in stills:
        t0 = time.time()
        g = torch.Generator("cpu").manual_seed(t["seed"])
        w, h = t.get("size", [1088, 1920])
        if t["kind"] == "image":
            img = flux(t["prompt"], width=w, height=h, num_inference_steps=4, guidance_scale=0.0,
                       max_sequence_length=256, generator=g).images[0]
        else:
            src = Image.open(find(t["src"])).convert("RGB").crop(tuple(t["crop"])).resize((w, h), Image.LANCZOS)
            try:
                img = refine(t["prompt"], image=src, width=w, height=h, strength=t["strength"], num_inference_steps=8,
                             guidance_scale=0.0, max_sequence_length=256, generator=g).images[0]
            except RuntimeError as exc:  # the plain crop still starts a shot; the videos must not be lost to it
                print(f"@@{t['name']}: refine failed ({exc}); the plain crop is used", flush=True)
                img = src
        img.save(OUT / f"{t['name']}.png")
        timing[t["name"]] = round(time.time() - t0, 1)
        print(f"@@{t['name']} {timing[t['name']]} s", flush=True)
    del flux, refine
    import gc
    gc.collect()
    torch.cuda.empty_cache()
clips = [t for t in plan if t["kind"] == "video"]
if clips:
    from diffusers import AutoencoderKLWan, WanImageToVideoPipeline
    from diffusers.utils import export_to_video
    t0 = time.time()
    mid = "Wan-AI/Wan2.2-TI2V-5B-Diffusers"
    vae = AutoencoderKLWan.from_pretrained(mid, subfolder="vae", torch_dtype=torch.float32)
    wan = WanImageToVideoPipeline.from_pretrained(mid, vae=vae, torch_dtype=torch.bfloat16)
    # each model on the GPU only while it runs (the machine has 52 GB of RAM): with the transformer still there the
    # VAE could not decode even tiled
    wan.enable_model_cpu_offload()
    wan.vae.enable_tiling()
    print(f"@@wan loaded in {time.time() - t0:.0f} s, expand_timesteps={wan.config.expand_timesteps}", flush=True)
    for t in clips:
        t0 = time.time()
        img = Image.open(find(t["image"])).convert("RGB").resize((704, 1280), Image.LANCZOS)
        try:
            frames = wan(image=img, prompt=t["prompt"], negative_prompt=NEG + t.get("avoid", ""), height=1280, width=704,
                         num_frames=t["frames"], num_inference_steps=t.get("steps", 40), guidance_scale=5.0,
                         generator=torch.Generator("cpu").manual_seed(t["seed"])).frames[0]
        except Exception as exc:  # noqa: BLE001 - one failed take must not lose the others (or the download)
            print(f"@@{t['name']} failed: {type(exc).__name__}: {str(exc)[:300]}", flush=True)
            torch.cuda.empty_cache()
            continue
        path = OUT / f"{t['name']}.mp4"
        export_to_video(frames, str(path), fps=24)
        Image.fromarray((np.clip(frames[-1], 0, 1) * 255).astype("uint8")).save(OUT / f"{t['name']}_last.png")
        sh(f"ffmpeg -y -v error -i {path} -vf \"select='not(mod(n\\,4))',scale=176:320,tile=10x2\" -frames:v 1 "
           f"-q:v 3 {OUT / (t['name'] + '_sheet.jpg')}")
        timing[t["name"]] = round(time.time() - t0, 1)
        print(f"@@{t['name']} {timing[t['name']]} s", flush=True)
(OUT / "timing.json").write_text(json.dumps(timing, indent=1))
sh(f"tar -czf {CONTENT / 'out.tgz'} -C {OUT} .")  # one download: --download out.tgz
print("@@done", flush=True)
