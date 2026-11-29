"""The owner's channel pipeline on the same runners (CLIP_RENDER_BACKEND=gha): only render_moment moves.

A session of app/clipper/remote.py dispatches through the shared dispatcher (origin "owner"), the runner's own code
(render/gha/run_job.py, with a stubbed renderer) takes each clip through the SaaS app's /_render/v1 API, and the
clip lands at the path the local render would write, with the plan the local render would return. Every failure
renders here instead. GitHub is the fake from render_fixtures; nothing reaches the network."""
from __future__ import annotations

import importlib.util
import io
from contextlib import nullcontext
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest

from core_fixtures import core  # noqa: F401
from render_fixtures import TARGETS, gha  # noqa: F401

RUN_JOB = Path(__file__).resolve().parents[2] / "render" / "gha" / "run_job.py"


@pytest.fixture(scope="module")
def rj():
    spec = importlib.util.spec_from_file_location("render_run_job_owner", RUN_JOB)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def owner(gha, tmp_path, monkeypatch):
    from app.clipper import remote
    from app.config import settings

    content = tmp_path / "content"
    for sub in ("long", "broll", "memes", "music", "sfx/trending"):
        (content / sub).mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(settings, "content_dir", str(content))
    monkeypatch.setattr(settings, "clip_render_backend", "gha")
    monkeypatch.setattr(settings, "clip_shared_cache_dir", "")
    monkeypatch.setattr(settings, "clip_sfx_pack_dir", "")
    monkeypatch.setattr(remote, "_booted", True)  # the suite configured saas already
    monkeypatch.setattr(remote, "_fonts", lambda: (None, None))
    files = {"source": content / "long" / "talk.mp4", "stock": content / "broll" / "px-1.mp4",
             "meme": content / "memes" / "giphy-1.gif", "track": content / "music" / "bed.mp3",
             "sting": content / "sfx" / "trending" / "bruh.mp3", "pop": content / "sfx" / "pop.wav"}
    for name, p in files.items():
        p.write_bytes(name.encode() * 50)
    return files


def _inputs(files):
    from app.clipper.broll import StockClip
    from app.clipper.edit import Beat, Cutaway, EditPlan, MemeOverlay, Reaction
    from app.clipper.media import MediaInfo
    from app.clipper.memes import MemeClip
    from app.clipper.moments import Moment
    from app.clipper.signals import Signals
    from app.clipper.transcribe import Word

    words = [Word("money", 10.0, 10.4, 0.9), Word("talks", 10.5, 11.0)]
    edit = EditPlan(words=words, segments=[(10.0, 11.0), (12.0, 20.0)], beats=[Beat(10.2, "$5", "stat")], speed=1.05,
                    cutaways=[Cutaway(12.5, 1.5, "cash", StockClip("px-1", str(files["stock"]), 9.0, "Ana", "u", 2.0,
                                                                   "pixabay"), subject="cash")],
                    meme_overlays=[MemeOverlay(15.0, 1.2, MemeClip("giphy-1", str(files["meme"]), "lol", "giphy"),
                                               mood="funny", sound="impact")],
                    reactions=[Reaction(15.0, "funny", True, ("funny", "a", "b"))], payoff_at=18.0, tail_room=1.25)
    signals = Signals(30.0, np.arange(30.0), np.ones(30), np.zeros(30), np.full(30, 0.5), np.ones(30), [3.0, 9.5])
    return (MediaInfo(30.0, 1920, 1080, 30.0, True), signals,
            Moment(10.0, 20.0, title="Money talks", hook="Wait", tags=("money", "tips"), sound="bruh", kind="speech"),
            words, {"edit": edit, "creator": "Chan", "music": files["track"], "captions": True,
                    "source_captioned": False, "brand": "@me", "sting": str(files["sting"]), "language": "en"})


def _plan(duration=19.5):
    from app.clipper.render import ClipPlan

    return ClipPlan([(10.0, 20.0)], duration, True, 1080, "0", False, "1", True, has_sfx=True, music="/x/bed.mp3",
                    tail=1.2)


def _runner_once(rj, client, gha, *, renderer, log: io.StringIO, out: dict):
    """A hook for Session.on_wait: the first time it runs, the runner's own code takes the waiting clip (in this
    thread: the in-memory database is one connection), renders it with `renderer` and reports."""
    from saas.render import tokens

    def hook():
        if out.get("ran"):
            return
        out["ran"] = True
        sent = gha.dispatches[-1]
        out["rc"] = rj.run(ticket=sent["inputs"]["ticket"], key=tokens.ticket_key_secret(sent["target"]),
                           repo=sent["target"], environ={}, http_factory=lambda url: nullcontext(client),
                           say=rj.Say(log), sleep=lambda s: None, owner_renderer=renderer, owner_poll=0,
                           owner_max_requests=1)

    return hook


def _session(local):
    from app.clipper import remote

    return remote.Session(local, poll_s=0.01, beat_s=3600)


def test_codec_round_trips_render_inputs_and_ships_only_allowed_files(owner):
    from app.clipper import remote_codec

    info, signals, moment, words, kw = _inputs(owner)
    sent = {}

    def ref(path):
        sent[path] = f"a{len(sent)}"
        return sent[path]

    data = remote_codec.encode({"info": info, "signals": signals, "moment": moment, "words": words, "kwargs": kw}, ref)
    assert str(owner["stock"]) in sent and str(owner["meme"]) in sent and str(owner["track"]) in sent
    assert "impact" not in sent and str(owner["source"]) not in sent
    import json

    back = remote_codec.decode(json.loads(json.dumps(data)), {v: k for k, v in sent.items()})
    assert back["moment"] == moment and back["words"] == words and back["info"] == info
    assert back["kwargs"]["edit"].cutaways[0].clip == kw["edit"].cutaways[0].clip
    assert back["kwargs"]["edit"].reactions == kw["edit"].reactions and back["kwargs"]["music"] == owner["track"]
    assert np.array_equal(back["signals"].motion, signals.motion) and back["signals"].cuts == signals.cuts
    with pytest.raises(remote_codec.CodecError):
        remote_codec.decode({"__dc__": "Popen", "f": {}})
    with pytest.raises(remote_codec.CodecError):
        remote_codec.encode(object())


def test_an_owner_clip_renders_on_the_runner_and_lands_where_a_local_one_would(rj, client, core, saas_db, owner, gha,
                                                                               tmp_path):
    from app.clipper.render import ClipPlan
    from saas.jobs import storage
    from saas.models.render import RenderDispatch, RenderRequest

    info, signals, moment, words, kw = _inputs(owner)
    seen = {}

    def renderer(source, info_, signals_, moment_, words_, out_path, **kwargs):
        from app.config import settings

        seen.update(source=Path(source).read_bytes(), moment=moment_, words=words_, kw=kwargs, info=info_,
                    pack=sorted(p.relative_to(settings.clip_sfx_pack_dir).as_posix()
                                for p in Path(settings.clip_sfx_pack_dir).rglob("*") if p.is_file()))
        assert Path(kwargs["edit"].cutaways[0].clip.path).read_bytes() == owner["stock"].read_bytes()
        assert Path(kwargs["sting"]).read_bytes() == owner["sting"].read_bytes()
        Path(out_path).write_bytes(b"rendered-on-the-runner" * 100)
        return _plan()

    local_calls = []
    session = _session(lambda *a, **k: local_calls.append(a))
    log, ran = io.StringIO(), {}
    session.on_wait = _runner_once(rj, client, gha, renderer=renderer, log=log, out=ran)
    out_path = owner["source"].parent.parent / "clips" / "youtube_abc" / "10_20.mp4"
    plan = session.render_moment(str(owner["source"]), info, signals, moment, words, str(out_path), **kw)
    assert ran["rc"] == 0, log.getvalue()
    assert isinstance(plan, ClipPlan) and plan.duration == 19.5 and plan.tail == 1.2 and plan.has_sfx
    assert out_path.read_bytes() == b"rendered-on-the-runner" * 100 and not local_calls
    assert seen["source"] == owner["source"].read_bytes() and seen["moment"] == moment and seen["words"] == words
    assert seen["info"] == info and seen["kw"]["brand"] == "@me" and seen["kw"]["captions"] is True
    assert seen["kw"]["music"].suffix == ".mp3" and seen["kw"]["edit"].tail_room == 1.25
    assert seen["pack"] == ["pop.wav", "trending/bruh.mp3"]  # the sound pack, in its own folders
    d = saas_db.query(RenderDispatch).filter(RenderDispatch.origin == "owner").one()
    assert d.user_id == "_owner" and d.code_ref
    spool = storage.user_dir("_owner") / d.job_id
    session.close()
    saas_db.expire_all()
    assert saas_db.get(RenderDispatch, d.id).state == "closed"
    assert saas_db.query(RenderRequest).filter(RenderRequest.dispatch_id == d.id).one().state == "done"
    assert not spool.exists()  # nothing of the owner's stays in the SaaS data folder
    for private in ("Money talks", "rt1.", "app.example"):
        assert private not in log.getvalue()


def test_no_runner_renders_here(core, saas_db, owner, gha):
    for t in TARGETS:
        gha.dispatch_fail[t] = (403, {"message": "blocked"}, {})
    info, signals, moment, words, kw = _inputs(owner)
    local_calls = []
    session = _session(lambda *a, **k: (local_calls.append(k), _plan(18.0))[1])
    plan = session.render_moment(str(owner["source"]), info, signals, moment, words, "/tmp/x.mp4", **kw)
    assert plan.duration == 18.0 and local_calls and session.dead
    session.render_moment(str(owner["source"]), info, signals, moment, words, "/tmp/y.mp4", **kw)
    assert len(local_calls) == 2 and len([c for c in gha.calls if c[0] == "POST"]) == 6  # 3 targets x 2 tokens, once
    session.close()


def test_a_render_error_on_the_runner_is_a_media_error_here(rj, client, core, saas_db, owner, gha):
    from app.clipper.media import MediaError

    info, signals, moment, words, kw = _inputs(owner)

    def renderer(*a, **k):
        raise MediaError("ffmpeg could not read the B-roll")

    session = _session(lambda *a, **k: pytest.fail("rendered locally"))
    session.on_wait = _runner_once(rj, client, gha, renderer=renderer, log=io.StringIO(), out={})
    with pytest.raises(MediaError) as err:
        session.render_moment(str(owner["source"]), info, signals, moment, words, "/tmp/z.mp4", **kw)
    assert "B-roll" in str(err.value) and not session.dead  # produce_clip retries without the extras, remotely
    session.close()


def test_a_runner_crash_on_one_clip_renders_it_and_the_rest_here(rj, client, core, saas_db, owner, gha):
    info, signals, moment, words, kw = _inputs(owner)

    def renderer(*a, **k):
        raise RuntimeError("out of disk")

    local_calls = []
    session = _session(lambda *a, **k: (local_calls.append(1), _plan(16.0))[1])
    session.on_wait = _runner_once(rj, client, gha, renderer=renderer, log=io.StringIO(), out={})
    plan = session.render_moment(str(owner["source"]), info, signals, moment, words, "/tmp/u.mp4", **kw)
    assert plan.duration == 16.0 and local_calls == [1] and session.dead
    session.close()


def test_a_runner_that_never_starts_falls_back_here(core, saas_db, owner, gha):
    from saas.models.render import RenderDispatch
    from saas.render import dispatcher

    info, signals, moment, words, kw = _inputs(owner)
    local_calls = []
    session = _session(lambda *a, **k: (local_calls.append(1), _plan(17.0))[1])

    def monitor_gives_up():  # what the monitor does once the pickup window passes
        saas_db.expire_all()
        d = saas_db.query(RenderDispatch).filter(RenderDispatch.origin == "owner").one()
        dispatcher.to_fallback(saas_db, d, "not_picked_up")

    session.on_wait = monitor_gives_up
    plan = session.render_moment(str(owner["source"]), info, signals, moment, words, "/tmp/w.mp4", **kw)
    assert plan.duration == 17.0 and local_calls == [1] and session.dead
    session.close()
    saas_db.expire_all()
    assert saas_db.query(RenderDispatch).filter(RenderDispatch.origin == "owner").one().state == "closed"


def test_files_outside_the_shared_folders_never_leave(core, saas_db, owner, gha, tmp_path):
    info, signals, moment, words, kw = _inputs(owner)
    secret = tmp_path / "elsewhere" / "id_rsa.mp3"
    secret.parent.mkdir()
    secret.write_bytes(b"private")
    kw["music"] = secret
    local_calls = []
    session = _session(lambda *a, **k: (local_calls.append(1), _plan())[1])
    session.render_moment(str(owner["source"]), info, signals, moment, words, "/tmp/v.mp4", **kw)
    assert local_calls == [1] and session.dead
    from saas.models.render import RenderRequest

    assert saas_db.query(RenderRequest).count() == 0
    session.close()


def test_the_monitor_keeps_a_beating_owner_session_and_drops_a_silent_one(core, saas_db, owner, gha):
    from saas.common import utcnow
    from saas.jobs.engine import MockEngine
    from saas.jobs.worker import Worker
    from saas.models.render import RenderDispatch
    from saas.render import dispatcher
    from saas.render.monitor import Monitor

    from app.clipper import remote

    session = remote.Session(lambda *a, **k: None, poll_s=0.02, beat_s=3600)
    session._start(str(owner["source"]))
    Monitor(holder="m").tick()
    saas_db.expire_all()
    d = saas_db.get(RenderDispatch, session.dispatch_id)
    assert d.state == "dispatched" and d.origin == "owner"  # no customer job, and still kept
    dispatcher.to_fallback(saas_db, d, "not_picked_up")
    assert dispatcher.run_fallback(Worker(engine=MockEngine())) is False  # customer workers never take it
    d = saas_db.get(RenderDispatch, session.dispatch_id)
    d.state, d.owner_seen_at = "dispatched", utcnow() - timedelta(minutes=11)
    saas_db.commit()
    Monitor(holder="m").tick()
    saas_db.expire_all()
    assert saas_db.get(RenderDispatch, session.dispatch_id).state == "abandoned"
    session.close()


def test_saas_environment_resolves_the_saas_apps_own_paths(tmp_path):
    from app.clipper import remote

    env = tmp_path / "saas" / ".env.saas"
    env.parent.mkdir()
    env.write_text("SAAS_SECRET_KEY=x\nSAAS_DATA_DIR=saas_data\nOTHER=1\n", encoding="utf-8")
    values = remote.saas_environment(env)
    assert values["SAAS_DATABASE_URL"] == "sqlite:///" + (env.parent / "saas.db").resolve().as_posix()
    assert Path(values["SAAS_DATA_DIR"]) == (env.parent / "saas_data").resolve()
    assert set(values) == {"SAAS_ENV_FILE", "SAAS_DATABASE_URL", "SAAS_DATA_DIR"}  # never a secret
    env.write_text(f"SAAS_DATABASE_URL=sqlite:///{(tmp_path / 'abs.db').as_posix()}\n", encoding="utf-8")
    assert remote.saas_environment(env)["SAAS_DATABASE_URL"].endswith("abs.db")


def test_settings_snapshot_carries_render_settings_and_no_secrets(owner, monkeypatch):
    from app.clipper import remote
    from app.config import settings

    monkeypatch.setattr(settings, "clip_layout", "fill")
    snap = remote.settings_snapshot()
    assert snap["clip_layout"] == "fill" and "brand_name" in snap
    assert not [k for k in snap if any(w in k for w in ("key", "token", "secret", "_dir", "_path"))]
    assert "clip_render_backend" not in snap and "clip_font" not in snap


_RENDER_MODULES = ("app/clipper/render.py", "app/clipper/captions.py", "app/clipper/sfx.py", "app/clipper/faces.py",
                   "app/clipper/timeline.py", "app/clipper/media.py", "app/transformers/fonts.py")
# Set on the runner itself (run_job.render_owner's `fixed`), or the runner's own business.
_RUNNER_SETS = {"clip_font", "clip_sfx_pack_dir", "content_path", "content_dir", "transform_caption_font"}
_RUNNER_OWN = {"ffmpeg_threads"}


def test_every_setting_the_render_reads_reaches_the_runner(owner):
    """A render setting the snapshot misses would make remote clips quietly differ from local ones."""
    import re

    from app.clipper import remote

    root = Path(__file__).resolve().parents[2]
    read = set()
    for module in _RENDER_MODULES:
        text = (root / module).read_text(encoding="utf-8")
        read |= set(re.findall(r"settings\.([a-z_][a-z0-9_]*)", text))
        read |= set(re.findall(r"getattr\(settings, \"([a-z_][a-z0-9_]*)\"", text))
    snap = remote.settings_snapshot()
    missing = sorted(n for n in read if n not in snap and n not in _RUNNER_SETS and n not in _RUNNER_OWN)
    assert not missing, f"render settings the runner would not get: {missing}"


def test_boot_finds_the_saas_apps_files_and_exports_no_secret(tmp_path):
    """The owner app's process is not the test suite: _boot() must point saas.* at the SaaS app's database and
    data folder from its env file, and leave no secret in this process's environment for children to inherit."""
    import os
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[2]
    env_file = tmp_path / "saasroot" / ".env.saas"
    env_file.parent.mkdir()
    env_file.write_text("SAAS_SECRET_KEY=boot-secret-0123456789-0123456789-0123\nSAAS_GHA_TOKEN=ghp_bootsecret\n"
                        "SAAS_DATA_DIR=data\n", encoding="utf-8")
    code = (
        "import os, sys\n"
        "from app.config import settings\n"
        "settings.clip_render_saas_env_file = sys.argv[1]\n"
        "from app.clipper import remote\n"
        "remote._boot()\n"
        "from saas import db\n"
        "from saas.config import settings as s\n"
        "from saas.render.config import render_settings as r\n"
        "print(db.engine.url.database)\n"
        "print(s.data_dir)\n"
        "print(len(s.secret_key), r.gha_token == 'ghp_bootsecret')\n"
        "print(any('boot-secret' in v or 'ghp_bootsecret' in v for v in os.environ.values()))\n"
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("SAAS_")}
    env["DOOMSCROLLER_ENV_FILE"] = ""
    out = subprocess.run([sys.executable, "-c", code, str(env_file)], cwd=str(root), env=env, capture_output=True,
                         text=True, timeout=180)
    assert out.returncode == 0, out.stderr[-2000:]
    lines = out.stdout.strip().splitlines()
    assert Path(lines[0]) == (env_file.parent / "saas.db").resolve()
    assert Path(lines[1]) == (env_file.parent / "data").resolve()
    assert lines[2] == "38 True" and lines[3] == "False"  # read from the file, never exported


@pytest.mark.slow
def test_a_decoded_request_renders_with_the_real_renderer(tmp_path):
    """The real render_moment accepts what the codec rebuilds from relocated files (CI's slow tier)."""
    import json
    import shutil
    import subprocess

    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        pytest.skip("ffmpeg/ffprobe not on PATH")
    from app.clipper import remote_codec
    from app.clipper.broll import StockClip
    from app.clipper.edit import Cutaway, EditPlan
    from app.clipper.media import probe
    from app.clipper.moments import Moment
    from app.clipper.render import render_moment
    from app.clipper.signals import analyse
    from app.clipper.transcribe import Word

    def make(path, seconds, size="1280x720"):
        subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                        f"testsrc2=size={size}:rate=25:duration={seconds}", "-f", "lavfi", "-i",
                        f"sine=frequency=300:duration={seconds}", "-c:v", "libx264", "-preset", "ultrafast",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", str(path)], check=True, capture_output=True)
        return path

    here = tmp_path / "laptop"
    here.mkdir()
    source = make(here / "source.mp4", 20)
    stock = make(here / "stock.mp4", 6, "1080x1920")
    info = probe(str(source))
    signals = analyse(str(source), info)
    words = [Word(t, 2.0 + i * 0.5, 2.4 + i * 0.5) for i, t in enumerate("this is the moment that matters most".split())]
    edit = EditPlan(words=words, segments=[(2.0, 5.6)],
                    cutaways=[Cutaway(3.0, 1.2, "city", StockClip("px", str(stock), 6.0, "Ana", "u", 0.5, "pixabay"))])
    moment = Moment(2.0, 5.6, hook="Watch", kind="speech")
    sent = {}

    def ref(path):
        sent[path] = f"f{len(sent)}"
        return sent[path]

    data = json.loads(json.dumps(remote_codec.encode(
        {"info": info, "signals": signals, "moment": moment, "words": words, "kwargs": {"edit": edit}}, ref)))
    there = tmp_path / "runner"
    there.mkdir()
    assets = {}
    for path, aid in sent.items():
        assets[aid] = str(there / f"{aid}.mp4")
        shutil.copy(path, assets[aid])
    (here / "stock.mp4").unlink()  # the runner has only its own copies
    args = remote_codec.decode(data, assets)
    out = there / "clip.mp4"
    plan = render_moment(str(source), args["info"], args["signals"], args["moment"], args["words"], str(out),
                         **args["kwargs"])
    got = probe(str(out))
    assert (got.width, got.height) == (1080, 1920) and abs(got.duration - plan.duration) < 0.5
    back = remote_codec.decode(json.loads(json.dumps(remote_codec.encode(plan))))
    assert back.duration == plan.duration and back.segments == plan.segments
