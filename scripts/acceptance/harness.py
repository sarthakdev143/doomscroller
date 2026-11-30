"""Release acceptance harness: drive the SaaS app through its public routes, the way a customer does.

Library for ``scripts/acceptance/e2e.py`` (the real app, ``scripts/saas_serve.py``, with the real clipper and real
AI on a GitHub runner) and for ``tests/saas/test_acceptance_harness.py`` (the same scenario code against TestClient
and MockEngine, so a harness mistake is caught locally before it spends an AI run).

Nothing here imports ``saas`` or ``app`` at module level: the caller sets the SAAS_* environment first. Expected
charges are computed by hand from the published rule (max(ceil(source minutes), 3 x ceil(finished minutes))), never by
importing the code under test.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

PASSWORD = "Acceptance-Horse-Battery-42"
CSRF = "acceptancecsrf0123456789abcdef"
FINAL = ("done", "failed", "canceled")
MULTIPLIER = 3  # SAAS_FINISHED_MINUTE_MULTIPLIER as published (docs/saas/pricing.md); checked against the quote


# ---- the published price rule, by hand ------------------------------------------------------------------------

def expected_charge(source_s: float, finished_s: float, multiplier: int = MULTIPLIER) -> int:
    """max(ceil(source minutes), N x ceil(finished minutes)), at least 1 source minute."""
    src = max(1, math.ceil(float(source_s) / 60.0))
    fin = multiplier * math.ceil(float(finished_s) / 60.0) if multiplier > 0 and finished_s > 0 else 0
    return max(src, fin)


def start_hold(source_s: float, max_clip_seconds: int, multiplier: int = MULTIPLIER) -> int:
    """What a job reserves to start: its first Short at its longest (never longer than the video)."""
    return expected_charge(source_s, min(float(max_clip_seconds), max(1.0, float(source_s))), multiplier)


def gate_allows(source_s: float, made: list[float], max_clip_seconds: int, budget_minutes: int,
                multiplier: int = MULTIPLIER) -> bool:
    """Would the per-Short gate start one more Short after ``made`` (durations) with ``budget_minutes`` in all?"""
    longest = min(float(max_clip_seconds), max(1.0, float(source_s)))
    return expected_charge(source_s, sum(made) + max(1.0, longest), multiplier) <= budget_minutes


# ---- results ----------------------------------------------------------------------------------------------------

@dataclass
class Scenario:
    name: str
    status: str = "PASS"  # PASS | FAIL | INCONCLUSIVE | SKIPPED
    checks: list = field(default_factory=list)
    data: dict = field(default_factory=dict)
    notes: list = field(default_factory=list)

    def check(self, name: str, ok: bool, detail: Any = None) -> bool:
        self.checks.append({"check": name, "ok": bool(ok), "detail": detail})
        if not ok and self.status not in ("FAIL",):
            self.status = "FAIL"
        return bool(ok)

    def inconclusive(self, why: str) -> None:
        self.notes.append(why)
        if self.status == "PASS":
            self.status = "INCONCLUSIVE"

    def skip(self, why: str) -> None:
        self.notes.append(why)
        self.status = "SKIPPED"

    def as_dict(self) -> dict:
        return {"name": self.name, "status": self.status, "checks": self.checks, "notes": self.notes,
                "data": self.data}


# ---- a signed-in customer -----------------------------------------------------------------------------------------

class Customer:
    """One signed-in browser: session cookie from /auth/login, the double-submit CSRF cookie and header."""

    def __init__(self, client, email: str, *, password: str = PASSWORD):
        self.c = client
        self.email = email
        self.password = password

    # -- plumbing
    @property
    def h(self) -> dict:
        return {"X-CSRF-Token": CSRF}

    def login(self) -> dict:
        self.c.cookies.clear()
        body = {"email": self.email, "password": self.password, "fp": uuid.uuid4().hex,
                "ts": int(time.time() * 1000) - 5000, "website": ""}
        r = self.c.post("/auth/login", json=body)
        if r.status_code != 200 or not r.json().get("ok"):
            raise RuntimeError(f"login failed for {self.email}: {r.status_code} {r.text[:300]}")
        # No domain: http.cookiejar never returns a cookie set for "127.0.0.1" or "testserver" by name (it compares
        # against ".127.0.0.1" / "testserver.local"); an empty domain goes with every request to this app.
        self.c.cookies.set("csrf", CSRF)
        return r.json()

    def get(self, path: str, **kw):
        return self.c.get(path, **kw)

    def post(self, path: str, json_body: Any = None, **kw):
        return self.c.post(path, json=json_body, headers={**self.h, **kw.pop("headers", {})}, **kw)

    def me(self) -> dict:
        r = self.c.get("/api/me")
        r.raise_for_status()
        return r.json()

    def ledger(self) -> list[dict]:
        r = self.c.get("/api/billing/ledger", params={"limit": 100})
        r.raise_for_status()
        return r.json().get("entries") or []

    def job(self, job_id: str) -> dict:
        r = self.c.get(f"/api/jobs/{job_id}")
        r.raise_for_status()
        return r.json()

    # -- uploads
    def chunked_upload(self, path: Path, *, part_size: int, out: Optional[dict] = None) -> dict:
        """The new-job page's way: a session, every part with its sha256 (in reverse order: any order is allowed),
        one part sent twice (must be a duplicate, not a second copy), then complete with every part's hash."""
        size = path.stat().st_size
        r = self.post("/api/uploads/sessions", {"name": path.name, "size": size, "part_size": part_size})
        if r.status_code != 201:
            raise RuntimeError(f"upload session refused: {r.status_code} {r.text[:300]}")
        s = r.json()
        sid, count, psize = s["upload_session_id"], int(s["part_count"]), int(s["part_size"])
        hashes: list[str] = [""] * count
        replies = []
        with path.open("rb") as fh:
            for n in reversed(range(count)):
                fh.seek(n * psize)
                data = fh.read(psize)
                digest = hashlib.sha256(data).hexdigest()
                hashes[n] = digest
                pr = self.c.put(f"/api/uploads/sessions/{sid}/parts/{n}", content=data,
                                headers={**self.h, "X-Part-SHA256": digest, "Content-Type": "application/octet-stream"})
                if pr.status_code != 200:
                    raise RuntimeError(f"part {n} refused: {pr.status_code} {pr.text[:300]}")
                replies.append(pr.json())
            # The same part again (a retry after a lost answer): accepted as a duplicate, nothing overwritten.
            fh.seek(0)
            data = fh.read(psize)
            dup = self.c.put(f"/api/uploads/sessions/{sid}/parts/0", content=data,
                             headers={**self.h, "X-Part-SHA256": hashes[0], "Content-Type": "application/octet-stream"})
        cr = self.post(f"/api/uploads/sessions/{sid}/complete", {"parts_sha256": hashes})
        if cr.status_code != 201:
            raise RuntimeError(f"complete refused: {cr.status_code} {cr.text[:300]}")
        up = cr.json()
        if out is not None:
            out.update({"session": s, "part_count": count, "part_size": psize,
                        "duplicate_status": dup.status_code,
                        "duplicate": (dup.json() if dup.headers.get("content-type", "").startswith("application/json")
                                      else None),
                        "upload": up})
        return up

    # -- jobs
    def create_job(self, *, upload_id: Optional[str] = None, source_url: Optional[str] = None,
                   options: Optional[dict] = None):
        body: dict = {"options": options or {}}
        if upload_id:
            body["upload_id"] = upload_id
        if source_url:
            body["source_url"] = source_url
        return self.post("/api/jobs", body)

    def wait_job(self, job_id: str, *, timeout_s: float, tick: Callable[[], None],
                 on_poll: Optional[Callable[[dict], bool]] = None) -> tuple[dict, list]:
        """Poll until the job is final. ``on_poll(job)`` may return True to stop waiting early (e.g. to cancel).
        Returns (job, stage timeline)."""
        deadline = time.monotonic() + timeout_s
        timeline: list = []
        last = None
        while True:
            job = self.job(job_id)
            key = (job["status"], job["stage"])
            if key != last:
                timeline.append({"t": round(time.time(), 1), "status": job["status"], "stage": job["stage"],
                                 "progress": job.get("progress")})
                last = key
            if job["status"] in FINAL:
                return job, timeline
            if on_poll is not None and on_poll(job):
                return job, timeline
            if time.monotonic() > deadline:
                raise TimeoutError(f"job {job_id} not final after {timeout_s:.0f}s (last {key})")
            tick()


# ---- checks shared by every scenario --------------------------------------------------------------------------------

def job_entries(entries: list[dict], job_id: str) -> list[dict]:
    return [e for e in entries if e.get("job_id") == job_id]


def check_ledger(sc: Scenario, entries: list[dict], job: dict, *, free: bool) -> None:
    """One finalisation per job; the holds net out to exactly the charge (paid credits) or the free meters' use."""
    rows = job_entries(entries, job["id"])
    finals = [e for e in rows if e.get("kind") in ("settle", "release")]
    sc.data.setdefault("ledger", rows)
    sc.check("ledger: exactly one settlement or release for the job", len(finals) == 1,
             [e.get("kind") for e in rows])
    charged = int(job.get("credits_charged") or 0)
    paid = sum(int(e.get("amount") or 0) for e in rows)
    free_m = sum(int(e.get("free_minutes") or 0) for e in rows)
    free_s = sum(int(e.get("free_shorts") or 0) for e in rows)
    if free:
        sc.check("ledger: a free job never touches paid credits", all(int(e.get("amount") or 0) == 0 for e in rows),
                 paid)
        sc.check("ledger: free minutes used == credits_charged", -free_m == charged, {"free_minutes": free_m,
                                                                                       "charged": charged})
        sc.check("ledger: free Shorts used == shorts_charged", -free_s == int(job.get("shorts_charged") or 0),
                 {"free_shorts": free_s, "shorts_charged": job.get("shorts_charged")})
    else:
        sc.check("ledger: paid holds net to exactly the charge (holds released)", -paid == charged,
                 {"net_paid": paid, "charged": charged})
        sc.check("ledger: a paid job never touches the free meters", free_m == 0 and free_s == 0,
                 {"free_minutes": free_m, "free_shorts": free_s})


def leftover_files(data_dir: Optional[Path], user_id: str, job_id: str) -> Optional[list[str]]:
    """Files under the job's folder (None when the data dir is not on this machine)."""
    if data_dir is None:
        return None
    jdir = Path(data_dir) / user_id / "jobs" / job_id
    if not jdir.exists():
        return []
    return sorted(p.relative_to(jdir).as_posix() for p in jdir.rglob("*") if p.is_file())


def upload_file_gone(data_dir: Optional[Path], user_id: str) -> Optional[list[str]]:
    """Source files still in the user's uploads folder (hidden session folders excluded)."""
    if data_dir is None:
        return None
    up = Path(data_dir) / user_id / "uploads"
    if not up.exists():
        return []
    return sorted(p.name for p in up.iterdir() if p.is_file() and not p.name.startswith("."))


_RULE_TITLE = re.compile(r"(?:\s-\s+part\s+\d+$)|(?:^Clip\s+\d+$)", re.IGNORECASE)


def ai_title(title: str) -> bool:
    """A title an AI wrote, not the rule fallback ("<source> - part N", "Clip N")."""
    return bool(str(title or "").strip()) and not _RULE_TITLE.search(str(title).strip())


def degradation_notes(notes: list[str]) -> list[str]:
    bad = ("transcription failed", "cannot look at pictures", "no captions")
    return [n for n in notes or [] if any(b in str(n).lower() for b in bad)]


def check_clip_quality(sc: Scenario, clip: dict, *, ai: bool, prompt: bool) -> None:
    """The honest score and an AI's own title on every Short (a silent fallback to rules still looks green)."""
    cid = clip["id"]
    score = clip.get("score")
    parts = clip.get("score_parts") or {}
    sc.check(f"clip {cid}: score 0-100", isinstance(score, int) and 0 <= score <= 100, score)
    sc.check(f"clip {cid}: score reason", bool(str(clip.get("score_reason") or "").strip()), clip.get("score_reason"))
    if ai:
        sc.check(f"clip {cid}: score_parts.story measured (the AI judged it)", parts.get("story") is not None, parts)
        sc.check(f"clip {cid}: title written by the AI", ai_title(clip.get("title")), clip.get("title"))
    if prompt:
        sc.check(f"clip {cid}: score_parts.relevance measured (prompt job)", parts.get("relevance") is not None,
                 parts)


def check_formats(sc: Scenario, clip: dict, aspects: list[str]) -> None:
    got = [f.get("aspect") for f in clip.get("formats") or []]
    sc.check(f"clip {clip['id']}: one file per format, first first", got == aspects, got)


def check_files(sc: Scenario, cust: Customer, clip: dict) -> None:
    """Every format of the clip streams and downloads through the signed-in routes."""
    for f in clip.get("formats") or []:
        r = cust.get(f["download_url"])
        ok = r.status_code == 200 and len(r.content) > 1000
        sc.check(f"clip {f['clip_id']} ({f['aspect']}): download", ok,
                 {"status": r.status_code, "bytes": len(r.content), "type": r.headers.get("content-type")})
        t = cust.get(f["thumbnail_url"])
        sc.check(f"clip {f['clip_id']} ({f['aspect']}): thumbnail", t.status_code == 200 and len(t.content) > 10,
                 {"status": t.status_code, "bytes": len(t.content)})


def check_package(sc: Scenario, cust: Customer, clip: dict) -> dict:
    r = cust.get(f"/api/clips/{clip['id']}/package")
    if not sc.check(f"clip {clip['id']}: publish package", r.status_code == 200, r.status_code):
        return {}
    pkg = r.json()
    yt = (pkg.get("platforms") or {}).get("youtube_shorts") or {}
    ig = (pkg.get("platforms") or {}).get("instagram_reels") or {}
    tt = (pkg.get("platforms") or {}).get("tiktok") or {}
    sc.check(f"clip {clip['id']}: YouTube title <= 100", 0 < len(yt.get("title") or "") <= 100, yt.get("title"))
    sc.check(f"clip {clip['id']}: YouTube description has #Shorts and <= 5000",
             "#shorts" in str(yt.get("description") or "").lower() and len(yt.get("description") or "") <= 5000,
             len(yt.get("description") or ""))
    tags = yt.get("tags") or []
    sc.check(f"clip {clip['id']}: YouTube tags <= 15 and <= 500 chars", len(tags) <= 15 and
             sum(len(t) for t in tags) <= 500, tags)
    sc.check(f"clip {clip['id']}: Reels and TikTok captions", bool(ig.get("caption")) and bool(tt.get("caption")),
             None)
    sc.check(f"clip {clip['id']}: suggested posting times", len(yt.get("suggested_times") or []) == 3, None)
    z = cust.get(f"/api/clips/{clip['id']}/package.zip")
    names = []
    if z.status_code == 200:
        import io
        import zipfile

        try:
            names = zipfile.ZipFile(io.BytesIO(z.content)).namelist()
        except zipfile.BadZipFile:
            names = ["<bad zip>"]
    sc.check(f"clip {clip['id']}: package.zip with the video and every platform's text",
             z.status_code == 200 and any(n.endswith(".mp4") for n in names) and "package.json" in names
             and "youtube_shorts.txt" in names, names)
    return pkg


def check_signed_links(sc: Scenario, cust: Customer, clip_ids: list[str], *, anon_client) -> None:
    """An API key's signed links work with no session and no key (what a customer's script or MCP client gets)."""
    r = cust.post("/api/keys", {"name": "acceptance", "scopes": ["jobs:read", "clips:read"]})
    if not sc.check("API key created", r.status_code == 201, r.status_code):
        return
    raw = r.json().get("key") or r.json().get("secret") or r.json().get("raw")
    if not sc.check("API key secret returned once", bool(raw), sorted(r.json().keys())):
        return
    for cid in clip_ids:
        lr = cust.c.get(f"/api/v1/clips/{cid}/links", headers={"Authorization": f"Bearer {raw}"})
        if not sc.check(f"clip {cid}: signed links", lr.status_code == 200, lr.status_code):
            continue
        links = lr.json()
        for kind in ("video_url", "download_url", "thumbnail_url"):
            url = links.get(kind) or ""
            parts = urlsplit(url)
            fr = anon_client.get(parts.path + ("?" + parts.query if parts.query else ""))
            sc.check(f"clip {cid}: signed {kind} works without a session", fr.status_code == 200 and
                     len(fr.content) > 10, {"status": fr.status_code, "bytes": len(fr.content)})
        bad = anon_client.get(urlsplit(links.get("video_url") or "").path + "?exp=1&sig=bad")
        sc.check(f"clip {cid}: a forged signature is refused", bad.status_code in (401, 403, 404), bad.status_code)


def balances(cust: Customer) -> dict:
    me = cust.me()
    return {"balance": int(me.get("balance") or 0), "free_minutes": int((me.get("free") or {}).get("minutes") or 0),
            "free_shorts": int((me.get("free") or {}).get("shorts") or 0)}


def write_json(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
