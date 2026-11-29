// A quick, local performance probe of landing D on THIS machine's own GPU (no Playwright needed: Chrome's DevTools
// protocol over Node's built-in WebSocket). It is the owner's-laptop counterpart of capture.py's CI pass.
//
//   node scripts/landing_preview/probe_local.mjs https://doomscroller-studio.pages.dev/ [--throttle 1] [--phone]
//
// It launches a headless Chrome with the machine's GPU, waits for the film, then scrolls the whole page with real
// wheel events (desktop) or touch-like scrollBy steps (--phone) over ~24 s, and prints: the WebGL renderer, the canvas
// size, frame intervals (p50/p95/p99, % over 20/34/50 ms), long tasks during the scroll (count, total, worst), and the
// page's own per-tick JavaScript time when it reports one (window.__d). Exits when done; the browser is closed.

import { spawn } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const url = process.argv[2] || "https://doomscroller-studio.pages.dev/";
const phone = process.argv.includes("--phone");
const ti = process.argv.indexOf("--throttle");
const throttle = ti > 0 ? Number(process.argv[ti + 1]) : 1;
const chrome = process.env.CHROME || "C:/Program Files/Google/Chrome/Application/chrome.exe";
const port = 9300 + Math.floor(Math.random() * 400);
const profile = mkdtempSync(join(tmpdir(), "dprobe-"));
const W = phone ? 390 : 1440;
const H = phone ? 844 : 900;

const headed = process.argv.includes("--headed"); // a real window: the display's own frame pacing (headless is capped)
const pxi = process.argv.indexOf("--px");
const maxPx = pxi > 0 ? Number(process.argv[pxi + 1]) : Infinity; // stop after this much scroll (equal distances)
const proc = spawn(chrome, [
  ...(headed ? [] : ["--headless=new"]), `--remote-debugging-port=${port}`, `--user-data-dir=${profile}`, "--no-first-run",
  "--no-default-browser-check", "--ignore-gpu-blocklist", "--autoplay-policy=no-user-gesture-required",
  `--window-size=${W},${H}`, ...(process.argv.includes("--uncapped") ? ["--disable-gpu-vsync", "--disable-frame-rate-limit"] : []),
  "about:blank",
], { stdio: "ignore" });

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function target() {
  for (let i = 0; i < 80; i++) {
    try {
      const list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
      const t = list.find((x) => x.type === "page");
      if (t) return t.webSocketDebuggerUrl;
    } catch (_) { /* not up yet */ }
    await sleep(250);
  }
  throw new Error("chrome did not start");
}

const ws = new WebSocket(await target());
await new Promise((r) => ws.addEventListener("open", r, { once: true }));
let id = 0;
const waiting = new Map();
const problems = [];
ws.addEventListener("message", (ev) => {
  const m = JSON.parse(ev.data);
  if (m.method === "Runtime.exceptionThrown") problems.push("exception: " + (m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text));
  if (m.method === "Runtime.consoleAPICalled" && m.params.type === "error") problems.push("console: " + m.params.args.map((a) => a.value ?? a.description).join(" "));
  if (m.method === "Log.entryAdded" && m.params.entry.level === "error") problems.push("log: " + m.params.entry.text);
  if (m.id && waiting.has(m.id)) {
    waiting.get(m.id)(m);
    waiting.delete(m.id);
  }
});
const send = (method, params = {}) => new Promise((resolve, reject) => {
  const n = ++id;
  waiting.set(n, (m) => (m.error ? reject(new Error(`${method}: ${m.error.message}`)) : resolve(m.result)));
  ws.send(JSON.stringify({ id: n, method, params }));
});
const evaluate = async (expr) => {
  const r = await send("Runtime.evaluate", { expression: expr, awaitPromise: true, returnByValue: true });
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.text + " " + (r.exceptionDetails.exception?.description || ""));
  return r.result.value;
};

const OBSERVE = `window.__lt = []; window.__iv = [];
  try { new PerformanceObserver(l => { for (const e of l.getEntries()) window.__lt.push([Math.round(e.startTime), Math.round(e.duration)]); })
    .observe({ type: 'longtask', buffered: false }); } catch (e) {}`;

try {
  await send("Page.enable");
  await send("Runtime.enable");
  await send("Log.enable");
  await send("Emulation.setDeviceMetricsOverride", { width: W, height: H, deviceScaleFactor: phone ? 2 : 1, mobile: phone });
  if (phone) await send("Emulation.setTouchEmulationEnabled", { enabled: true, maxTouchPoints: 5 });
  await send("Page.navigate", { url });
  let mode = null;
  for (let i = 0; i < 240; i++) {
    await sleep(250);
    mode = await evaluate("window.__d ? (window.__d.phase || window.__d.mode) : null").catch(() => null);
    if (mode === "film" || mode === "still") break;
  }
  await sleep(4000); // the rest of the film's packs
  const gl = await evaluate(`(() => { const g = document.createElement('canvas').getContext('webgl2'); if (!g) return null;
    const e = g.getExtension('WEBGL_debug_renderer_info'); return e ? g.getParameter(e.UNMASKED_RENDERER_WEBGL) : g.getParameter(g.RENDERER); })()`);
  const canvas = await evaluate("(() => { const c = document.querySelector('[data-d-canvas]'); return c ? [c.width, c.height] : null; })()");
  if (throttle > 1) await send("Emulation.setCPUThrottlingRate", { rate: throttle });
  await evaluate(OBSERVE);
  await evaluate(`(() => { let last = 0; const f = (t) => { if (last) window.__iv.push(t - last); last = t; requestAnimationFrame(f); };
    requestAnimationFrame(f); if (window.__d && window.__d.story && window.__d.story.stats) { window.__d.story.stats.work.length = 0; }
    if (window.__d && window.__d.perf) window.__d.perf(true); })()`);
  await sleep(3000); // idle: the film at rest (breathing), no input
  const idle = await evaluate("window.__iv.splice(0).sort((a, b) => a - b)");
  const snap0 = await evaluate("window.__d && window.__d.snapshot ? JSON.stringify(window.__d.snapshot()) : null");
  const end = await evaluate("document.documentElement.scrollHeight - innerHeight");
  const T = 24000;
  const t0 = Date.now();
  // real input: wheel notches of 100 px (a mouse) every ~45 ms on desktop; scrollBy steps for the phone
  while (Date.now() - t0 < T) {
    const y = await evaluate("window.scrollY");
    if (y >= end - 2 || y >= maxPx) break;
    if (phone || process.argv.includes("--scrollby")) await evaluate("window.scrollBy(0, 28)");
    else await send("Input.dispatchMouseEvent", { type: "mouseWheel", x: W / 2, y: H / 2, deltaX: 0, deltaY: 100 });
    await sleep(phone ? 16 : 60);
  }
  await sleep(800);
  const data = await evaluate(`(async () => ({ iv: window.__iv.slice(), lt: window.__lt.slice(),
    work: window.__d && window.__d.story && window.__d.story.stats ? window.__d.story.stats.work.slice() : (window.__d && window.__d.perf ? await window.__d.perf() : null),
    y: scrollY, end: document.documentElement.scrollHeight - innerHeight, mem: performance.memory ? Math.round(performance.memory.usedJSHeapSize / 1e6) : null }))()`);
  const iv = data.iv.slice().sort((a, b) => a - b);
  const q = (a, p) => (a.length ? Math.round(a[Math.min(a.length - 1, Math.floor(a.length * p))] * 10) / 10 : null);
  const pct = (lim) => (iv.length ? Math.round((1000 * iv.filter((x) => x > lim).length) / iv.length) / 10 : null);
  const work = Array.isArray(data.work) ? data.work.slice().sort((a, b) => a - b) : null;
  console.log(JSON.stringify({
    url, phone, throttle, mode, webgl: gl, canvas, scrolled_to: Math.round(data.y), end: Math.round(data.end),
    idle_frame_ms: { p50: q(idle, 0.5), p95: q(idle, 0.95), n: idle.length },
    frames: iv.length, frame_ms: { p50: q(iv, 0.5), p95: q(iv, 0.95), p99: q(iv, 0.99), over20_pct: pct(20), over34_pct: pct(34), over50_pct: pct(50) },
    fps_mean: iv.length ? Math.round((10000 * iv.length) / iv.reduce((s, x) => s + x, 0)) / 10 : null,
    long_tasks: { count: data.lt.length, total_ms: data.lt.reduce((s, x) => s + x[1], 0), worst_ms: Math.max(0, ...data.lt.map((x) => x[1])) },
    js_ms_per_tick: work ? { p50: q(work, 0.5), p95: q(work, 0.95) } : null, js_heap_mb: data.mem,
    snapshot_at_rest: snap0 ? JSON.parse(snap0) : null,
    page_perf: data.work && !Array.isArray(data.work) ? { quality: data.work.quality, layouts: data.work.layouts, slow: data.work.slow, lt: data.lt, renderer: data.work.renderer, film: data.work.film,
      work: (() => { const w = (data.work.work || []).slice().sort((a, b) => a - b); return { p50: q(w, 0.5), p95: q(w, 0.95), p99: q(w, 0.99), max: w[w.length - 1] }; })() } : null,
    problems: problems.slice(0, 20),
  }, null, 1));
} finally {
  ws.close();
  await sleep(500);
  try { proc.kill(); } catch (_) { /* gone */ }
  try { rmSync(profile, { recursive: true, force: true }); } catch (_) { /* locked a moment longer */ }
}
