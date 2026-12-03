import React from 'react';
import { Composition } from 'remotion';
import { withFonts } from './lib/ui.jsx';
import LAYOUT from './layout.json';
import Ranking from './templates/Ranking.jsx';
import rankingSample from '../../samples/ranking_en.json';

// One composition per template; the id is the script's "template". Props are the script JSON plus the pipeline's
// timing (scenes_t, words, duration, fps); see docs/saas/motion-engine.md.
const TEMPLATES = {
  ranking: [withFonts(Ranking, 'ranking'), rankingSample],
};

// Studio preview of a bare script: three seconds a beat and evenly spread words, so a sample opens without the pipeline.
function timed(props) {
  if (props.scenes_t) return props;
  const lines = props.template === 'ranking' || props.items
    ? [props.hook, ...(props.items || []).map(i => i.say), props.outro] : (props.scenes || props.beats || []).map(s => s.say);
  const scenes_t = lines.map((_, i) => ({ start: i * 3, voice: i * 3 + .2, end: i * 3 + 3 }));
  const words = lines.flatMap((l, i) => { const ws = String(l || '').split(/\s+/).filter(Boolean); return ws.map((w, j) => ({ text: w, start: i * 3 + .2 + j * 2.6 / ws.length, end: i * 3 + .2 + (j + 1) * 2.6 / ws.length })); });
  return { lang: 'en', tone: 'curious', fps: 30, layout: LAYOUT, ...props, scenes_t, words, duration: lines.length * 3 };
}

export const RemotionRoot = () => (
  <>
    {Object.entries(TEMPLATES).map(([id, [component, sample]]) => (
      <Composition key={id} id={id} component={component} width={1080} height={1920} fps={30} durationInFrames={300}
        defaultProps={sample}
        calculateMetadata={({ props }) => {
          const p = timed(props);
          return { props: p, fps: p.fps || 30, durationInFrames: Math.max(1, Math.round(p.duration * (p.fps || 30))) };
        }} />
    ))}
  </>
);
