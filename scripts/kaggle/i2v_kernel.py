"""The doomscroller-i2v kernel: image-to-video on Kaggle's free GPU (T4). Pushed by hand, see docs/kaggle.md.

Input: a dataset with shots.json ([{"id", "image", "prompt"}], images next to it). For each model in MODELS it makes
one ~2.5 s 9:16 clip per shot, times it, and writes /kaggle/working/<model>/<id>.mp4, contact_<model>.jpg (first,
middle and last frame of every clip) and results.json. Each model runs in fp16 (T4 tensor cores); if the first clip
comes out NaN/black it reloads in bf16. A model that fails is recorded and the next one still runs.
"""
import gc
import json
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path

subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-U", "diffusers", "transformers", "accelerate",
                "sentencepiece", "ftfy", "imageio", "imageio-ffmpeg"], check=True)

import imageio  # noqa: E402
import numpy as np  # noqa: E402
import torch  # noqa: E402
from PIL import Image  # noqa: E402

OUT = Path("/kaggle/working")
BUDGET_SECONDS = 3 * 3600  # stop starting new clips after this; Kaggle's own cap is 12 h
NEGATIVE = ("worst quality, low quality, blurry, jittery, distorted, deformed, melting, morphing, static, still picture, "
            "extra limbs, fused fingers, text, watermark, subtitles")
started = time.time()


def ltx(dtype):
    from diffusers import LTXConditionPipeline
    from diffusers.pipelines.ltx.pipeline_ltx_condition import LTXVideoCondition

    pipe = LTXConditionPipeline.from_pretrained("Lightricks/LTX-Video-0.9.5", torch_dtype=dtype)
    pipe.enable_model_cpu_offload()
    pipe.vae.enable_tiling()

    def gen(image, prompt):  # 480x864 is 9:16 within LTX's /32 grid; 65 frames = 2.7 s at 24 fps
        image = image.resize((480, 864), Image.LANCZOS)
        return pipe(conditions=[LTXVideoCondition(image=image, frame_index=0)], prompt=prompt,
                    negative_prompt=NEGATIVE, width=480, height=864, num_frames=65, num_inference_steps=40,
                    guidance_scale=3.0, generator=torch.Generator("cpu").manual_seed(7), output_type="np").frames[0]
    return pipe, gen, 24


def wan(dtype):
    from diffusers import AutoencoderKLWan, WanImageToVideoPipeline

    repo = "Wan-AI/Wan2.2-TI2V-5B-Diffusers"
    vae = AutoencoderKLWan.from_pretrained(repo, subfolder="vae", torch_dtype=torch.float32)
    pipe = WanImageToVideoPipeline.from_pretrained(repo, vae=vae, torch_dtype=dtype)
    pipe.enable_model_cpu_offload()
    pipe.vae.enable_tiling()

    def gen(image, prompt):  # 480x832 is 9:16 on Wan 2.2's /32 grid; 61 frames = 2.5 s at 24 fps
        image = image.resize((480, 832), Image.LANCZOS)
        return pipe(image=image, prompt=prompt, negative_prompt=NEGATIVE, width=480, height=832, num_frames=61,
                    num_inference_steps=40, guidance_scale=5.0, generator=torch.Generator("cpu").manual_seed(7),
                    output_type="np").frames[0]
    return pipe, gen, 24


MODELS = {"ltx-0.9.5": ltx, "wan2.2-ti2v-5b": wan}


def bad(frames):
    return not np.isfinite(frames).all() or float(np.nan_to_num(frames).std()) < 0.01


def to_uint8(frames):
    return (np.clip(np.nan_to_num(frames), 0, 1) * 255).astype(np.uint8)


def contact(rows, path):
    tiles = [[Image.fromarray(f[i]).resize((180, 324)) for i in (0, len(f) // 2, len(f) - 1)] for f in rows]
    sheet = Image.new("RGB", (180 * 3, 324 * len(tiles)))
    for r, row in enumerate(tiles):
        for c, tile in enumerate(row):
            sheet.paste(tile, (180 * c, 324 * r))
    sheet.save(path, quality=88)


def main():
    shots_file = next(Path("/kaggle/input").rglob("shots.json"))
    shots = json.loads(shots_file.read_text())
    results = {"gpu": torch.cuda.get_device_name(0), "torch": torch.__version__, "models": {}}
    for name, build in MODELS.items():
        info = results["models"][name] = {"clips": []}
        folder = OUT / name
        folder.mkdir(exist_ok=True)
        rows = []
        try:
            for dtype in (torch.float16, torch.bfloat16):
                t = time.time()
                pipe, gen, fps = build(dtype)
                info.update(dtype=str(dtype), load_seconds=round(time.time() - t, 1))
                t = time.time()
                first = gen(Image.open(shots_file.parent / shots[0]["image"]).convert("RGB"), shots[0]["prompt"])
                if not bad(first):
                    break
                info["fp16_failed"] = True
                del pipe, gen
                gc.collect()
                torch.cuda.empty_cache()
            else:
                raise RuntimeError("NaN/black output in fp16 and bf16")
            for i, shot in enumerate(shots):
                if i:
                    if time.time() - started > BUDGET_SECONDS:
                        info["skipped_for_budget"] = [s["id"] for s in shots[i:]]
                        break
                    t = time.time()
                    first = gen(Image.open(shots_file.parent / shot["image"]).convert("RGB"), shot["prompt"])
                seconds = round(time.time() - t, 1)
                frames = to_uint8(first)
                with imageio.get_writer(folder / f"{shot['id']}.mp4", fps=fps, codec="libx264", quality=None,
                                        pixelformat="yuv420p", ffmpeg_params=["-crf", "20"]) as writer:
                    for frame in frames:
                        writer.append_data(frame)
                rows.append(frames)
                info["clips"].append({"id": shot["id"], "seconds": seconds, "frames": len(frames),
                                      "size": list(frames.shape[1:3])})
                print(name, shot["id"], seconds, "s", flush=True)
            contact(rows, OUT / f"contact_{name}.jpg")
        except Exception:  # noqa: BLE001 - record it and still try the next model
            info["error"] = traceback.format_exc()[-3000:]
            print(info["error"], flush=True)
        info["peak_gpu_gb"] = round(torch.cuda.max_memory_allocated() / 2**30, 1)
        torch.cuda.reset_peak_memory_stats()
        pipe = gen = None
        gc.collect()
        torch.cuda.empty_cache()
        shutil.rmtree(Path.home() / ".cache" / "huggingface", ignore_errors=True)  # the next model needs the disk
        (OUT / "results.json").write_text(json.dumps(results, indent=2))
    results["seconds"] = round(time.time() - started, 1)
    (OUT / "results.json").write_text(json.dumps(results, indent=2))
    print(json.dumps(results, indent=2))


main()
