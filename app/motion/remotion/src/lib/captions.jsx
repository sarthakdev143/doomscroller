// Word-by-word captions, centred just above the middle of the frame (props.layout.caption_y), inside the caption
// band no other text may enter. Word times come from the pipeline (props.words, seconds): Whisper's timing of our own
// voice mapped onto the script's exact words, so the highlight follows the voice honestly.
//
// Every word is its own "txt" box, so the per-frame overlap check (app/motion/quality.py) fails a render whose words
// touch: a word's highlight grows it a little, never into its neighbour ("THEBIGGEST" was a pop scale of 1.18 on a
// 460 px word eating a 33 px gap).
import React from 'react';
import { spring, useCurrentFrame, useVideoConfig } from 'remotion';
import { fitLines, useLayout } from './layout.jsx';
import { FONTS, deva } from './fonts.js';

const STOPS = /[.?!,।॥]$/;
const vlen = s => [...String(s)].filter(c => !/\p{M}/u.test(c)).length;
const GAP = .34;   // em: the space between words, wide enough for the stroke and the highlight's growth
const GROW = .06;  // the spoken word's scale-up

// Words into caption groups: at most 3 words, two lines of ~14 columns, broken at a sentence or clause end or a pause.
export function groupWords(words) {
  const groups = [];
  let cur = [];
  for (const w of words) {
    const tooFar = cur.length && w.start - cur[cur.length - 1].end > .5;
    const tooLong = cur.length && cur.reduce((n, x) => n + vlen(x.text) + 1, 0) + vlen(w.text) > 28;
    if (cur.length && (tooFar || tooLong || cur.length >= 3)) { groups.push(cur); cur = []; }
    cur.push(w);
    if (STOPS.test(w.text)) { groups.push(cur); cur = []; }
  }
  if (cur.length) groups.push(cur);
  return groups.map((g, i) => ({ words: g, start: g[0].start, end: Math.min(g[g.length - 1].end + .35, groups[i + 1] ? groups[i + 1][0].start : Infinity) }));
}

// plain: the story3d template's look, from the reference (docs/saas/motion-reference.md): sentence case, all white,
// a thin outline and a soft shadow, no highlight colour.
export function Captions({ words, lang, accent, plain }) {
  const frame = useCurrentFrame(), { fps } = useVideoConfig(), L = useLayout(), t = frame / fps;
  const groups = React.useMemo(() => groupWords(words || []), [words]);
  const g = groups.find(x => t >= x.start && t < x.end);
  if (!g) return null;
  const dv = deva(lang), f = { family: dv ? FONTS.deva : FONTS.ui, weight: dv ? '800' : '900' };
  const lh = dv ? 1.36 : 1.2, bandH = L.band.y1 - L.band.y0 - 8;
  const text = g.words.map(w => w.text).join(' ');
  // Width left for the wider word gap (GAP em instead of a space, two gaps a line) and the highlight's growth.
  const fit = fitLines(text, { maxW: L.column.x1 - L.column.x0 - 130, maxLines: 2, base: Math.min(88, Math.floor(bandH / (2 * lh))),
                               min: 40, family: f.family, weight: f.weight, upper: !dv && !plain });
  // Lines as word indexes, so each word keeps its own colour and highlight.
  let n = 0;
  const lines = fit.lines.map(line => line.split(' ').map(() => n++));
  const active = g.words.reduce((a, w, i) => (t >= w.start ? i : a), 0);
  const enter = spring({ frame: frame - Math.round(g.start * fps), fps, config: { damping: 14, stiffness: 220 } });
  const lineH = fit.size * lh;
  return (
    <div style={{ position: 'absolute', left: L.column.x0, width: L.column.x1 - L.column.x0, top: L.caption_y - lines.length * lineH / 2,
                  textAlign: 'center', fontFamily: f.family, fontWeight: f.weight, fontSize: fit.size,
                  textTransform: dv || plain ? 'none' : 'uppercase', color: '#fff', opacity: Math.min(1, enter * 1.5) }}>
      {lines.map((ln, li) => (
        <div key={li} style={{ height: lineH, display: 'flex', justifyContent: 'center', alignItems: 'center', gap: `${GAP}em`, whiteSpace: 'nowrap' }}>
          {ln.map(i => {
            const w = g.words[i], said = t >= w.start, on = i === active;
            const pop = on ? spring({ frame: frame - Math.round(w.start * fps), fps, config: { damping: 12, stiffness: 260 } }) : 0;
            return <span key={i} id="caption" className="txt cap" style={{ display: 'inline-block', lineHeight: 1.04, opacity: said ? 1 : 0,
              color: on && !plain ? accent : '#fff', transform: `scale(${(1 + GROW * Math.min(1, pop)) * (.94 + .06 * enter)})`,
              WebkitTextStroke: `${Math.round(fit.size * (plain ? .08 : .16))}px #000`, paintOrder: 'stroke fill',
              textShadow: '0 6px 18px rgba(0,0,0,.55)' }}>{w.text}</span>;
          })}
        </div>
      ))}
    </div>
  );
}
