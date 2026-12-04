import React from 'react';
import { Composition } from 'remotion';
import { withFonts } from './lib/ui.jsx';
import LAYOUT from './layout.json';
import Ranking from './templates/Ranking.jsx';
import Facts from './templates/Facts.jsx';
import Sizes from './templates/Sizes.jsx';
import BarRace from './templates/BarRace.jsx';
import MapCompare from './templates/MapCompare.jsx';
import Timeline from './templates/Timeline.jsx';
import Globe from './templates/Globe.jsx';
import Story from './templates/Story.jsx';
import ranking from '../../samples/ranking_en.json';
import facts from '../../samples/facts_en.json';
import sizes from '../../samples/sizes_en.json';
import barrace from '../../samples/barrace_en.json';
import map from '../../samples/map_en.json';
import timeline from '../../samples/timeline_en.json';
import globe from '../../samples/globe_en.json';

// One composition per template; the id is the script's "template". Props are the script JSON plus the pipeline's
// timing (scenes_t, words, duration, fps); see docs/saas/motion-engine.md.
const TEMPLATES = {
  ranking: [withFonts(Ranking, 'ranking'), ranking],
  facts: [withFonts(Facts, 'facts'), facts],
  sizes: [withFonts(Sizes, 'sizes'), sizes],
  barrace: [withFonts(BarRace, 'barrace'), barrace],
  map: [withFonts(MapCompare, 'map'), map],
  timeline: [withFonts(Timeline, 'timeline'), timeline],
  globe: [withFonts(Globe, 'globe'), globe],
  story: [withFonts(Story, 'story'), { template: 'story', title: 'Story', characters: [], scenes: [{ kind: 'hook', say: 'A film drawn from generated stills.', shots: [] }] }],
};

// Studio preview of a bare script: three seconds a beat and evenly spread words, so a sample opens without the pipeline.
function timed(props) {
  if (props.scenes_t) return props;
  const beats = props.items || props.beats || props.countries || props.events || props.places;
  const lines = props.scenes ? props.scenes.map(s => s.say) : [props.hook, ...beats.map(b => b.say), props.outro];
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
