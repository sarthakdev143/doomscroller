// The film, off the main thread. The page (stage.js) hands this worker an OffscreenCanvas and then, once per frame at
// most, the playhead and the light; the worker fetches and decodes the frames, uploads them and draws, once per
// display frame, and answers each state with an ack, so the page (and the review recordings) know what is on screen.

import { FilmEngine } from "./film.js?v=443e2f01f9";

let engine = null;
let scheduled = false;
let lastAck = "";
let immediate = false; // the review recordings: draw as each state arrives (their page clock is fake; ours is not)

const send = (msg) => postMessage(msg);
const nextFrame = typeof requestAnimationFrame === "function" ? (f) => requestAnimationFrame(f) : (f) => setTimeout(f, 0);

function ack(res) {
  if (!res) return;
  const pending = engine.pending();
  const key = `${res.seq}:${res.exact}:${pending}:${res.same ? 1 : 0}`;
  if (key === lastAck) return;
  lastAck = key;
  send({ t: "drawn", seq: res.seq, exact: res.exact, head: res.head, pending });
}

function frame() {
  scheduled = false;
  if (!engine) return;
  ack(engine.draw());
}

function schedule() {
  if (scheduled) return;
  scheduled = true;
  if (immediate) setTimeout(frame, 0);
  else nextFrame(frame);
}

self.onmessage = (e) => {
  const m = e.data || {};
  try {
    if (m.t === "init") {
      immediate = !!m.immediate;
      engine = new FilmEngine(m.canvas, send);
      engine.wake = schedule;
      engine.resize(m.cw, m.ch, m.dpr);
      send({ t: "ready" });
      engine.load({ base: m.base, cam: m.cam, hover: m.hover }).catch((err) => {
        send({ t: "error", msg: String(err && err.message ? err.message : err), fatal: !engine.store || !engine.store.packs[0] });
      });
    } else if (!engine) {
      return;
    } else if (m.t === "state") {
      engine.set(m.st);
      schedule();
    } else if (m.t === "resize") {
      engine.resize(m.cw, m.ch, m.dpr);
      schedule();
    } else if (m.t === "cam") {
      engine.load({ base: m.base, cam: m.cam, hover: m.hover }).catch(() => {});
    } else if (m.t === "draw") {
      // the page wants this state on screen now (the review recordings, before each screenshot)
      engine.set(m.st);
      const res = engine.draw(true);
      lastAck = "";
      ack(res);
    } else if (m.t === "report") {
      send({ t: "report", id: m.id, report: engine.report() });
    }
  } catch (err) {
    send({ t: m.t === "init" ? "fail" : "error", msg: String(err && err.message ? err.message : err) });
  }
};
