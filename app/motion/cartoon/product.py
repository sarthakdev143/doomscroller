"""The product's way into the cartoon Short: a checked story script in, drawn by app.motion.cartoon.short, for the
same report the Remotion engine gives (pipeline.render_script). The script's narration is planned against the
cartoon's own catalog, or the board it already carries is used as is, so the review and the render never disagree."""
import json
from pathlib import Path

from . import short


def board_for(script: dict) -> dict:
    """The cartoon board for a checked story script: the board it already carries (the review saw exactly it),
    else its narration directed and storyboarded against the cartoon catalog. Raises ValueError when the
    planner gives nothing usable."""
    if isinstance(script.get("board"), dict):
        return script["board"]
    from .. import story

    lines = [s["say"] for s in script.get("scenes") or []]
    if not lines:
        raise ValueError("the script has no narration")
    plan = story.direct(lines, str(script.get("title") or ""), short.CATALOG,
                        seconds=int(script.get("seconds") or 42))
    if plan is None:
        raise ValueError("the cartoon planner gave no usable shot plan")
    board = story.storyboard(plan, short.CATALOG)
    if board is None:
        raise ValueError("the cartoon planner gave no usable storyboard")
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
    report = short.render(board, out_dir)
    video = out_dir / "short.mp4"
    thumb = out_dir / "thumb.jpg"
    from app.clipper.media import run_ffmpeg

    run_ffmpeg(["-ss", "1.2", "-i", str(video), "-frames:v", "1", "-q:v", "3", str(thumb)])
    step("rendering", 0.95)
    return {"video": str(video), "thumbnail": str(thumb), "duration": report["seconds"],
            "board": str(out_dir / "board.json")}
