"""The browser half of chunked uploads (saas/web/static/js/chunked-upload.js), run under node against an in-memory
stand-in for the server's protocol: bounded parallel parts, retries, a stall and its resume, pause, picking an
unfinished upload back up after a reload (and not someone else's file of the same size), a server that lost a part,
a fatal conflict, and the speed and time-left arithmetic. Plus the page wiring the new-job template depends on."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
JS = ROOT / "saas" / "web" / "static" / "js"
NODE = shutil.which("node")

SPEC = textwrap.dedent(r"""
    import assert from "node:assert/strict";
    import { createHash } from "node:crypto";
    import * as u from "./chunked-upload.js";

    const BASE = "/api/uploads/sessions";
    const sha = (buf) => createHash("sha256").update(buf).digest("hex");
    const bytes = (n, seed) => { const b = Buffer.alloc(n); for (let i = 0; i < n; i += 1) b[i] = (i * 31 + seed) & 255; return b; };
    const tick = () => new Promise((r) => setTimeout(r, 1));
    const aborted = () => Object.assign(new Error("Upload cancelled."), { code: "aborted" });
    const apiError = (status, code) => Object.assign(new Error(code), { status, code });
    const sleepFast = (ms, signal) => new Promise((resolve, reject) => {
      if (signal && signal.aborted) return reject(aborted());
      setTimeout(resolve, 1);
    });

    // The server's protocol, in memory (saas/jobs/chunked.py): sessions, parts checked by size and hash, complete.
    function server({ partSize = 1000 } = {}) {
      const sessions = new Map();
      const s = { sessions, puts: [], inflight: 0, maxInflight: 0, failPut: null, failComplete: null, creates: 0,
        hold: null, completes: 0 };
      const view = (x) => ({ upload_session_id: x.id, name: x.name, size_bytes: x.size, part_size: x.partSize,
        part_count: Math.ceil(x.size / x.partSize), state: x.state, max_parallel: 3,
        received: [...x.parts.entries()].sort((a, b) => a[0] - b[0]).map(([n, h]) => ({ n, size_bytes: Math.min(x.size, (n + 1) * x.partSize) - n * x.partSize, sha256: h })),
        received_bytes: [...x.parts.keys()].reduce((t, n) => t + Math.min(x.size, (n + 1) * x.partSize) - n * x.partSize, 0),
        upload: x.upload || null });
      s.json = async (method, path, body) => {
        await tick();
        if (path === BASE && method === "GET") return { sessions: [...sessions.values()].filter((x) => x.state === "open").map(view) };
        if (path === BASE && method === "POST") {
          // As the server does: the same file started again reuses its empty session (matched on the server's name).
          const empty = [...sessions.values()].find((x) => x.state === "open" && x.raw === body.name && x.size === body.size && !x.parts.size);
          if (empty) return view(empty);
          s.creates += 1;
          const x = { id: `ups_${s.creates}`, raw: body.name, name: u.cleanName(body.name), size: body.size, partSize, parts: new Map(), state: "open" };
          sessions.set(x.id, x);
          return view(x);
        }
        const m = path.match(/^\/api\/uploads\/sessions\/([^/]+)(\/complete)?$/);
        const x = sessions.get(m[1]);
        if (!x) throw apiError(404, "not_found");
        if (method === "GET") return view(x);
        if (method === "DELETE") { x.state = "aborted"; return { ok: true }; }
        s.completes += 1;
        const err = s.failComplete && s.failComplete(x);
        if (err) throw err;
        const want = Math.ceil(x.size / x.partSize);
        if (x.parts.size !== want) throw apiError(409, "parts_missing");
        assert.deepEqual(body.parts_sha256, [...Array(want).keys()].map((n) => x.parts.get(n)), "hashes in part order");
        x.state = "complete";
        x.upload = { upload_id: `upl_${x.id}`, duration_s: 90, credits: 2 };
        return x.upload;
      };
      s.put = async (path, blob, headers, onProgress, signal) => {
        const [, id, n] = path.match(/^\/api\/uploads\/sessions\/([^/]+)\/parts\/(\d+)$/);
        const x = sessions.get(id);
        s.inflight += 1;
        s.maxInflight = Math.max(s.maxInflight, s.inflight);
        try {
          await tick();
          if (s.hold) await s.hold(Number(n), signal);
          if (signal.aborted) throw aborted();
          onProgress(Math.floor(blob.size / 2));
          s.puts.push(Number(n));
          const err = s.failPut && s.failPut(Number(n));
          if (err) throw err;
          const buf = Buffer.from(await blob.arrayBuffer());
          const at = Number(n) * x.partSize;
          assert.equal(buf.length, Math.min(x.size, at + x.partSize) - at, "exact part size");
          assert.equal(headers["X-Part-SHA256"], sha(buf), "the hash travels with the part");
          if (x.parts.has(Number(n)) && x.parts.get(Number(n)) !== sha(buf)) throw apiError(409, "part_conflict");
          x.parts.set(Number(n), sha(buf));
          onProgress(blob.size);
          return { n: Number(n), sha256: sha(buf) };
        } finally {
          s.inflight -= 1;
        }
      };
      return s;
    }

    const upload = (file, srv, extra = {}) => u.createUpload({ file, transport: srv, base: BASE, sleep: sleepFast,
      random: () => 0.5, ...extra });

    // ---- pure helpers -----------------------------------------------------------------------------------
    assert.deepEqual(u.partPlan(2500, 1000), [{ n: 0, start: 0, end: 1000 }, { n: 1, start: 1000, end: 2000 }, { n: 2, start: 2000, end: 2500 }]);
    assert.deepEqual(u.partPlan(1000, 1000), [{ n: 0, start: 0, end: 1000 }]);
    assert.equal(u.backoffMs(1, 0, () => 0.5), 1000);
    assert.equal(u.backoffMs(4, 0, () => 0.5), 8000);
    assert.equal(u.backoffMs(20, 0, () => 0.5), 30000, "capped");
    assert.equal(u.backoffMs(1, 7), 7000, "Retry-After wins");
    assert.equal(u.classify(apiError(0, "network")), "retry");
    assert.equal(u.classify(apiError(503, "busy")), "retry");
    assert.equal(u.classify(apiError(502, "http_502")), "retry", "the edge's offline answer");
    assert.equal(u.classify(apiError(429, "too_many_parts")), "retry");
    assert.equal(u.classify(apiError(400, "checksum_mismatch")), "retry", "a damaged part is sent again");
    assert.equal(u.classify(apiError(409, "part_in_progress")), "retry");
    assert.equal(u.classify(apiError(409, "parts_missing")), "resync");
    for (const [status, code] of [[409, "part_conflict"], [410, "upload_expired"], [413, "upload_too_large"],
      [415, "unsupported_type"], [507, "storage_full"], [401, "auth_required"], [403, "csrf_failed"]]) {
      assert.equal(u.classify(apiError(status, code)), "fatal", code);
    }
    assert.equal(u.classify(aborted()), "aborted");
    let clock = 0;
    const meter = new u.Meter(10000, () => clock);
    meter.reset(0);
    clock = 500; meter.sample(1e6);
    assert.equal(meter.rate(), 0, "no speed from half a second");
    clock = 2000; meter.sample(4e6);
    assert.equal(meter.rate(), 2e6);
    assert.equal(meter.eta(10e6), 5);
    clock = 30000; meter.sample(10e6);
    clock = 31000; meter.sample(11e6);
    assert.equal(meter.rate(), 1e6, "only the last window counts");
    assert.equal(u.formatBytes(1.5 * 1024 ** 3), "1.5 GB");
    assert.equal(u.formatBytes(12.4 * 1024 ** 3), "12 GB");
    assert.equal(u.formatBytes(350 * 1024 ** 2), "350 MB");
    assert.equal(u.formatBytes(0), "0 KB");
    assert.equal(u.formatRate(18 * 1024 ** 2), "18 MB/s");
    assert.equal(u.formatRate(0), "");
    assert.equal(u.formatEta(42.2), "43 s left");
    assert.equal(u.formatEta(170), "3 min left");
    assert.equal(u.formatEta(3900), "1 h 5 min left");
    assert.equal(u.formatEta(Infinity), "");
    assert.equal(u.cleanName("C:\\clips\\my talk (final)?.mp4"), "my talk (final)_.mp4");

    // ---- a whole file: three parts at a time, every part once, complete with the hashes in order -------------
    {
      const srv = server();
      const data = bytes(10500, 1);
      const seen = [];
      let t = 0; // a clock that moves 150 ms per reading, so the 100 ms throttle never hides a step
      const job = upload(new File([data], "talk.mp4"), srv, { onChange: (snap) => seen.push(snap), now: () => (t += 150) });
      const res = await job.start();
      assert.equal(res.upload_id, "upl_ups_1");
      assert.ok(srv.maxInflight >= 2 && srv.maxInflight <= 3, `parts in parallel, never more than three (${srv.maxInflight})`);
      assert.deepEqual([...srv.puts].sort((a, b) => a - b), [...Array(11).keys()]);
      const last = seen.at(-1);
      assert.equal(last.phase, "done");
      assert.equal(last.sent, 10500);
      assert.ok(seen.some((x) => x.phase === "uploading" && x.sent > 0 && x.sent < 10500), "progress moves part by part");
      assert.ok(seen.some((x) => x.phase === "completing"));
    }

    // ---- a part that fails is sent again; one that keeps failing stalls the upload until resume() ------------
    {
      const srv = server();
      const data = bytes(3000, 2);
      let fails = 2;
      srv.failPut = (n) => (n === 1 && fails-- > 0 ? apiError(0, "network") : null);
      const res = await upload(new File([data], "a.mp4"), srv).start();
      assert.equal(res.upload_id, "upl_ups_1");
      assert.equal(srv.puts.filter((n) => n === 1).length, 3, "two failures, then it goes");

      const down = server();
      down.failPut = () => apiError(502, "http_502"); // the studio is asleep: the edge answers for it
      const phases = [];
      const job = upload(new File([data], "b.mp4"), down, { onChange: (snap) => phases.push(snap.phase), maxAttempts: 3 });
      let settled = false;
      const done = job.start().then((r) => { settled = true; return r; });
      for (let i = 0; i < 200 && job.snapshot().phase !== "stalled"; i += 1) await tick();
      assert.equal(job.snapshot().phase, "stalled", "a run of failures stalls; it does not fail");
      assert.equal(settled, false);
      down.failPut = null; // back up
      job.resume();
      const r = await done;
      assert.equal(r.upload_id, "upl_ups_1");
      assert.equal(down.creates, 1, "resume carries on with the same upload");
    }

    // ---- pause stops the parts in flight; resume sends only what the server doesn't have -------------------
    {
      const srv = server();
      const data = bytes(6000, 3);
      let release;
      const gate = new Promise((r) => { release = r; });
      srv.hold = async (n, signal) => {
        if (n >= 2) await new Promise((resolve, reject) => {
          if (signal.aborted) return reject(aborted());
          gate.then(resolve);
          signal.addEventListener("abort", () => reject(aborted()), { once: true });
        });
      };
      const job = upload(new File([data], "c.mp4"), srv);
      const done = job.start();
      for (let i = 0; i < 200 && srv.sessions.get("ups_1")?.parts.size !== 2; i += 1) await tick();
      assert.equal(srv.sessions.get("ups_1").parts.size, 2, "parts 0 and 1 went; 2, 3 and 4 are held");
      job.pause();
      assert.equal(job.snapshot().phase, "paused");
      await tick(); await tick();
      assert.equal(srv.inflight, 0, "pausing aborts what was in flight");
      srv.hold = null;
      release();
      const before = srv.puts.length;
      job.resume();
      const res = await done;
      assert.equal(res.upload_id, "upl_ups_1");
      assert.deepEqual(srv.puts.slice(before).sort(), [2, 3, 4, 5], "0 and 1 are never sent twice");
    }

    // ---- after a reload: the same file finds its unfinished upload; another file of that size does not ---------
    {
      const srv = server();
      const data = bytes(5000, 4);
      srv.failPut = (n) => (n >= 3 ? apiError(400, "unsupported_type") : null);
      await upload(new File([data], "d.mp4"), srv, { concurrency: 1 }).start().catch(() => {});
      assert.equal(srv.sessions.get("ups_1").parts.size, 3, "the tab closed with three parts up");
      srv.failPut = null;
      srv.sessions.get("ups_1").state = "open";
      const before = srv.puts.length;
      const res = await upload(new File([data], "d (renamed).mp4"), srv).start();
      assert.equal(res.upload_id, "upl_ups_1", "matched by size and the first part's hash, not by name");
      assert.deepEqual(srv.puts.slice(before).sort(), [3, 4]);
      assert.equal(srv.creates, 1);

      const other = server();
      other.sessions.set("ups_9", { id: "ups_9", name: "d.mp4", size: 5000, partSize: 1000, state: "open",
        parts: new Map([[0, sha(bytes(1000, 99))]]) });
      const r2 = await upload(new File([bytes(5000, 5)], "d.mp4"), other).start();
      assert.equal(r2.upload_id, "upl_ups_1", "a different file of the same size starts its own upload");
      assert.equal(other.sessions.get("ups_9").parts.size, 1, "and never writes into the other one");
    }

    // ---- a non-Latin name the page can't clean the server's way: the server's own match finds the empty start ----
    {
      const srv = server();
      const name = "वीडियो कट.mp4";
      srv.sessions.set("ups_7", { id: "ups_7", raw: name, name: "व_ड_य_ कट.mp4", size: 3000,
        partSize: 1000, state: "open", parts: new Map() });
      assert.notEqual(u.cleanName(name), srv.sessions.get("ups_7").name, "the page's clean name differs");
      const res = await upload(new File([bytes(3000, 11)], name), srv).start();
      assert.equal(res.upload_id, "upl_ups_7", "no second session: the create was answered with the empty one");
      assert.equal(srv.creates, 0);
    }

    // ---- the server lost a part: complete says which, it is sent again, complete goes through ----------------
    {
      const srv = server();
      const data = bytes(4000, 6);
      let dropped = false;
      srv.failComplete = (x) => {
        if (!dropped) { dropped = true; x.parts.delete(2); return apiError(409, "parts_missing"); }
        return null;
      };
      const res = await upload(new File([data], "e.mp4"), srv).start();
      assert.equal(res.upload_id, "upl_ups_1");
      assert.equal(srv.puts.filter((n) => n === 2).length, 2);
      assert.equal(srv.completes, 2);
    }

    // ---- different bytes for a part the server holds: the file changed, and the upload fails --------------
    {
      const srv = server();
      srv.failPut = (n) => (n === 1 ? apiError(409, "part_conflict") : null);
      const job = upload(new File([bytes(3000, 7)], "f.mp4"), srv);
      await assert.rejects(job.start(), (err) => err.code === "part_conflict");
      assert.equal(job.snapshot().phase, "failed");
    }

    // ---- cancel: everything stops and the server is told to drop it ----------------------------------------
    {
      const srv = server();
      srv.hold = (n, signal) => new Promise((_, reject) => signal.addEventListener("abort", () => reject(aborted()), { once: true }));
      const job = upload(new File([bytes(3000, 8)], "g.mp4"), srv);
      const done = job.start().then(() => null, (err) => err);
      for (let i = 0; i < 200 && srv.inflight === 0; i += 1) await tick();
      await job.cancel();
      assert.equal((await done).code, "aborted");
      assert.equal(job.snapshot().phase, "canceled");
      assert.equal(srv.sessions.get("ups_1").state, "aborted");
    }
    console.log("ok");
""")


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_chunked_upload_logic(tmp_path):
    shutil.copyfile(JS / "chunked-upload.js", tmp_path / "chunked-upload.js")
    (tmp_path / "package.json").write_text(json.dumps({"type": "module"}), encoding="utf-8")
    (tmp_path / "spec.js").write_text(SPEC, encoding="utf-8")
    r = subprocess.run([NODE, str(tmp_path / "spec.js")], capture_output=True, text=True, cwd=tmp_path,
                       stdin=subprocess.DEVNULL, timeout=120)
    assert r.returncode == 0 and r.stdout.strip() == "ok", r.stderr or r.stdout


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_page_modules_parse(tmp_path):
    for name in ("chunked-upload.js", "app-new.js"):
        target = tmp_path / (Path(name).stem + ".mjs")
        target.write_text((JS / name).read_text(encoding="utf-8"), encoding="utf-8")
        r = subprocess.run([NODE, "--check", str(target)], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                           timeout=60)
        assert r.returncode == 0, f"{name}: {r.stderr}"


def test_the_page_wires_the_chunked_uploader():
    page = (JS / "app-new.js").read_text(encoding="utf-8")
    engine = (JS / "chunked-upload.js").read_text(encoding="utf-8")
    template = (ROOT / "saas" / "web" / "templates" / "app" / "new.html").read_text(encoding="utf-8")
    assert 'from "./chunked-upload.js"' in page and '"/api/uploads/sessions"' in page
    assert 'upload("/api/uploads"' not in page, "the one-request upload stops at 95 MB behind the edge"
    assert not re.search(r"^\s*import\s", engine, re.M), "no imports: node runs it as it is"
    for hook in ("data-upload-stats", "data-upload-note", "data-upload-pause", "data-upload-cancel", "data-upload-resume",
                 "data-upload-resume-text", "data-upload-discard", "data-upload-digits", "data-upload-progress"):
        assert hook in template, hook
        assert f'"[{hook}]"' in page, hook
    assert 'role="progressbar"' in template and "aria-valuenow" in page
    assert ".setAttribute(\"style\"" not in page and "cssText" not in page, "CSP forbids style attributes"
    assert 'addEventListener("online"' in page and 'addEventListener("beforeunload"' in page
