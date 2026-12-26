"""The product's way into the cartoon Short: a checked story script in, drawn by app.motion.cartoon.short, for the
same report the Remotion engine gives (pipeline.render_script). The script's own shot plan is bridged to the cartoon's
catalog with no AI call at render time, so what the customer reviewed is what is drawn."""
import json
import re
from pathlib import Path

from . import short


def _norm(word: object) -> str:
    return re.sub(r"[^a-z0-9]", "", str(word or "").lower())


def _by_phrase(shots: list, texts: list) -> list:
    """The scene's shots split over its phrases: each shot joins the phrase its cut_on word is in (a phrase with none
    of its own draws the one before it), so a shot is never repeated in the next phrase."""
    if not shots:
        return [[] for _ in texts]
    words = [[_norm(w) for w in text.split()] for text in texts]
    groups = [[] for _ in texts]
    at = 0
    for sh in shots:
        cut = _norm(sh.get("cut_on"))
        at = next((i for i in range(at, len(texts)) if cut and cut in words[i]), at)
        groups[at].append(sh)
    for i, group in enumerate(groups):
        if not group:
            groups[i] = [groups[i - 1][-1] if i and groups[i - 1] else shots[0]]
    return groups

# What a shot's action adds to its gags, so a run kicks dust and a blow gets its impact frame without a second planner.
_ACTION_GAGS = {"run": ("speed_lines", "dust_cloud"), "flee": ("speed_lines", "dust_cloud"),
                "sprint_off": ("speed_lines", "dust_cloud"), "walk": ("dust_cloud",), "fall": ("stars",),
                "slap_fire": ("smoke",), "pour": ("splash",), "shock": ("stars",)}


def _reply(script: dict) -> dict:
    """The storyboard reply the script's own shots already imply: one entry per phrase, its shots in order."""
    from .. import story

    phrases = []
    for scene in script.get("scenes") or []:
        texts = story.phrases(scene["say"])
        for text, mine in zip(texts, _by_phrase(scene.get("shots") or [], texts)):
            shots = []
            for sh in mine:
                who = str(sh.get("subject") or "").lower()
                acts = {who: [sh.get("action") or "idle", sh.get("expression") or "neutral"]}
                for other in sh.get("others") or []:
                    if isinstance(other, dict) and other.get("who"):
                        acts[str(other["who"]).lower()] = [other.get("action") or "idle",
                                                           other.get("expression") or "neutral"]
                gags = list(_ACTION_GAGS.get(sh.get("action"), ()))
                if sh.get("strike"):
                    gags += [g for g in ("impact_frame", "speed_lines") if g not in gags]
                shots.append({"cut_on": sh.get("cut_on"), "place": sh.get("place") or scene["place"],
                              "subject": who, "focus": "body", "size": sh.get("size") or "medium",
                              "camera": sh.get("camera") or "push_in", "acts": acts, "props": [],
                              "gags": gags, "strike": sh.get("strike"), "shows": sh.get("shows") or ""})
            phrases.append({"sees": scene["say"], "shots": shots})
    return {"phrases": phrases}


def board_for(script: dict) -> dict:
    """The cartoon board for a checked story script: the board it already carries (the review saw exactly it), else
    its own shot plan bridged to the cartoon catalog. Raises ValueError when it has no usable shots, or when any
    line/shot names a place the cartoon has no set for — checked here, before TTS is spent (2026-12-26)."""
    if isinstance(script.get("board"), dict):
        board = script["board"]
    else:
        from .. import story

        if not script.get("scenes") or not script.get("cast"):
            raise ValueError("the script has no shot plan to draw")
        board = story.clean_board(_reply(script), script, short.CATALOG)
        if board is None:
            raise ValueError("the script's shots do not fit the cartoon")
    places = set(short.CATALOG["places"])
    bad = sorted({ln.get("place") for ln in board.get("lines", []) if ln.get("place") not in places}
                 | {sh.get("place") for ln in board.get("lines", []) for ph in ln.get("phrases", [])
                    for sh in ph.get("shots", []) if sh.get("place") not in places})
    if bad:
        raise ValueError(f"the cartoon has no set for place(s): {', '.join(str(b) for b in bad)}")
    return board


def render_script(script: dict, lang: str, tone: str, out_dir: Path, *, voice: str = "", watermark_text: str = "",
                  on_stage=None) -> dict:
    """pipeline.render_script's contract, drawn as a 2D cartoon: -> {"video", "thumbnail", "duration", "board"}.
    English only: the cartoon's voice and captions are English, so anything else stays with the 3D film."""
    if lang != "en":
        raise ValueError(f"the cartoon speaks English only; {lang} goes through the 3D film")
    step = on_stage or (lambda stage, progress: None)
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    board = board_for(script)
    (out_dir / "board.json").write_text(json.dumps(board, indent=1, ensure_ascii=False), encoding="utf-8")
    step("rendering", 0.1)
    report = short.render(board, out_dir, voice=voice)
    video = out_dir / "short.mp4"
    thumb = out_dir / "thumb.jpg"
    from app.clipper.media import run_ffmpeg

    run_ffmpeg(["-ss", "1.2", "-i", str(video), "-frames:v", "1", "-q:v", "3", str(thumb)])
    step("rendering", 0.95)
    return {"video": str(video), "thumbnail": str(thumb), "duration": report["seconds"],
            "board": str(out_dir / "board.json")}
