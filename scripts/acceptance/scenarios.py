"""The release-acceptance scenarios. Each drives the app only through its public routes and returns a Scenario.

    main        chunked upload -> quote -> job (clips "auto", a prompt that matches part of the talk, 9:16 + 1:1,
                karaoke captions) -> Shorts with scores and reasons, both formats, captions, B-roll judged or none,
                the package, downloads and signed links, and a ledger settled at exactly the published charge
    no_match    a prompt the talk never covers -> no_match, every credit back, nothing left on disk
    low_balance a balance that pays for the start only -> stops after the Shorts it pays for, says so, charges that
    free        the free tier (small meters) with a few paid credits -> funded by the free meters alone, stops where
                they run out, paid credits untouched
    cancel      canceled while rendering -> everything refunded, no files left behind
    link        a public link on a non-YouTube host the allowlist accepts (skipped with the reason when none works)

A scenario that cannot reach its stop condition (the video held too few moments) is INCONCLUSIVE, never PASS.
"""
from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from harness import (MULTIPLIER, Customer, Scenario, balances, check_clip_quality, check_files, check_formats,
                     check_ledger, check_package, check_signed_links, degradation_notes, expected_charge,
                     gate_allows, leftover_files, start_hold, upload_file_gone)

# The talk (NASA Ames, "NASA Explains the Cold Zone High Above the Tropics", Paul Newman) covers the layers of the
# atmosphere, the cold tropopause and the ozone layer absorbing ultraviolet light. It never mentions food.
PROMPT_MATCH = "how the ozone layer absorbs the Sun's ultraviolet radiation"
PROMPT_NONE = "a recipe for Neapolitan pizza dough"
MAIN_ASPECTS = ["9:16", "1:1"]


@dataclass
class Ctx:
    make_client: Callable[[], object]  # a fresh httpx.Client (own cookie jar) on the app
    seed_user: Callable[..., str]  # (email, *, plan, credits, free, paid) -> user id
    source: Path
    source_s: float
    tick: Callable[[], None]
    engine: str = "clipper"  # clipper | mock (the local harness test)
    part_size: int = 40 * 1024 * 1024
    timeout_s: float = 60 * 60
    data_dir: Optional[Path] = None
    job_meter: Callable[[str], Optional[dict]] = lambda _job_id: None
    link_candidates: list = field(default_factory=list)
    results: dict = field(default_factory=dict)  # scenario name -> {"job", "customer", "user_id"} for evidence

    @property
    def ai(self) -> bool:
        return self.engine == "clipper"


def _email(tag: str) -> str:
    return f"accept-{tag}-{uuid.uuid4().hex[:8]}@example.com"


def _signed_in(ctx: Ctx, tag: str, **seed) -> tuple[Customer, str]:
    email = _email(tag)
    uid = ctx.seed_user(email, **seed)
    cust = Customer(ctx.make_client(), email)
    cust.login()
    return cust, uid


def _upload(sc: Scenario, ctx: Ctx, cust: Customer) -> Optional[dict]:
    info: dict = {}
    try:
        up = cust.chunked_upload(ctx.source, part_size=ctx.part_size, out=info)
    except Exception as exc:  # noqa: BLE001 - recorded, the scenario fails
        sc.check("chunked upload", False, f"{type(exc).__name__}: {exc}")
        return None
    sc.data["upload"] = {k: v for k, v in info.items() if k != "session"}
    sc.check("chunked upload: several parts", info["part_count"] >= 3, info["part_count"])
    dup = info.get("duplicate") or {}
    sc.check("chunked upload: a part sent twice is a duplicate, not a second copy",
             info.get("duplicate_status") == 200 and dup.get("duplicate") is True, dup)
    sc.check("chunked upload: ffprobe-measured duration", abs(float(up.get("duration_s") or 0) - ctx.source_s) < 2.0,
             {"upload": up.get("duration_s"), "probe": ctx.source_s})
    return up


def _start(sc: Scenario, ctx: Ctx, cust: Customer, up: dict, options: dict) -> Optional[dict]:
    r = cust.create_job(upload_id=up["upload_id"], options=options)
    if not sc.check("job created", r.status_code == 201, {"status": r.status_code, "body": r.text[:400]}):
        return None
    return r.json()


AI_WAIT_STAGE = "waiting_ai"  # saas.models.jobs.AI_WAIT_STAGE: back in the queue until the AI has capacity


def _wait(sc: Scenario, ctx: Ctx, cust: Customer, job: dict, **kw) -> Optional[dict]:
    try:
        done, timeline = cust.wait_job(job["id"], timeout_s=ctx.timeout_s, tick=ctx.tick, **kw)
    except Exception as exc:  # noqa: BLE001
        try:
            now = cust.job(job["id"])
        except Exception:  # noqa: BLE001 - the check below records the timeout either way
            now = {}
        if now.get("stage") == AI_WAIT_STAGE:
            # The provider's capacity, not the product: the job is waiting as designed (and says until when).
            sc.check("a job waiting for AI capacity says when it resumes", bool(now.get("resumes_at")), now)
            sc.inconclusive(f"the AI stayed at capacity past the scenario's time limit (resumes {now.get('resumes_at')})")
            return None
        sc.check("job finished in time", False, f"{type(exc).__name__}: {exc}")
        return None
    sc.data["timeline"] = timeline
    sc.data["job"] = {k: v for k, v in done.items() if k != "clips"}
    sc.data["clips"] = done.get("clips") or []
    waits = sum(1 for step in timeline if step.get("stage") == AI_WAIT_STAGE)
    if waits:
        sc.notes.append(f"waited for AI capacity {waits} time(s) and resumed")
    code = (done.get("error") or {}).get("code") if done.get("status") == "failed" else None
    if code == "ai_busy_timeout":
        sc.inconclusive("the AI stayed at capacity for the whole wait; the job failed and was refunded as designed")
    llm = (ctx.job_meter(job["id"]) or {}).get("llm") or {}
    limited = sum(float(v.get("rate_limited") or 0) for v in llm.values())
    if limited:
        sc.notes.append(f"{limited:.0f} AI request(s) met a rate limit and moved to the next model")
    return done


def _meter(sc: Scenario, ctx: Ctx, job_id: str, *, rendered: bool) -> dict:
    meter = ctx.job_meter(job_id) or {}
    sc.data["meter"] = meter
    if not ctx.ai:
        return meter
    llm = meter.get("llm") or {}
    calls = sum(float(v.get("calls") or 0) for v in llm.values())
    failed = sum(float(v.get("failed") or 0) for v in llm.values())
    sc.check("meter: speech-to-text ran", bool(meter.get("stt_seconds")), meter.get("stt_seconds"))
    sc.check("meter: the AI was called", calls > 0, llm)
    sc.check("meter: most AI calls succeeded", calls > 0 and failed <= max(1.0, 0.25 * calls),
             {"calls": calls, "failed": failed})
    if rendered:
        sc.check("meter: clips were rendered", float((meter.get("render") or {}).get("calls") or 0) > 0,
                 meter.get("render"))
    return meter


def _files_gone(sc: Scenario, ctx: Ctx, uid: str, job_id: str, *, keep_out: bool) -> None:
    left = leftover_files(ctx.data_dir, uid, job_id)
    if left is None:
        return
    work = [p for p in left if p.startswith("work/")]
    sc.check("the job's scratch folder (source copy, transcript) is gone", not work, work[:20])
    if not keep_out:
        sc.check("no files left behind for a job with no Shorts", not left, left[:20])
    ups = upload_file_gone(ctx.data_dir, uid)
    sc.check("the uploaded source file is deleted once the job is final", not ups, ups)


def _charge(sc: Scenario, src_s: float, job: dict, durations: list[float], *, hold: Optional[int] = None) -> int:
    finished = round(sum(durations), 2)
    expect = expected_charge(src_s, finished)
    charged = int(job.get("credits_charged") or 0)
    detail = {"source_s": src_s, "finished_s": finished, "expected": expect, "charged": charged,
              "basis": job.get("charge_basis"), "hold": hold}
    if charged != expect and hold is not None and charged == hold and expect > hold:
        # budget.fit keeps a Short that overran its limit by an ending sting (2 s each) inside the hold.
        n = len(durations)
        tol = expected_charge(src_s, max(0.0, finished - 2.0 * n))
        sc.check("charge == the published rule, or the hold when an ending sting overran (2 s per Short)",
                 tol <= hold, {**detail, "within_tolerance": tol <= hold})
        sc.notes.append(f"charged the hold ({hold}) rather than charge_for ({expect}): an ending ran past its limit")
    else:
        sc.check("charge == max(ceil(source min), 3 x ceil(finished min))", charged == expect, detail)
    basis = "finished" if MULTIPLIER * (-(-finished // 60)) > max(1, -(-src_s // 60)) else "source"
    sc.check("charge basis recorded", job.get("charge_basis") == basis, {"expected": basis,
                                                                         "got": job.get("charge_basis")})
    return charged


# ---- 1. the main job --------------------------------------------------------------------------------------------

def main(ctx: Ctx) -> Scenario:
    sc = Scenario("main")
    cust, uid = _signed_in(ctx, "main", plan="creator", credits=100, free=(10, 10), paid=True)
    before = balances(cust)
    sc.data["before"] = before
    up = _upload(sc, ctx, cust)
    if up is None:
        return sc
    src_s = float(up["duration_s"])
    q = up.get("quote") or {}
    sc.data["quote"] = q
    sc.check("quote: the published multiplier", q.get("multiplier") == MULTIPLIER, q.get("multiplier"))
    sc.check("quote: the start price is the first Short at its longest", q.get("credits") == start_hold(src_s, 60),
             {"quote": q.get("credits"), "expected": start_hold(src_s, 60)})
    sc.check("quote: at most one Short per 30 s of source", q.get("clips_max") == min(3, int(src_s // 30)),
             q.get("clips_max"))
    options = {"clips": "auto", "prompt": PROMPT_MATCH, "aspect": list(MAIN_ASPECTS), "caption_style": "karaoke"}
    job = _start(sc, ctx, cust, up, options)
    if job is None:
        return sc
    sc.check("job keeps the options as asked", job["options"].get("clips") == "auto" and
             job["options"].get("aspect") == MAIN_ASPECTS and job["options"].get("caption_style") == "karaoke" and
             job["options"].get("prompt") == PROMPT_MATCH, job["options"])
    start = start_hold(src_s, 60)
    sc.check("job holds what it needs to start", job["credits_reserved"] == start,
             {"reserved": job["credits_reserved"], "expected": start})
    sc.check("a paying customer's job is paid from credits, not the free meters", job["funding"] == "credits",
             job["funding"])
    sc.check("no watermark on a paid plan", job["watermark"] is False, job["watermark"])
    held = balances(cust)
    sc.check("balance drops by the start hold", held["balance"] == before["balance"] - start, held)
    done = _wait(sc, ctx, cust, job)
    if done is None:
        return sc
    ctx.results["main"] = {"job": done, "customer": cust, "user_id": uid}
    if not sc.check("job done", done["status"] == "done", done.get("error")):
        _meter(sc, ctx, done["id"], rendered=False)
        return sc
    clips = done.get("clips") or []
    sc.check("Shorts produced", len(clips) >= 1, len(clips))
    notes = done.get("notes") or []
    sc.check("the job leads with how many moments match the prompt",
             bool(notes) and bool(re.match(r"^\d+ moments? in this video match", notes[0])), notes[:2])
    sc.check("no note of a degraded run (no captions, no transcription, blind AI)", not degradation_notes(notes),
             degradation_notes(notes))
    for clip in clips:
        check_clip_quality(sc, clip, ai=ctx.ai, prompt=True)
        check_formats(sc, clip, MAIN_ASPECTS)
        check_files(sc, cust, clip)
        ev = cust.get(f"/api/clips/{clip['id']}/edit")
        if sc.check(f"clip {clip['id']}: editor view", ev.status_code == 200, ev.status_code):
            view = ev.json()
            sc.data.setdefault("edit_views", {})[clip["id"]] = {k: view.get(k) for k in
                                                               ("options", "cutaways", "beats", "hook", "layout")}
            sc.data["edit_views"][clip["id"]]["words"] = len(view.get("words") or [])
            sc.check(f"clip {clip['id']}: karaoke caption style in the render", (view.get("options") or {})
                     .get("caption_style") == "karaoke", view.get("options"))
            sc.check(f"clip {clip['id']}: word captions present", len(view.get("words") or []) > 0,
                     len(view.get("words") or []))
            if ctx.ai and view.get("cutaways"):
                sc.data.setdefault("broll", {})[clip["id"]] = view.get("cutaways")
        check_package(sc, cust, clip)
        other = [f for f in clip.get("formats") or [] if f["aspect"] != "9:16"]
        for f in other:
            oe = cust.get(f"/api/clips/{f['clip_id']}/edit")
            # team/editor (2026-11-30): every format opens in the editor and re-renders from one edit.
            sc.check(f"clip {f['clip_id']} ({f['aspect']}): opens in the editor", oe.status_code == 200,
                     oe.status_code)
    ids = [c["id"] for c in clips] + [f["clip_id"] for c in clips for f in c.get("formats") or []
                                      if f["clip_id"] != c["id"]]
    listed = cust.get("/api/clips", params={"job_id": done["id"], "limit": 100})
    sc.check("GET /api/clips lists every file, other frames included",
             listed.status_code == 200 and sorted(c["id"] for c in listed.json().get("clips", [])) == sorted(ids),
             {"listed": len(listed.json().get("clips", [])) if listed.status_code == 200 else listed.status_code,
              "expected": len(ids)})
    anon = ctx.make_client()
    check_signed_links(sc, cust, ids[:4], anon_client=anon)
    durations = [float(c.get("duration_s") or 0) for c in clips]
    charged = _charge(sc, src_s, done, durations, hold=int(done.get("credits_reserved") or 0))
    check_ledger(sc, cust.ledger(), done, free=False)
    after = balances(cust)
    sc.data["after"] = after
    sc.check("balance == before - charge", after["balance"] == before["balance"] - charged,
             {"before": before["balance"], "charged": charged, "after": after["balance"]})
    sc.check("the free meters are untouched by a paid job", (after["free_minutes"], after["free_shorts"]) ==
             (before["free_minutes"], before["free_shorts"]), after)
    meter = _meter(sc, ctx, done["id"], rendered=True)
    if ctx.ai:
        cut = sc.data.get("broll") or {}
        images = sum(float(v.get("images") or 0) for v in (meter.get("llm") or {}).values())
        sc.data["broll_cutaways"] = sum(len(v) for v in cut.values())
        if cut:
            sc.check("B-roll was judged by the vision model (a cutaway needs a judge)", images > 0,
                     {"images_sent": images})
            credited = [c["id"] for c in clips if c["id"] in cut and re.search(r"pixabay|pexels",
                                                                               c.get("description") or "", re.I)]
            sc.check("stock footage is credited in the description", sorted(credited) == sorted(cut), credited)
        else:
            sc.notes.append("no B-roll in these Shorts (allowed: no judge or no match means no cutaway)")
    _files_gone(sc, ctx, uid, done["id"], keep_out=True)
    return sc


# ---- 2. a prompt the talk never covers ----------------------------------------------------------------------------

def no_match(ctx: Ctx) -> Scenario:
    sc = Scenario("no_match")
    cust, uid = _signed_in(ctx, "nomatch", plan="creator", credits=100, paid=True)
    before = balances(cust)
    up = _upload(sc, ctx, cust)
    if up is None:
        return sc
    job = _start(sc, ctx, cust, up, {"clips": "auto", "prompt": PROMPT_NONE, "broll": False, "memes": False})
    if job is None:
        return sc
    done = _wait(sc, ctx, cust, job)
    if done is None:
        return sc
    err = done.get("error") or {}
    if err.get("code") == "search_unavailable":
        sc.check("the search ran (search_unavailable means no AI answered)", False, err)
    sc.check("job failed with no_match", done["status"] == "failed" and err.get("code") == "no_match", err)
    sc.check("the message names what was searched for", "pizza" in str(err.get("message") or "").lower(),
             err.get("message"))
    sc.check("nothing charged", int(done.get("credits_charged") or 0) == 0, done.get("credits_charged"))
    sc.check("no clips", not done.get("clips"), len(done.get("clips") or []))
    check_ledger(sc, cust.ledger(), done, free=False)
    sc.check("every credit back", balances(cust)["balance"] == before["balance"],
             {"before": before["balance"], "after": balances(cust)["balance"]})
    _meter(sc, ctx, done["id"], rendered=False)
    _files_gone(sc, ctx, uid, done["id"], keep_out=False)
    return sc


# ---- 3. a balance that runs out ------------------------------------------------------------------------------------

def low_balance(ctx: Ctx) -> Scenario:
    sc = Scenario("low_balance")
    budget = start_hold(ctx.source_s, 60)  # exactly what the job needs to start
    cust, uid = _signed_in(ctx, "low", plan="creator", credits=budget, paid=True)
    sc.data["budget"] = budget
    up = _upload(sc, ctx, cust)
    if up is None:
        return sc
    src_s = float(up["duration_s"])
    # B-roll on: another chance at a cutaway being found, judged and rendered (billing is the same either way).
    job = _start(sc, ctx, cust, up, {"clips": "auto", "max_clip_seconds": 60, "broll": True, "memes": False})
    if job is None:
        return sc
    sc.check("the whole balance is held to start", balances(cust)["balance"] == 0, balances(cust))
    done = _wait(sc, ctx, cust, job)
    if done is None:
        return sc
    ctx.results["low_balance"] = {"job": done, "customer": cust, "user_id": uid}
    if not sc.check("job done", done["status"] == "done", done.get("error")):
        return sc
    clips = done.get("clips") or []
    durations = [float(c.get("duration_s") or 0) for c in clips]
    notes = done.get("notes") or []
    n = len(clips)
    stopped = bool(notes) and notes[0].startswith("Your balance covered")
    if stopped:
        sc.check("the note names the Shorts made", notes[0] == f"Your balance covered {n} Short{'s' if n != 1 else ''}"
                 f", so the job stopped there.", notes[0])
        sc.check("the stop was right: one more Short at its longest would cost more than the balance",
                 not gate_allows(src_s, durations, 60, budget), {"durations": durations, "budget": budget})
        sc.check("and every Short made was affordable when it started",
                 all(gate_allows(src_s, durations[:k], 60, budget) for k in range(n)), durations)
    elif gate_allows(src_s, durations, 60, budget):
        sc.inconclusive(f"the video held only {n} moment(s), so the balance never ran out ({notes[:1]})")
    else:
        sc.inconclusive(f"{n} Short(s) used the balance up exactly as the video ran out of moments ({notes[:1]})")
    charged = _charge(sc, src_s, done, durations, hold=int(done.get("credits_reserved") or 0))
    sc.check("never charged more than the balance", charged <= budget, {"charged": charged, "budget": budget})
    check_ledger(sc, cust.ledger(), done, free=False)
    sc.check("balance == budget - charge", balances(cust)["balance"] == budget - charged, balances(cust))
    _meter(sc, ctx, done["id"], rendered=True)
    return sc


# ---- 4. the free tier ----------------------------------------------------------------------------------------------

FREE_METERS = (10, 2)  # minutes, Shorts: small enough that a 5-minute talk reaches the Shorts meter
FREE_USER_PAID = 3  # paid credits below the start price: they must never be mixed into a free job


def free(ctx: Ctx) -> Scenario:
    sc = Scenario("free")
    cust, uid = _signed_in(ctx, "free", plan="free", credits=FREE_USER_PAID, free=FREE_METERS, paid=False)
    before = balances(cust)
    sc.data["before"] = before
    up = _upload(sc, ctx, cust)
    if up is None:
        return sc
    src_s = float(up["duration_s"])
    start = start_hold(src_s, 60)
    job = _start(sc, ctx, cust, up, {"clips": "auto", "max_clip_seconds": 60, "broll": False, "memes": False})
    if job is None:
        return sc
    sc.check("funded by the free meters", job["funding"] == "free", job["funding"])
    sc.check("free-tier Shorts are watermarked", job["watermark"] is True, job["watermark"])
    sc.check("holds the start from the free meters (minutes and one Short)",
             job["credits_reserved"] == start and job["shorts_reserved"] == 1,
             {"reserved": job["credits_reserved"], "shorts": job["shorts_reserved"], "start": start})
    mid = balances(cust)
    sc.check("paid credits untouched by the free hold", mid["balance"] == before["balance"], mid)
    done = _wait(sc, ctx, cust, job)
    if done is None:
        return sc
    ctx.results["free"] = {"job": done, "customer": cust, "user_id": uid}
    if not sc.check("job done", done["status"] == "done", done.get("error")):
        return sc
    clips = done.get("clips") or []
    n = len(clips)
    durations = [float(c.get("duration_s") or 0) for c in clips]
    notes = done.get("notes") or []
    if notes and notes[0].startswith("Your free tier covered"):
        sc.check("stopped at the free Shorts meter", n == FREE_METERS[1], {"made": n, "meter": FREE_METERS[1]})
        sc.check("the note names the Shorts made", notes[0] == f"Your free tier covered {n} Short{'s' if n != 1 else ''}"
                 f", so the job stopped there.", notes[0])
    elif n < FREE_METERS[1]:
        sc.inconclusive(f"the video held only {n} moment(s), fewer than the free meter's {FREE_METERS[1]} ({notes[:1]})")
    else:
        sc.check("a free job stops at the free meters", False, {"made": n, "notes": notes[:2]})
    charged = _charge(sc, src_s, done, durations, hold=int(done.get("credits_reserved") or 0))
    sc.check("shorts_charged == Shorts kept", int(done.get("shorts_charged") or 0) == n, done.get("shorts_charged"))
    check_ledger(sc, cust.ledger(), done, free=True)
    after = balances(cust)
    sc.data["after"] = after
    sc.check("paid credits never mixed into a free job", after["balance"] == before["balance"], after)
    sc.check("free minutes == before - charge", after["free_minutes"] == before["free_minutes"] - charged, after)
    sc.check("free Shorts == before - Shorts made", after["free_shorts"] == before["free_shorts"] - n, after)
    _meter(sc, ctx, done["id"], rendered=True)
    return sc


# ---- 5. cancel while rendering -------------------------------------------------------------------------------------

def cancel(ctx: Ctx) -> Scenario:
    sc = Scenario("cancel")
    cust, uid = _signed_in(ctx, "cancel", plan="creator", credits=100, paid=True)
    before = balances(cust)
    up = _upload(sc, ctx, cust)
    if up is None:
        return sc
    job = _start(sc, ctx, cust, up, {"clips": "auto", "max_clip_seconds": 60, "broll": False, "memes": False})
    if job is None:
        return sc
    state = {"canceled_at": None}

    def on_poll(j: dict) -> bool:
        if state["canceled_at"] is None and j.get("stage") == "rendering":
            r = cust.post(f"/api/jobs/{j['id']}/cancel", {})
            state["canceled_at"] = {"stage": j.get("stage"), "progress": j.get("progress"), "status": r.status_code,
                                    "cancel_requested": (r.json() or {}).get("cancel_requested")
                                    if r.status_code == 200 else None, "t": round(time.time(), 1)}
        return False

    done = _wait(sc, ctx, cust, job, on_poll=on_poll)
    if done is None:
        return sc
    sc.data["canceled_at"] = state["canceled_at"]
    if state["canceled_at"] is None:
        sc.inconclusive(f"the job ended ({done['status']}) before it reached rendering, so nothing was canceled")
        return sc
    sc.check("cancel accepted while rendering", state["canceled_at"]["status"] == 200 and
             state["canceled_at"]["cancel_requested"] is True, state["canceled_at"])
    sc.check("job canceled", done["status"] == "canceled", {"status": done["status"], "error": done.get("error")})
    sc.check("nothing charged", int(done.get("credits_charged") or 0) == 0, done.get("credits_charged"))
    listed = cust.get("/api/clips", params={"job_id": done["id"]})
    sc.check("no clips listed", listed.status_code == 200 and not listed.json().get("clips"),
             listed.json() if listed.status_code == 200 else listed.status_code)
    check_ledger(sc, cust.ledger(), done, free=False)
    sc.check("every credit back", balances(cust)["balance"] == before["balance"], balances(cust))
    _files_gone(sc, ctx, uid, done["id"], keep_out=False)
    return sc


# ---- 6. a public link ----------------------------------------------------------------------------------------------

def link(ctx: Ctx) -> Scenario:
    sc = Scenario("link")
    if not ctx.link_candidates:
        sc.skip("no link candidates configured")
        return sc
    cust, uid = _signed_in(ctx, "link", plan="creator", credits=100, paid=True)
    before = balances(cust)
    chosen, tried = None, []
    for url in ctx.link_candidates:
        r = cust.post("/api/jobs/estimate", {"url": url, "clips": 1, "max_clip_seconds": 30})
        body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        tried.append({"url": url, "status": r.status_code, "ok": body.get("ok"),
                      "error": body.get("error") or body.get("reason"), "message": body.get("message"),
                      "duration_s": body.get("duration_s"), "title": body.get("title"), "credits": body.get("credits")})
        if r.status_code == 200 and body.get("ok") and 30 <= float(body.get("duration_s") or 0) <= 15 * 60:
            chosen = (url, body)
            break
    sc.data["estimates"] = tried
    if chosen is None:
        sc.skip("no allowed non-YouTube link could be estimated from the runner: "
                + "; ".join(f"{t['url']} -> {t['status']} {t['error'] or ''} {t['message'] or ''}".strip()
                            for t in tried))
        return sc
    url, est = chosen
    sc.check("estimate: start price == hand-computed", est.get("credits") == start_hold(float(est["duration_s"]), 30),
             {"estimate": est.get("credits"), "expected": start_hold(float(est["duration_s"]), 30)})
    r = cust.create_job(source_url=url, options={"clips": 1, "max_clip_seconds": 30, "broll": False, "memes": False})
    if not sc.check("link job created", r.status_code == 201, {"status": r.status_code, "body": r.text[:300]}):
        return sc
    done = _wait(sc, ctx, cust, r.json())
    if done is None:
        return sc
    ctx.results["link"] = {"job": done, "customer": cust, "user_id": uid}
    if not sc.check("link job done", done["status"] == "done", done.get("error")):
        check_ledger(sc, cust.ledger(), done, free=False)
        sc.check("a failed link job charges nothing", balances(cust)["balance"] == before["balance"], balances(cust))
        return sc
    clips = done.get("clips") or []
    for clip in clips:
        check_clip_quality(sc, clip, ai=ctx.ai, prompt=False)
        check_files(sc, cust, clip)
    durations = [float(c.get("duration_s") or 0) for c in clips]
    charged = _charge(sc, float(done["source"]["duration_s"] or est["duration_s"]), done, durations,
                      hold=int(done.get("credits_reserved") or 0))
    check_ledger(sc, cust.ledger(), done, free=False)
    sc.check("balance == before - charge", balances(cust)["balance"] == before["balance"] - charged, balances(cust))
    _meter(sc, ctx, done["id"], rendered=True)
    return sc


ALL = {"main": main, "no_match": no_match, "low_balance": low_balance, "free": free, "cancel": cancel, "link": link}
