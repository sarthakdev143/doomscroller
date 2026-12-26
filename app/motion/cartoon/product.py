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
                              "camera": sh.get("camera") or "push_in", "acts": acts,
                              "props": [p for p in (sh.get("props") or []) if isinstance(p, str)],
                              "gags": gags, "strike": sh.get("strike"), "shows": sh.get("shows") or ""})
            phrases.append({"sees": scene["say"], "shots": shots})
    return {"phrases": phrases}


def board_for(script: dict) -> dict:
    """The cartoon board for a checked story script: the board it already carries (the review saw exactly it), else
    its own shot plan bridged to the cartoon catalog. Raises ValueError when it has no usable shots, or when the
    script names anything the cartoon cannot draw (place, cast kind, action, prop) — checked here, before TTS
    is spent, never silently closest-matched into a different picture (2026-12-26/27)."""
    if isinstance(script.get("board"), dict):
        board = script["board"]
    else:
        from .. import story

        if not script.get("scenes") or not script.get("cast"):
            raise ValueError("the script has no shot plan to draw")
        _require_cartoon_drawable({}, script)  # name the field first: the zip script's office/laptop/type
        board = story.clean_board(_reply(script), script, short.CATALOG)
        if board is None:
            raise ValueError("the script's shots do not fit the cartoon: it names a place, person, action or "
                             "prop the cartoon cannot draw")
    _require_cartoon_drawable(board, script)
    return board


def _require_cartoon_drawable(board: dict, script: dict) -> None:
    """Every place, cast kind, action, expression, focus, size, camera, gag and prop the board/script names
    must exist in the cartoon catalog (a carried board is checked too — unknown focus/size would KeyError
    mid-render in short.py after TTS spend)."""
    cat = short.CATALOG
    bad: set[str] = set()
    places = set(cat["places"])
    lines = board.get("lines") if isinstance(board, dict) else []
    shots = [sh for ln in (lines or []) if isinstance(ln, dict) for ph in ln.get("phrases", [])
             for sh in ph.get("shots", []) if isinstance(sh, dict)]
    bad |= {f"place '{ln.get('place')}'" for ln in (lines or []) if isinstance(ln, dict)
            and ln.get("place") not in places}
    bad |= {f"place '{sh.get('place')}'" for sh in shots if sh.get("place") not in places}
    cast = (board.get("cast") if isinstance(board, dict) else None) or script.get("cast") or {}
    if not isinstance(cast, dict):
        cast = {}
    kinds = {str(v.get("model", "")).removeprefix("mpfb:") for v in cast.values() if isinstance(v, dict)}
    bad |= {f"cast kind '{k}'" for k in kinds if k not in cat["people"] and k not in cat["animals"]}
    bad |= {f"action '{a[0]}'" for sh in shots for a in (sh.get("acts") or {}).values()
            if isinstance(a, (list, tuple)) and a and a[0] not in cat["actions"]}
    bad |= {f"expression '{a[1]}'" for sh in shots for a in (sh.get("acts") or {}).values()
            if isinstance(a, (list, tuple)) and len(a) > 1 and a[1] not in cat["expressions"]}
    bad |= {f"focus '{sh.get('focus')}'" for sh in shots if sh.get("focus") not in cat["focus"]}
    bad |= {f"size '{sh.get('size')}'" for sh in shots if sh.get("size") not in cat["sizes"]}
    bad |= {f"camera '{sh.get('camera')}'" for sh in shots if sh.get("camera") not in cat["moves"]}
    bad |= {f"gag '{g}'" for sh in shots for g in sh.get("gags", []) if g not in cat["gags"]}
    bad |= {f"prop '{p}'" for sh in shots for p in sh.get("props", []) if not isinstance(p, str) or p not in cat["props"]}
    for sc in script.get("scenes") or []:
        if not isinstance(sc, dict):
            continue
        if sc.get("place") is not None and sc.get("place") not in places:
            bad.add(f"place '{sc.get('place')}'")
        for sh in sc.get("shots") or []:
            if not isinstance(sh, dict):
                continue
            if sh.get("action") not in cat["actions"]:
                bad.add(f"action '{sh.get('action')}'")
            if sh.get("expression") not in cat["expressions"]:
                bad.add(f"expression '{sh.get('expression')}'")
            for p in sh.get("props") or []:
                if not isinstance(p, str) or p not in cat["props"]:
                    bad.add(f"prop '{p}'")
    if bad:
        raise ValueError(f"the cartoon cannot draw {', '.join(sorted(bad))}")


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
