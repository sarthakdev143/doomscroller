// Kinetic facts: one idea per beat, each with its own 3D hero (a real model when the emoji or words map to one, else a
// glossy emoji tile) on a glowing plinth, the heroes set out along a gallery the camera travels through. Each beat
// gets one move from a seeded cycle (orbit, push, crane, rise); stat beats count their number up in the info zone.
// The headline is shown only when it adds words the narrator is not saying (no word twice on screen).
import React, { useMemo } from 'react';
import * as THREE from 'three';
import { Sequence } from 'remotion';
import { Stage3D } from '../lib/stage.jsx';
import { dots, instance, pickModel, useAssets } from '../lib/assets.jsx';
import { cameraAt, shot } from '../lib/camera.js';
import { M, counted, sceneAt } from '../lib/look.js';
import { Fit, Pill, Zone, useEnter, useT } from '../lib/ui.jsx';
import { useLayout } from '../lib/layout.jsx';

const WORDS = { en: { hook: 'Did you know?', fact: (a, b) => `Fact ${a}/${b}`, outro: 'Comment below 👇' },
                hi: { hook: 'क्या आप जानते हैं?', fact: (a, b) => `फैक्ट ${a}/${b}`, outro: 'कमेंट में बताओ 👇' },
                mr: { hook: 'तुम्हाला माहीत आहे का?', fact: (a, b) => `फॅक्ट ${a}/${b}`, outro: 'कमेंटमध्ये सांगा 👇' } };
const MOVES = ['orbit', 'push', 'crane', 'rise', 'orbit', 'push'];
const GAP = 9;

// A headline is kept only when none of its words is in the narration line (the "NIGHTS shown twice" review finding).
export function freshHeadline(headline, say) {
  const said = new Set(String(say || '').toLowerCase().match(/[\p{L}\p{N}]+/gu) || []);
  const words = String(headline || '').toLowerCase().match(/[\p{L}\p{N}]+/gu) || [];
  return words.length && !words.some(w => w.length > 2 && said.has(w)) ? headline : '';
}

function build(data, lk, assets, keys) {
  const P = lk.P, root = new THREE.Group();
  const heroes = data.scenes.map((sc, j) => {
    const obj = instance(assets, keys[j], P, sc.emoji);
    const sz = obj.userData.size, s = 2.6 / Math.max(sz.y, sz.x * .75, sz.z * .75);
    obj.scale.setScalar(s);
    const x = j * GAP, size = sz.clone().multiplyScalar(s);
    const lift = .9;
    obj.position.set(x, lift, 0);
    const plinth = new THREE.Mesh(new THREE.CylinderGeometry(1.5, 1.6, .3, 64),
      new THREE.MeshStandardMaterial({ color: new THREE.Color(P.floor).lerp(new THREE.Color('#ffffff'), .1), metalness: .6, roughness: .25 }));
    plinth.position.set(x, .6, 0);
    const halo = new THREE.Mesh(new THREE.TorusGeometry(2.4, .035, 8, 96), new THREE.MeshBasicMaterial({ color: new THREE.Color(P.pop[j % P.pop.length]).multiplyScalar(2.4) }));
    halo.position.set(x, lift + size.y / 2, -1.6);
    root.add(obj, plinth, halo);
    return { obj, halo, size, c: new THREE.Vector3(x, lift + size.y / 2, 0) };
  });
  // Dust behind the gallery only: a mote the camera flies through becomes a frame-sized additive sprite, and on
  // software GL that overdraw was the template's slowest frames.
  const dust = dots(360, new THREE.Vector3(GAP * data.scenes.length + 20, 14, 18), new THREE.Color(P.accent2), .09, 4);
  dust.position.set(GAP * (data.scenes.length - 1) / 2, 0, -13);
  root.add(dust);
  return { root, heroes, dust };
}

function Facts({ data, lk }) {
  const { t, fps } = useT(), L = useLayout();   // the hero stands in the stage zone, under the captions
  const words = WORDS[data.lang] || WORDS.en, S = data.scenes_t, scenes = data.scenes;
  const keys = useMemo(() => scenes.map(sc => pickModel(sc)), [data]);
  const assets = useAssets(keys, data.assets?.models || []);
  const set = useMemo(() => assets && build(data, lk, assets, keys), [assets]);
  const { i } = sceneAt(S, t);
  if (!set) return null;

  set.heroes.forEach((h, j) => {
    const e = M.easeOut(M.clamp((t - S[j].start + .3) / .9));
    h.obj.rotation.y = .45 * Math.sin((t - S[j].start) * .6) * lk.dir;   // a sway: a tile never turns edge-on
    h.obj.position.y = .9 + .12 * Math.sin(t * 1.6 + j);
    h.halo.rotation.z = t * .3;
    h.halo.scale.setScalar(.6 + .4 * e);
  });
  set.dust.rotation.y = t * .015;
  const shotFor = (b, kk) => {
    const h = set.heroes[b];
    return shot({ c: h.c, s: new THREE.Vector3(3.4, h.size.y + 1, 3.4), move: MOVES[(b + lk.offset) % MOVES.length],
                  yaw: .3 * lk.dir * (b % 2 ? 1 : -1), pitch: .12, fill: .32, fov: lk.lens, dof: 1.2 }, kk);
  };
  const pose = cameraAt(S, t, shotFor, lk.T);
  const hero = set.heroes[i];

  // The text layer: one card per beat, each a <Sequence> on the beat's own time. A card leaves before the next one
  // enters (never a crossfade: two cards' words on screen at once would break the no-overlap rule).
  const nFacts = scenes.filter(x => x.kind === 'fact' || x.kind === 'stat').length;
  let idx = 0;
  return (
    <>
      <Stage3D lk={lk} scale={data.gl_scale ?? .55} pose={pose} light={{ c: hero.c, r: 3 }} opt={{ fogNear: 12, fogFar: 70, bloom: .55, shift: (L.stage.y0 + L.stage.y1) / 2 - 960 }}>
        <primitive object={set.root} />
      </Stage3D>
      {scenes.map((sc, j) => {
        if (sc.kind === 'fact' || sc.kind === 'stat') idx += 1;
        const pill = sc.kind === 'hook' ? words.hook : sc.kind === 'outro' ? words.outro : sc.kind === 'stat' && sc.label ? sc.label : words.fact(idx, nFacts);
        const from = Math.round(S[j].start * fps), len = Math.max(1, Math.round(S[j].end * fps) - from);
        return (
          <Sequence key={j} from={from} durationInFrames={len} layout="none">
            <Card sc={sc} pill={pill} head={freshHeadline(sc.headline, sc.say)} data={data}
                  beat={{ voice: S[j].voice - S[j].start, count: S[j].count && S[j].count.map(c => c - S[j].start) }}
                  len={len / fps} pop={lk.pop} title={j === 0} />
          </Sequence>
        );
      })}
    </>
  );
}

// Times are local to the beat's Sequence.
function Card({ sc, pill, head, data, beat, len, pop, title }) {
  const { t } = useT();
  const enter = useEnter(title ? -1 : beat.voice - .05, pop), out = 1 - M.span(t, len - .22, .2);
  const g = M.easeOut(counted(beat, t));
  const dec = String(sc.number ?? '').includes('.') ? 1 : 0;
  const num = sc.kind === 'stat' ? `${sc.prefix || ''}${M.counting((sc.number ?? 0).toFixed(dec), g)}${sc.suffix || ''}` : '';
  const style = { ...enter, opacity: enter.opacity * out };
  return (
    <>
      <Zone name="title" style={{ gap: 16, ...style }}>
        <Pill id="pill">{pill}</Pill>
        {head && sc.kind !== 'hook' && <Fit id="headline" text={head} lang={data.lang} role="display" base={64} lines={1} upper />}
      </Zone>
      <Zone name="info" style={style}>
        {title && <Fit id="hook-title" text={data.title} lang={data.lang} role="display" base={124} lines={3} maxH={380} upper />}
        {num && <Fit id="stat" text={num} lang={data.lang} role="display" base={230} lines={1} style={{ color: 'var(--accent)' }} />}
      </Zone>
    </>
  );
}
export default Facts;
