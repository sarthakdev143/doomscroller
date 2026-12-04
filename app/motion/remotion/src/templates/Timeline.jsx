// 3D timeline: a glowing path snakes away from camera with a milestone on it per event (the event's model, or an emoji
// tile, on a plinth). Hook (poster): a crane shot over the whole path. Each beat the camera tracks along the path to
// the next milestone and settles into a push or a small orbit while the year counts in the info zone; milestones
// already passed stay lit, those ahead wait dim. Outro: a pull-back over the whole lit path.
import React, { useMemo } from 'react';
import * as THREE from 'three';
import { Stage3D } from '../lib/stage.jsx';
import { dots, instance, pickModel, useAssets } from '../lib/assets.jsx';
import { cameraAt, shot, union } from '../lib/camera.js';
import { M, counted, sceneAt } from '../lib/look.js';
import { Fit, Pill, Zone, useEnter, useT } from '../lib/ui.jsx';

const WORDS = { en: { pick: 'What comes next? 👇', from: (a, b) => `${a} → ${b}` }, hi: { pick: 'आगे क्या होगा? 👇', from: (a, b) => `${a} → ${b}` },
                mr: { pick: 'पुढे काय होईल? 👇', from: (a, b) => `${a} → ${b}` } };
const STEP = 9;

function build(data, lk, assets, keys) {
  const P = lk.P, root = new THREE.Group(), ev = data.events;
  const pts = ev.map((_, j) => new THREE.Vector3(j * STEP, 0, (j % 2 ? -1 : 1) * 2.2));
  const curve = new THREE.CatmullRomCurve3([pts[0].clone().add(new THREE.Vector3(-STEP, 0, 0)), ...pts, pts[pts.length - 1].clone().add(new THREE.Vector3(STEP, 0, 0))]);
  const tube = new THREE.Mesh(new THREE.TubeGeometry(curve, 600, .07, 8), new THREE.MeshBasicMaterial({ color: new THREE.Color(P.accent).multiplyScalar(1.8) }));
  tube.position.y = .05;
  root.add(tube);
  const stones = ev.map((e, j) => {
    const obj = instance(assets, keys[j], P, e.emoji, e.title), sz = obj.userData.size, s = 2.4 / Math.max(sz.y, sz.x * .8, sz.z * .8);
    obj.scale.setScalar(s);
    const size = sz.clone().multiplyScalar(s), at = pts[j];
    obj.position.set(at.x, .35, at.z);
    const plinth = new THREE.Mesh(new THREE.CylinderGeometry(1.3, 1.4, .35, 64), new THREE.MeshStandardMaterial({ color: new THREE.Color(P.floor).lerp(new THREE.Color('#fff'), .12), metalness: .6, roughness: .3 }));
    plinth.position.set(at.x, .175, at.z); plinth.receiveShadow = true;
    const ring = new THREE.Mesh(new THREE.TorusGeometry(1.42, .05, 8, 80), new THREE.MeshBasicMaterial({ color: new THREE.Color(P.accent) }));
    ring.rotation.x = Math.PI / 2; ring.position.set(at.x, .36, at.z);
    root.add(obj, plinth, ring);
    return { obj, ring, size, c: new THREE.Vector3(at.x, .35 + size.y / 2, at.z) };
  });
  const motes = dots(260, new THREE.Vector3(.1, .1, .1), new THREE.Color(P.accent).multiplyScalar(2), .16, 9);
  // Dust high above the path only (the camera never flies through it: see Facts.jsx).
  const dust = dots(300, new THREE.Vector3(STEP * ev.length + 30, 6, 30), new THREE.Color(P.accent2), .08, 2);
  dust.position.set(STEP * (ev.length - 1) / 2, 7, 0);
  root.add(motes, dust);
  return { root, curve, stones, motes };
}

function Timeline({ data, lk }) {
  const { t } = useT();
  const words = WORDS[data.lang] || WORDS.en, S = data.scenes_t, ev = data.events, n = ev.length;
  const keys = useMemo(() => ev.map(e => pickModel(e)), [data]);
  const assets = useAssets(keys, data.assets?.models || []);
  const set = useMemo(() => assets && build(data, lk, assets, keys), [assets]);
  const { i, s, k } = sceneAt(S, t);
  const card = useEnter(i === 0 ? 0 : s.voice - .05, lk.pop);
  if (!set) return null;

  set.stones.forEach((o, j) => {
    const lit = i > n || (i >= j + 1 && t >= S[j + 1].voice - .1);
    o.ring.material.color.set(lk.P.accent).multiplyScalar(lit ? (i === j + 1 ? 3.2 : 1.8) : .25);
    o.obj.rotation.y = Math.sin(t * .4 + j) * .35;
  });
  // Light pulses running down the path toward the future.
  const pos = set.motes.geometry.attributes.position;
  for (let q = 0; q < pos.count; q++) { const p = set.curve.getPointAt(((q / pos.count) + t * .03) % 1); pos.setXYZ(q, p.x, .1, p.z); }
  pos.needsUpdate = true;

  const all = union(set.stones.map(o => ({ c: o.c, s: new THREE.Vector3(2.8, o.size.y, 2.8) })));
  const shotFor = (b, kk) => {
    if (b === 0) return shot({ c: all.c, s: all.s, move: 'crane', yaw: -.55 * lk.dir, pitch: .35, fill: .5, fov: lk.lens, dof: .4 }, kk);
    if (b > n) return shot({ c: all.c, s: all.s, move: 'pull', yaw: -.45 * lk.dir, pitch: .4, fill: .55, fov: lk.lens, dof: .3 }, kk);
    const o = set.stones[b - 1];
    // Looking back down the path from ahead of the milestone, so the next ones wait out of focus behind it.
    return shot({ c: o.c, s: new THREE.Vector3(3, o.size.y + .6, 3), move: b % 2 ? 'push' : 'orbit', yaw: -.7 * lk.dir + (b % 2 ? .15 : -.15), pitch: .14, fill: .42, fov: lk.lens, dof: 1.2 }, kk);
  };
  const pose = cameraAt(S, t, shotFor, lk.T);
  const e = i >= 1 && i <= n ? ev[i - 1] : null;
  const yearG = M.easeOut(counted(s, t, .9));
  const prevYear = i > 1 && /^\d+$/.test(ev[i - 2].year) && /^\d+$/.test(e?.year || '') ? +ev[i - 2].year : null;
  const year = e ? (prevYear !== null ? String(Math.round(M.lerp(prevYear, +e.year, yearG))) : e.year) : '';
  return (
    <>
      <Stage3D lk={lk} scale={data.gl_scale ?? .6} pose={pose} light={{ c: e ? set.stones[i - 1].c : all.c, r: e ? 4 : all.s.x / 2 }} opt={{ fogNear: 40, fogFar: 160 + all.s.x * 5, bloom: .55 }}>
        <primitive object={set.root} />
      </Stage3D>
      <Zone name="title">
        {i === 0 ? <Pill id="span">{words.from(ev[0].year, ev[n - 1].year)}</Pill>
          : <Fit id="title" text={data.title} lang={data.lang} role="display" base={64} lines={2} maxH={200} upper />}
      </Zone>
      <Zone name="info">
        {i === 0 && <Fit id="hook-title" text={data.title} lang={data.lang} role="display" base={130} lines={3} maxH={380} upper />}
        {e && (
          <div style={{ ...card, opacity: card.opacity * (1 - M.span(k, .93, .07)), display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 6 }}>
            <Fit id="year" text={year} lang="en" role="display" base={190} lines={1} style={{ color: 'var(--accent)' }} />
            <Fit id="event" text={e.title} lang={data.lang} base={62} lines={2} maxH={136} />
          </div>
        )}
        {i > n && <div style={card}><Pill id="pick">{words.pick}</Pill></div>}
      </Zone>
    </>
  );
}
export default Timeline;
