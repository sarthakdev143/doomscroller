"""The motion-spike sample Shorts (docs/saas/motion-spike.md).

Scripts are written once by the AI chain and committed under app/motion/samples/, so the render (GitHub Actions,
.github/workflows/motion-spike.yml) needs no keys and spends no AI call:

    $env:SHOWCASE_ENV_FILE = "<repo>/.env.saas"     # dev AI keys; the owner's .env is refused
    python scripts/motion_samples.py --scripts       # one AI call per missing sample script
    python scripts/motion_samples.py OUT_DIR [name ...]   # render (MOTION_PYTHON names the Kokoro/Playwright venv)
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "showcase"))
import envload  # noqa: E402  (sets DOOMSCROLLER_ENV_FILE="" before app.* is imported)

envload.load()

from app.motion import script as scripts  # noqa: E402
from app.motion.pipeline import render  # noqa: E402

SAMPLES = {
    "ranking_en": ("ranking", "the richest people in history, adjusted for inflation", "en", "dramatic"),
    "ranking_hi": ("ranking", "दुनिया की सबसे ऊँची इमारतें", "hi", "curious"),
    "ranking_mr": ("ranking", "जगातील सर्वात उंच इमारती", "mr", "curious"),
    "facts_en": ("facts", "what would happen if the Moon disappeared", "en", "curious"),
    "facts_en2": ("facts", "why your phone battery dies faster in the cold", "en", "funny"),
    "sizes_en": ("sizes", "how big is a blue whale really", "en", "curious"),
    "barrace_en": ("barrace", "the most populous countries, 1950 to 2023", "en", "dramatic"),
    "map_en": ("map", "how big countries really are, without the map lying", "en", "curious"),
    "timeline_en": ("timeline", "the space race, from Sputnik to the James Webb telescope", "en", "inspiring"),
    "globe_en": ("globe", "the most extreme places on Earth", "en", "dramatic"),
    "globe_mr": ("globe", "पृथ्वीवरची टोकाची ठिकाणं", "mr", "dramatic"),
}
FIXTURES = Path(__file__).resolve().parents[1] / "app" / "motion" / "samples"

if __name__ == "__main__":
    if sys.argv[1:2] == ["--scripts"]:
        FIXTURES.mkdir(parents=True, exist_ok=True)
        for name, (template, topic, lang, tone) in SAMPLES.items():
            path = FIXTURES / f"{name}.json"
            if not path.is_file():
                got = scripts.write(template, topic, lang, tone)
                print(name, "ok" if got else "NO SCRIPT", flush=True)
                if got:
                    path.write_text(json.dumps(got, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        sys.exit(0)
    out = Path(sys.argv[1])
    for name in sys.argv[2:] or SAMPLES:
        template, topic, lang, tone = SAMPLES[name]
        (out / name).mkdir(parents=True, exist_ok=True)
        shutil.copyfile(FIXTURES / f"{name}.json", out / name / "script.json")
        print(render(template, topic, lang, tone, out / name), flush=True)
