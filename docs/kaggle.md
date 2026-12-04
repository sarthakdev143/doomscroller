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

Measured on 2026-12-04 (commit 8d44654): node check, doctor, final audit and pytest all green; pytest 4,316 passed,
5 skipped, 0 failed in 16 min 12 s; the whole run took 19.5 min from upload to summary. Kaggle's own python is 3.13
with a broken `ensurepip`, so the kernel builds its venv with `uv` on Python 3.12.

Kaggle GPUs (T4 only now; P100 retired) queued for 75 minutes on the one test we ran, so GPU work goes to Colab.

## Colab GPU jobs: `scripts/colab_job.py`

Runs one Python script on a rented Colab GPU with the official Colab CLI (`google-colab-cli`, signed in on the
laptop), brings files back and always releases the machine.

```powershell
python scripts/colab_job.py job.py --gpu L4 --upload input.json --env HF_TOKEN `
    --download out/result.json --out $env:TEMP\job --max-minutes 90
```

- One machine at a time: it refuses to start while the account has any Colab assignment.
- The job runs detached on the VM (log in `/content/job.log`), polled every 150 s, so a dropped connection or a laptop
  DNS hiccup does not kill it (both happened with a plain `colab exec`).
- `--env NAME` copies a variable from the laptop's environment, so a secret is never on a command line.
- Always tears down: `colab stop`, releases every assignment, prints `colab usage` (check "Active assignments: 0").
- Rates (compute units/hour): T4 ~1.3, L4 2.73, G4 (96 GB) ~9.6. Prefer L4; G4 only for jobs that need > 24 GB.
- Upload to `/content/<name>` only: the Colab contents API answers 500 for a folder that does not exist yet.