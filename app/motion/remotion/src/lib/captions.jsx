// Word-by-word captions, centred just above the middle of the frame (props.layout.caption_y), inside the caption
// band no other text may enter. Word times come from the pipeline (props.words, seconds; the audio agent's timings).
import React from 'react';
import { spring, useCurrentFrame, useVideoConfig } from 'remotion';
import { fitLines, Txt, useLayout } from './layout.jsx';
import { FONTS } from './fonts.js';

const STOPS = /[.?!,।॥]$/;
const vlen = s => [...String(s)].filter(c => !/\p{M}/u.test(c)).length;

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

export function Captions({ words, lang, accent }) {
  const frame = useCurrentFrame(), { fps } = useVideoConfig(), L = useLayout(), t = frame / fps;
  const groups = React.useMemo(() => groupWords(words || []), [words]);
  const g = groups.find(x => t >= x.start && t < x.end);
  if (!g) return null;
  const hi = lang === 'hi', f = { family: hi ? FONTS.deva : FONTS.ui, weight: hi ? '800' : '900' };
  const text = g.words.map(w => w.text).join(' ');
  // The measured width leaves room for the extra word gap (wordSpacing below) and the pop of the spoken word.
  const fit = fitLines(text, { maxW: L.column.x1 - L.column.x0 - 90, maxLines: 2, base: 88, min: 40, family: f.family, weight: f.weight, upper: !hi });
  // Lines as word indexes, so each word keeps its own colour and pop.
  let n = 0;
  const lines = fit.lines.map(line => line.split(' ').map(() => n++));
  const active = g.words.reduce((a, w, i) => (t >= w.start ? i : a), 0);
  const enter = spring({ frame: frame - Math.round(g.start * fps), fps, config: { damping: 14, stiffness: 220 } });
  const lineH = fit.size * 1.12;
  return (
    <div style={{ position: 'absolute', left: L.column.x0, width: L.column.x1 - L.column.x0, top: L.caption_y - lines.length * lineH / 2,
                  display: 'flex', justifyContent: 'center' }}>
      <Txt id="caption" className="cap" style={{ display: 'inline-block', textAlign: 'center', fontFamily: f.family, fontWeight: f.weight,
            fontSize: fit.size, lineHeight: `${lineH}px`, textTransform: hi ? 'none' : 'uppercase', color: '#fff',
            transform: `scale(${.9 + .1 * enter})`, opacity: Math.min(1, enter * 1.5) }}>
        {lines.map((ln, li) => (
          <div key={li} style={{ whiteSpace: 'nowrap', wordSpacing: '.12em' }}>{ln.map((i, q) => {
            const w = g.words[i], said = t >= w.start, pop = spring({ frame: frame - Math.round(w.start * fps), fps, config: { damping: 12, stiffness: 260 } });
            return <React.Fragment key={i}>{q ? ' ' : ''}<span style={{ display: 'inline-block', opacity: said ? 1 : .0,
              color: i === active ? accent : '#fff', transform: `scale(${i === active ? 1 + .14 * (1 - pop) + .04 : 1})`,
              WebkitTextStroke: `${Math.round(fit.size * .16)}px #000`, paintOrder: 'stroke fill',
              textShadow: '0 6px 18px rgba(0,0,0,.55)' }}>{w.text}</span></React.Fragment>;
          })}</div>
        ))}
      </Txt>
    </div>
  );
}
