// The safe zones every template respects (docs/saas/motion-engine.md, "Layout"): layout.json is the one copy, read
// here, sent by the pipeline in props.layout and checked against the rendered boxes by app/motion/quality.py.
// safe: platform UI keeps the right 15% (button rail) and bottom 20% (title, channel); column: the centred text
// column clear of the rail; band: the captions, centred at caption_y = 860, just above the middle of the frame.
import React, { createContext, useContext, useLayoutEffect } from 'react';
import { measureText } from '@remotion/layout-utils';
import { getRemotionEnvironment, useCurrentFrame } from 'remotion';
import DEFAULT_LAYOUT from '../layout.json';

export { DEFAULT_LAYOUT };
export const LayoutCtx = createContext(DEFAULT_LAYOUT);
export const useLayout = () => useContext(LayoutCtx);

// Words wrapped onto at most maxLines lines at the biggest size (<= base) where every line fits maxW.
export function fitLines(text, { maxW, maxLines = 2, base, min = 22, family, weight = '400', upper = false, spacing = 0 }) {
  const words = String(text || '').split(/\s+/).filter(Boolean).map(w => upper ? w.toUpperCase() : w);
  const width = (s, size) => measureText({ text: s, fontFamily: family, fontSize: size, fontWeight: weight, letterSpacing: `${spacing}px` }).width;
  for (let size = base; size >= min; size = Math.floor(size * .94)) {
    const lines = [];
    for (const w of words) {
      const last = lines.length ? `${lines[lines.length - 1]} ${w}` : null;
      if (last !== null && width(last, size) <= maxW) lines[lines.length - 1] = last;
      else lines.push(w);
    }
    if (lines.length <= maxLines && lines.every(l => width(l, size) <= maxW)) return { size, lines };
  }
  return { size: min, lines: [words.join(' ')] };
}

// A zone of the layout as a rect in the text column (for placeLabels' taken list).
export const zoneRect = (L, z) => ({ x0: L.column.x0, x1: L.column.x1, y0: L[z].y0, y1: L[z].y1 });

export const hit = (a, b, m = 0) => a.x0 < b.x1 + m && a.x1 > b.x0 - m && a.y0 < b.y1 + m && a.y1 > b.y0 - m;

// Floating labels: each wants its bottom centre at (x, y) and is w x h. Highest priority first, a label is nudged up
// or down until it is clear of the caption band, the safe-area edges, the fixed text (taken) and the labels already
// placed; one with no free spot is hidden. Never an overlap.
export function placeLabels(labels, layout, taken = []) {
  const out = {}, used = [...taken], s = layout.safe, band = { x0: 0, x1: layout.W, y0: layout.band.y0, y1: layout.band.y1 };
  for (const lb of [...labels].sort((a, b) => (b.prio || 0) - (a.prio || 0))) {
    let placed = null;
    for (const dy of [0, -50, 50, -110, 110, -180, 180, -260, 260, -360, 360]) {
      const x = M_clamp(lb.x, s.x0 + lb.w / 2, s.x1 - lb.w / 2), y = lb.y + dy;
      const r = { x0: x - lb.w / 2, x1: x + lb.w / 2, y0: y - lb.h, y1: y };
      if (r.y0 < s.y0 || r.y1 > s.y1 || hit(r, band, 8) || used.some(o => hit(r, o, 8))) continue;
      placed = { x, y, r }; break;
    }
    if (placed) used.push(placed.r);
    out[lb.id] = placed ? { x: placed.x, y: placed.y } : null;
  }
  return out;
}
const M_clamp = (x, a, b) => (a > b ? (a + b) / 2 : Math.min(b, Math.max(a, x)));

// Every element that shows words carries class "txt" so the per-frame overlap check can find it.
export const Txt = ({ className = '', children, ...rest }) => <div className={`txt ${className}`} {...rest}>{children}</div>;

function opacityOf(el) {
  let o = 1;
  for (let e = el; e && e !== document.body; e = e.parentElement) {
    const cs = getComputedStyle(e);
    if (cs.display === 'none' || cs.visibility === 'hidden') return 0;
    o *= parseFloat(cs.opacity);
  }
  return o;
}

// After every frame's layout, while rendering: the visible text boxes as one console line render.mjs collects.
export function BoxReporter() {
  const frame = useCurrentFrame();
  useLayoutEffect(() => {
    if (!getRemotionEnvironment().isRendering) return;
    const boxes = [...document.querySelectorAll('.txt')].map(el => {
      if (!el.textContent.trim() || opacityOf(el) < .05) return null;
      const r = el.getBoundingClientRect();
      return r.width && r.height ? { id: el.id || el.className.replace('txt', '').trim(), text: el.textContent.trim().slice(0, 40),
        x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height) } : null;
    }).filter(Boolean);
    console.log(`__boxes ${JSON.stringify({ f: frame, b: boxes })}`);
  });
  return null;
}
