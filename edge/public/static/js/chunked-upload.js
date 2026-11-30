// Chunked, resumable uploads (saas/jobs/chunked.py; protocol in docs/saas/CONTRACT.md). A file goes up as parts of
// the size the server picks (50 MB), three at a time, each with its SHA-256. A failed part is retried with backoff;
// after a run of failures the upload stalls and waits for resume() (the page calls it when the connection is back).
// Pausing aborts the parts in flight; resuming asks the server what it already holds and sends only the rest. After a
// reload, picking the same file again finds its unfinished session (same size, and the first part it holds hashes
// the same) and carries on from there.
//
// No DOM and no imports: the page hands in a transport ({json, put}) and gets snapshots back through onChange, so
// the logic runs under node in tests/saas/test_jobs_chunked_uploads_js.py.

export const CONCURRENCY = 3;
export const MAX_ATTEMPTS = 8; // per part, about two minutes of backoff, before the upload stalls

export function partPlan(size, partSize) {
  const plan = [];
  for (let n = 0, start = 0; start < size; n += 1, start += partSize) {
    plan.push({ n, start, end: Math.min(size, start + partSize) });
  }
  return plan;
}

/** Milliseconds before retry `attempt` (1-based): the server's Retry-After when it sent one, else 1, 2, 4 ... 30 s. */
export function backoffMs(attempt, retryAfterS = 0, random = Math.random) {
  if (retryAfterS > 0) return Math.min(60, retryAfterS) * 1000;
  const base = Math.min(30000, 1000 * 2 ** Math.max(0, attempt - 1));
  return Math.round(base * (0.75 + random() * 0.5));
}

const REHASH = new Set(["checksum_mismatch", "part_size_mismatch", "upload_interrupted"]);
const WAIT = new Set(["part_in_progress", "upload_completing", "too_many_parts", "busy", "rate_limited"]);

/** What to do about a failed request: "retry", "resync" (ask the server what it holds), "fatal" or "aborted". */
export function classify(err) {
  if (!err) return "fatal";
  if (err.code === "aborted" || err.name === "AbortError") return "aborted";
  const status = Number(err.status) || 0;
  if (err.code === "parts_missing") return "resync";
  if (REHASH.has(err.code) || WAIT.has(err.code)) return "retry";
  if (status === 0 || status === 408 || status === 429) return "retry";
  if (status >= 500 && status !== 507 && status !== 501) return "retry";
  return "fatal";
}

/** Bytes per second over a sliding window, for the speed and the time left. */
export class Meter {
  constructor(windowMs = 10000, now = () => Date.now()) {
    this.windowMs = windowMs;
    this.now = now;
    this.samples = [];
  }

  reset(bytes = 0) {
    this.samples = [[this.now(), bytes]];
  }

  sample(bytes) {
    const t = this.now();
    this.samples.push([t, bytes]);
    while (this.samples.length > 2 && this.samples[0][0] < t - this.windowMs) this.samples.shift();
  }

  rate() {
    if (this.samples.length < 2) return 0;
    const [t0, b0] = this.samples[0];
    const [t1, b1] = this.samples[this.samples.length - 1];
    return t1 - t0 >= 1000 ? Math.max(0, (b1 - b0) / ((t1 - t0) / 1000)) : 0;
  }

  eta(remaining) {
    const r = this.rate();
    return r > 0 ? remaining / r : Infinity;
  }
}

export function formatBytes(n) {
  const v = Math.max(0, Number(n) || 0);
  if (v >= 1024 ** 3) return `${(v / 1024 ** 3).toFixed(v >= 10 * 1024 ** 3 ? 0 : 1)} GB`;
  if (v >= 1024 ** 2) return `${Math.round(v / 1024 ** 2)} MB`;
  return `${Math.ceil(v / 1024)} KB`;
}

export function formatRate(bytesPerSecond) {
  return bytesPerSecond > 0 ? `${formatBytes(bytesPerSecond)}/s` : "";
}

export function formatEta(seconds) {
  if (!Number.isFinite(seconds) || seconds <= 0) return "";
  const s = Math.ceil(seconds);
  if (s < 60) return `${s} s left`;
  const m = Math.ceil(s / 60);
  if (m < 60) return `${m} min left`;
  const h = Math.floor(m / 60);
  return m % 60 ? `${h} h ${m % 60} min left` : `${h} h left`;
}

/** The server's clean_name (saas/jobs/uploads.py), for matching an unfinished upload by name. */
export function cleanName(raw) {
  const base = String(raw || "").replace(/\\/g, "/").split("/").pop();
  return base.replace(/[^\w.\- ()]+/g, "_").replace(/^[ .]+|[ .]+$/g, "").slice(0, 200) || "video";
}

export async function sha256Hex(blob) {
  const digest = await crypto.subtle.digest("SHA-256", await blob.arrayBuffer());
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function abortError() {
  const err = new Error("Upload cancelled.");
  err.code = "aborted";
  return err;
}

function stalledError(cause) {
  const err = new Error("Connection lost.");
  err.code = "stalled";
  err.cause = cause;
  return err;
}

function retryNote(err, ms) {
  const s = Math.ceil(ms / 1000);
  return !err || !err.status ? `Connection lost. Retrying in ${s} s.` : `Retrying in ${s} s.`;
}

function wait(ms, signal) {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) return reject(abortError());
    const t = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      clearTimeout(t);
      reject(abortError());
    };
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

/**
 * One file's upload. `transport.json(method, path, body)` and `transport.put(path, blob, headers, onProgress(loaded),
 * signal)` resolve with the parsed reply or reject with an error carrying {status, code, message, retryAfter}.
 * start() resolves with the finished upload (the reply of POST /api/uploads) and rejects with a fatal error or a
 * cancel (code "aborted"); pause() and a stall leave it pending until resume() or cancel().
 */
export function createUpload({ file, transport, base = "/api/uploads/sessions", hash = sha256Hex,
  concurrency = CONCURRENCY, durationS, onChange, sleep = wait, now = () => Date.now(), random = Math.random,
  maxAttempts = MAX_ATTEMPTS } = {}) {
  const meter = new Meter(10000, now);
  const received = new Map(); // n -> sha256
  const loading = new Map(); // n -> bytes of it sent so far
  const st = { phase: "idle", session: null, note: "", error: null };
  let controller = null;
  let generation = 0;
  let settle = null;
  let lastEmit = 0;

  const id = () => st.session.upload_session_id;
  const plan = () => partPlan(file.size, st.session.part_size);
  const sizeOf = (n) => {
    const p = st.session.part_size;
    return Math.min(file.size, (n + 1) * p) - n * p;
  };

  function sent() {
    if (!st.session) return 0;
    let total = 0;
    for (const n of received.keys()) total += sizeOf(n);
    for (const v of loading.values()) total += v;
    return Math.min(file.size, total);
  }

  function snapshot() {
    const bytes = sent();
    return { phase: st.phase, sent: bytes, total: file.size, progress: file.size ? bytes / file.size : 0,
      rate: meter.rate(), eta: meter.eta(file.size - bytes), note: st.note, error: st.error,
      sessionId: st.session ? st.session.upload_session_id : null };
  }

  function emit(force = false) {
    const t = now();
    if (!force && t - lastEmit < 100) return;
    lastEmit = t;
    if (onChange) onChange(snapshot());
  }

  function phase(p, note = "") {
    st.phase = p;
    st.note = note;
    emit(true);
  }

  async function findSession() {
    const list = (await transport.json("GET", base)).sessions || [];
    for (const s of list) {
      if (s.state !== "open" || s.size_bytes !== file.size) continue;
      const first = (s.received || [])[0];
      if (first) {
        const at = first.n * s.part_size;
        if ((await hash(file.slice(at, at + first.size_bytes))) === first.sha256) return s;
      } else if (s.name === cleanName(file.name)) {
        return s;
      }
    }
    return null;
  }

  async function sendPart(p, signal) {
    for (let attempt = 1; ; attempt += 1) {
      try {
        const blob = file.slice(p.start, p.end);
        const digest = await hash(blob);
        if (signal.aborted) throw abortError();
        loading.set(p.n, 0);
        const res = await transport.put(`${base}/${id()}/parts/${p.n}`, blob, { "X-Part-SHA256": digest }, (loaded) => {
          loading.set(p.n, Math.min(loaded, p.end - p.start));
          meter.sample(sent());
          emit();
        }, signal);
        loading.delete(p.n);
        received.set(p.n, (res && res.sha256) || digest);
        meter.sample(sent());
        if (st.note) st.note = "";
        emit();
        return;
      } catch (err) {
        loading.delete(p.n);
        const kind = signal.aborted ? "aborted" : classify(err);
        if (kind === "aborted" || kind === "fatal") throw err;
        if (attempt >= maxAttempts) throw stalledError(err);
        const ms = backoffMs(attempt, Number(err.retryAfter) || 0, random);
        st.note = retryNote(err, ms);
        emit(true);
        await sleep(ms, signal);
      }
    }
  }

  /** A JSON call retried like a part: a laptop asleep or a dropped connection stalls the upload, never fails it. */
  async function retrying(call, signal) {
    for (let attempt = 1; ; attempt += 1) {
      try {
        const out = await call();
        if (st.note) st.note = "";
        return out;
      } catch (err) {
        const kind = signal.aborted ? "aborted" : classify(err);
        if (kind !== "retry") throw err;
        if (attempt >= maxAttempts) throw stalledError(err); // resume() asks again; the server may have finished it
        const ms = backoffMs(attempt, Number(err.retryAfter) || 0, random);
        st.note = retryNote(err, ms);
        emit(true);
        await sleep(ms, signal);
      }
    }
  }

  async function run() {
    const mine = ++generation;
    controller = new AbortController();
    const { signal } = controller;
    try {
      for (let pass = 0; ; pass += 1) {
        if (!st.session) {
          phase("starting");
          // Looked for again before each try, so a create whose answer was lost is found, not made twice.
          st.session = await retrying(async () => (await findSession()) || transport.json("POST", base, {
            name: file.name, size: file.size, ...(durationS > 0 ? { duration_s: durationS } : {}) }), signal);
        } else {
          phase("checking");
          st.session = await retrying(() => transport.json("GET", `${base}/${id()}`), signal);
        }
        if (mine !== generation) return;
        while (st.session.state === "completing") { // another tab, or our own answer that never arrived
          phase("completing");
          await sleep(3000, signal);
          st.session = await retrying(() => transport.json("GET", `${base}/${id()}`), signal);
        }
        if (st.session.state === "complete" && st.session.upload) return finish(st.session.upload);
        if (st.session.state !== "open") {
          const e = new Error((st.session.error && st.session.error.message) || "That upload has expired. Start it again.");
          e.code = (st.session.error && st.session.error.code) || "upload_expired";
          throw e;
        }
        received.clear();
        for (const r of st.session.received || []) received.set(r.n, r.sha256);
        meter.reset(sent());
        phase("uploading");
        const queue = plan().filter((p) => !received.has(p.n));
        const lanes = Math.max(1, Math.min(concurrency, st.session.max_parallel || concurrency, queue.length || 1));
        const lane = async () => {
          while (queue.length) await sendPart(queue.shift(), signal);
        };
        try {
          await Promise.all(Array.from({ length: lanes }, lane));
        } catch (err) {
          controller.abort(); // one lane failing stops the others
          throw err;
        }
        phase("completing");
        try {
          const digests = plan().map((p) => received.get(p.n));
          return finish(await retrying(() => transport.json("POST", `${base}/${id()}/complete`,
            { parts_sha256: digests }), signal));
        } catch (err) {
          if (classify(err) === "resync" && pass < 2) continue; // the server lost track of a part: ask, send it
          throw err;
        }
      }
    } catch (err) {
      if (mine !== generation) return; // paused or cancelled meanwhile: that call owns the state
      if (classify(err) === "aborted") return;
      loading.clear();
      if (err.code === "stalled") {
        phase("stalled", "Connection lost.");
        return;
      }
      st.error = err;
      phase("failed", err.message || "The upload failed.");
      if (settle) settle.reject(err);
    }
  }

  function finish(upload) {
    loading.clear();
    phase("done");
    if (settle) settle.resolve(upload);
    return upload;
  }

  return {
    start() {
      const promise = new Promise((resolve, reject) => {
        settle = { resolve, reject };
      });
      run();
      return promise;
    },
    pause() {
      if (!["starting", "checking", "uploading", "stalled"].includes(st.phase)) return;
      generation += 1;
      if (controller) controller.abort();
      loading.clear();
      phase("paused");
    },
    resume() {
      if (st.phase !== "paused" && st.phase !== "stalled") return;
      run();
    },
    async cancel() {
      generation += 1;
      if (controller) controller.abort();
      loading.clear();
      const sid = st.session && st.phase !== "done" ? id() : null;
      phase("canceled");
      if (settle) settle.reject(abortError());
      if (sid) {
        try {
          await transport.json("DELETE", `${base}/${sid}`);
        } catch (_) {
          /* it expires on its own */
        }
      }
    },
    snapshot,
  };
}
