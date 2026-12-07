// The 2D layer shared by every template: the frame wrapper (zones, progress bar, captions, overlap reporter), fitted
// text blocks for the title and info zones, and floating labels.
import React, { useEffect, useState } from 'react';
import { AbsoluteFill, continueRender, delayRender, spring, useCurrentFrame, useVideoConfig } from 'remotion';
import { measureText } from '@remotion/layout-utils';
import { BoxReporter, DEFAULT_LAYOUT, LayoutCtx, Txt, fitLines, useLayout } from './layout.jsx';
import { Captions } from './captions.jsx';
import { FONTS, deva, ready } from './fonts.js';
import { look, sceneAt } from './look.js';

// Fonts first: text is measured for layout, so nothing renders until the faces are in.
export function withFonts(Template, name) {
  return function Ready(props) {
    const [ok, set] = useState(false);
    const [h] = useState(() => delayRender('fonts'));
    useEffect(() => { ready.then(() => { set(true); continueRender(h); }); }, []);
    if (!ok) return null;
    const lk = look(props, name);
    return (
      <LayoutCtx.Provider value={props.layout || DEFAULT_LAYOUT}>
        <AbsoluteFill style={{ background: `linear-gradient(${lk.P.sky[0]}, ${lk.P.sky[1]} 60%, ${lk.P.sky[2]})`, fontFamily: FONTS.ui, color: '#fff',
                               '--accent': lk.P.accent, '--accent2': lk.P.accent2 }}>
          <Template data={props} lk={lk} />
          {name === 'story3d' ? null : <Progress scenes={props.scenes_t} accent={lk.P.accent} />}
          <Captions words={props.words} lang={props.lang} accent={lk.P.accent} plain={name === 'story3d'} />
          {props.watermark ? <Watermark text={props.watermark} /> : null}
          <BoxReporter />
        </AbsoluteFill>
      </LayoutCtx.Provider>
    );
  };
}

export function useT() {
  const frame = useCurrentFrame(), { fps } = useVideoConfig();
  return { frame, fps, t: frame / fps };
}

// The free plan's mark: one small line between the progress bar and the title zone, where no other text goes (so it
// is not a "txt" box for the overlap check).
const Watermark = ({ text }) => {
  const L = useLayout();
  return <div style={{ position: 'absolute', top: 68, left: L.column.x0, width: L.column.x1 - L.column.x0, height: 30,
                       textAlign: 'center', font: `800 24px/30px ${FONTS.ui}`, color: 'rgba(255,255,255,.72)',
                       textShadow: '0 2px 8px rgba(0,0,0,.6)', overflow: 'hidden', whiteSpace: 'nowrap' }}>{text}</div>;
};

function Progress({ scenes, accent }) {
  const { t } = useT();
  const { i, k } = sceneAt(scenes, t);
  return (
    <div style={{ position: 'absolute', top: 56, left: 70, right: 70, height: 7, display: 'flex', gap: 10 }}>
      {scenes.map((_, j) => (
        <i key={j} style={{ flex: 1, borderRadius: 4, background: 'rgba(255,255,255,.22)', overflow: 'hidden' }}>
          <b style={{ display: 'block', height: '100%', background: accent, width: `${j < i ? 100 : j > i ? 0 : 100 * k}%` }} />
        </i>
      ))}
    </div>
  );
}

// A zone of the layout as an absolutely placed column (title, info or stage); children are stacked and centred.
export function Zone({ name, children, align = 'center', style }) {
  const L = useLayout(), z = L[name];
  return (
    <div style={{ position: 'absolute', left: L.column.x0, width: L.column.x1 - L.column.x0, top: z.y0, height: z.y1 - z.y0,
                  display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: align, textAlign: 'center', ...style }}>
      {children}
    </div>
  );
}

// Text wrapped to at most `lines` lines and shrunk to fit the column (and `maxH` if given).
export function Fit({ text, lang, role = 'ui', base, lines = 2, maxW, maxH, upper, id, style, lineHeight = 1.06 }) {
  const L = useLayout();
  const f = FONTS.pick(lang, role), w = maxW ?? (L.column.x1 - L.column.x0);
  const dv = deva(lang);
  let fit = fitLines(text, { maxW: w, maxLines: lines, base, family: f.family, weight: f.weight, upper: upper && !dv });
  if (maxH) while (fit.size > 24 && fit.lines.length * fit.size * (dv ? 1.3 : lineHeight) > maxH)
    fit = fitLines(text, { maxW: w, maxLines: lines, base: Math.floor(fit.size * .92), family: f.family, weight: f.weight, upper: upper && !dv });
  return (
    <Txt id={id} style={{ fontFamily: f.family, fontWeight: f.weight, fontSize: fit.size, lineHeight: dv ? 1.3 : lineHeight,
                          whiteSpace: 'nowrap', textShadow: '0 6px 24px rgba(0,0,0,.55)', ...style }}>
      {fit.lines.map((l, i) => <div key={i}>{l}</div>)}
    </Txt>
  );
}

export const Pill = ({ children, id, style }) => (
  <Txt id={id} style={{ display: 'inline-block', font: `900 32px/1 ${FONTS.ui}`, letterSpacing: 3, textTransform: 'uppercase', color: '#111',
                        background: 'var(--accent)', padding: '14px 28px 12px', borderRadius: 60, boxShadow: '0 10px 30px rgba(0,0,0,.35)', ...style }}>{children}</Txt>
);

// Entrance for a beat's card: a spring (pop) or a short slide, picked per video in look.js.
export function useEnter(startSec, kind = 'spring') {
  const { frame, fps } = useT();
  const s = spring({ frame: frame - Math.round(startSec * fps), fps, config: { damping: 15, stiffness: 170 } });
  return kind === 'slide' ? { opacity: Math.min(1, s * 1.4), transform: `translateY(${(1 - s) * 40}px)` }
    : { opacity: Math.min(1, s * 1.6), transform: `scale(${.82 + .18 * s})` };
}

// Width and height of a floating label made of rows [{text, font, size}], for placeLabels.
export function labelBox(rows, pad = 10) {
  let w = 0, h = 0;
  for (const r of rows) {
    if (!r.text) continue;
    w = Math.max(w, measureText({ text: r.text, fontFamily: r.font, fontSize: r.size, fontWeight: r.weight || '400' }).width);
    h += r.size * 1.12;
  }
  return { w: w + pad * 2, h: h + pad };
}

export function Label({ at, children, id, style }) {
  if (!at) return null;
  return (
    <Txt id={id} style={{ position: 'absolute', left: at.x, top: at.y, transform: 'translate(-50%, -100%)', textAlign: 'center',
                          whiteSpace: 'nowrap', padding: '0 10px 10px', textShadow: '0 3px 12px rgba(0,0,0,.85)', ...style }}>{children}</Txt>
  );
}
