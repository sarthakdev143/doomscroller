# Kaggle as compute

Kaggle's free tier runs the jobs the laptop must not run and GitHub Actions can't (the owner's GitHub account is
flagged, so its Actions are paused). Account: `doomscrollerofficial`. Everything on it is private.

Limits we keep: one Kaggle session at a time, poll every 2–3 minutes, GPU only for GPU work and as short as possible
(the free GPU quota is about 30 hours a week; CPU sessions don't count against it).

## Access

A Kaggle API token (`KGAT_...`, Kaggle → Settings → API → Create New Token) goes in `.env.saas` as
`KAGGLE_API_TOKEN`. The kaggle CLI 2.x reads it from the environment; no `kaggle.json` is needed.

```powershell
python -m venv $env:TEMP\kvenv
& $env:TEMP\kvenv\Scripts\python -m pip install kaggle python-dotenv six
```

Run the scripts below with that venv's python (`$env:TEMP\kvenv\Scripts\python`): they call `python -m kaggle`.

## CI: `scripts/kaggle_ci.py`

```powershell
& $env:TEMP\kvenv\Scripts\python scripts/kaggle_ci.py                    # HEAD
& $env:TEMP\kvenv\Scripts\python scripts/kaggle_ci.py --commit team/x    # any commit-ish
```

1. A git bundle of a depth-1 clone of the commit (~37 MB) becomes a new version of the private dataset
   `doomscrollerofficial/doomscroller-src` (version note = the commit), with a `COMMIT` file. A bundle rather than
   `git archive` because some tests read `git rev-parse HEAD`; it is named `src.bin` because Kaggle tries to unpack
   anything that looks like an archive and then never finishes creating the dataset. The script waits until the
   dataset serves this commit's `COMMIT`.
2. Pushes the private CPU kernel `doomscrollerofficial/doomscroller-ci` (internet on), whose code is
   `scripts/kaggle/ci_kernel.py` with the commit filled in. The kernel refuses to test any other commit than that one.
3. The kernel installs ffmpeg and Node 22 if the image lacks them, builds a venv from `requirements-saas.txt` (which
   includes `requirements.txt`) and runs the regression gate: the `node --check` of `app.review_ui.PAGE`,
   `scripts/doctor.py --fix` (a fresh checkout has no `.env` or database yet), `scripts/final_audit.py --offline` and
   `pytest -q -m "not slow"` (the whole suite, `tests/saas` included). It writes `summary.json`, `junit.xml` and one
   log per step.
4. The script polls every 150 s, downloads the output (default: `%TEMP%\kaggle-ci-<sha>`) and prints the summary.
   Exit code 0 only when every step passed.

## GPU image-to-video test: `scripts/kaggle/i2v_kernel.py`

A one-off kernel for trying open image-to-video models on Kaggle's T4. Input: a private dataset with `shots.json`
(`[{"id", "image", "prompt"}]`) and the images, e.g. `doomscrollerofficial/doomscroller-i2v-stills`. It runs
LTX-Video 0.9.5 (2B) and then Wan 2.2 TI2V 5B on every shot (fp16; bf16 if fp16 comes out black), and writes
`<model>/<id>.mp4`, `contact_<model>.jpg` and `results.json` (seconds per clip, load time, peak GPU memory).

Push it by hand from a folder holding `i2v_kernel.py` and this `kernel-metadata.json`, then fetch the output:

```json
{"id": "doomscrollerofficial/doomscroller-i2v", "title": "doomscroller-i2v", "code_file": "i2v_kernel.py",
 "language": "python", "kernel_type": "script", "is_private": true, "enable_gpu": true, "enable_internet": true,
 "dataset_sources": ["doomscrollerofficial/doomscroller-i2v-stills"], "competition_sources": [], "kernel_sources": []}
```

```powershell
& $env:TEMP\kvenv\Scripts\python -m kaggle kernels push -p <folder> --accelerator NvidiaTeslaT4
& $env:TEMP\kvenv\Scripts\python -m kaggle kernels status doomscrollerofficial/doomscroller-i2v
& $env:TEMP\kvenv\Scripts\python -m kaggle kernels output doomscrollerofficial/doomscroller-i2v -p <out>
```

## Colab: `notebooks/colab_i2v.ipynb`

The same image-to-video for a batch, on a Colab A100, run by hand. No Google Drive: input and output are private
Kaggle datasets.

1. Open the notebook in Colab, runtime A100 (High-RAM).
2. Secrets panel (key icon): add `KAGGLE_API_TOKEN` with the `KGAT_` token, notebook access on.
3. Run all.

It downloads `INPUT_DATASET` (`shots.json` + images, same format as above; default
`doomscrollerofficial/doomscroller-i2v-stills`), uses Wan 2.2 I2V A14B when the GPU has ≥ 39 GB and the disk
≥ 130 GB free (the download is 117 GB), else Wan 2.2 TI2V 5B, encodes each clip as H.264 (CRF 20, ~1–2 MB per 3 s
clip) and uploads the clips, `contact.jpg` and `results.json` as a new version of `OUTPUT_DATASET` (default
`doomscrollerofficial/doomscroller-i2v-out`, created on the first run; earlier batches stay in its version history).
The last cell prints the GPU hours and an estimate of the Colab compute units used (`CU_PER_HOUR`, ~11.8 for an
A100; Colab's Resources panel shows the exact rate).

```powershell
& $env:TEMP\kvenv\Scripts\python -m kaggle datasets download doomscrollerofficial/doomscroller-i2v-out -p <out> --unzip
```
