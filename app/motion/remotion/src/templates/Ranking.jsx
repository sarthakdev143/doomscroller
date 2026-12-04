// 3D ranking: items revealed smallest to biggest as real objects on pedestals. Hook: the whole line-up as dark
// silhouettes (the poster frame), a slow push. Each item: the camera travels to it, it lights up with a bounce and a
// floor shockwave while its card counts up; the #1 is held as a silhouette a beat longer, then revealed (tilt up if
// tall). Outro: a pull-back reveal of the whole line-up at true scale, labelled.
import React, { useMemo } from 'react';
import * as THREE from 'three';
import { Stage3D } from '../lib/stage.jsx';
import { dimOf, dots, fillGaps, instance, pickModel, silhouette, useAssets } from '../lib/assets.jsx';
import { cameraAt, projector, shot, union } from '../lib/camera.js';
import { M, counted, sceneAt } from '../lib/look.js';
import { placeLabels, useLayout, zoneRect } from '../lib/layout.jsx';
import { FONTS } from '../lib/fonts.js';
import { Fit, Label, Pill, Zone, labelBox, useEnter, useT } from '../lib/ui.jsx';

const WORDS = { en: { top: n => `Top ${n}`, pick: 'Your pick? 👇' }, hi: { top: n => `टॉप ${n}`, pick: 'आपका जवाब? 👇' },
                mr: { top: n => `टॉप ${n}`, pick: 'तुमचं उत्तर? 👇' } };
const MOVES = ['orbit', 'push', 'crane', 'orbit', 'push', 'crane'];

function build(data, lk, assets, keys) {
  const P = lk.P, root = new THREE.Group(), items = data.items;
  const vmax = Math.max(...items.map(it => it.value));
  let x = 0, prevHalf = 0;
  const out = items.map((it, j) => {
    const obj = instance(assets, keys[j], P, it.emoji, it.name);
    const volume = (data.measure || (dimOf(keys[j]) === 'v' ? 'volume' : 'linear')) === 'volume';
    // Volume-type amounts (money, mass) grow as the cube root, so 35x the value is 3.3x the size, not a dull slab
    // next to a tower; lengths and heights stay at true linear scale and the camera frames each one on its own.
    const s = volume ? 3.6 * Math.cbrt(it.value / vmax) : 6 * it.value / vmax;
    obj.scale.setScalar(s);
    const size = obj.userData.size.clone().multiplyScalar(s);
    const r = Math.max(.35, Math.max(size.x, size.z) * .62 + .12);
    x += prevHalf + (j ? .7 + .08 * 6 : 0) + r; prevHalf = r;
    const ped = new THREE.Mesh(new THREE.CylinderGeometry(r, r * 1.04, .12, 48),
      new THREE.MeshStandardMaterial({ color: new THREE.Color(P.floor).lerp(new THREE.Color('#ffffff'), .12), metalness: .5, roughness: .3 }));
    ped.position.set(x, .06, 0); ped.receiveShadow = true;
    const ring = new THREE.Mesh(new THREE.TorusGeometry(r * 1.02, .018 + r * .01, 8, 72), new THREE.MeshBasicMaterial({ color: new THREE.Color(P.accent).multiplyScalar(2.2) }));
    ring.rotation.x = Math.PI / 2; ring.position.set(x, .125, 0);
    const wave = new THREE.Mesh(new THREE.RingGeometry(.92, 1, 72), new THREE.MeshBasicMaterial({ color: new THREE.Color(P.accent).multiplyScalar(2.5), transparent: true, depthWrite: false, side: THREE.DoubleSide }));
    wave.rotation.x = -Math.PI / 2; wave.position.set(x, .02, 0);
    obj.position.set(x, .12, 0);
    root.add(ped, ring, wave, obj);
    return { obj, base: s, ped, ring, wave, size, r, x, sil: silhouette(obj, P), tall: size.y > 1.4 * Math.max(size.x, size.z),
             c: new THREE.Vector3(x, .12 + size.y / 2, 0) };
  });
  const shift = -x / 2;
  root.position.x = shift;
  for (const o of out) { o.c.x += shift; o.x += shift; }
  const all = union(out.map(o => ({ c: o.c, s: new THREE.Vector3(o.r * 2, o.size.y + .12, o.r * 2) })));
  const span = Math.max(all.s.x, all.s.y);
  const dust = dots(500, new THREE.Vector3(span * 2.5, span * 1.2, span * 1.5), new THREE.Color(P.accent2), .05 * span / 6 + .02, 11);
  const spark = dots(180, new THREE.Vector3(0, 0, 0), new THREE.Color(P.accent).multiplyScalar(2), .12, 5);
  const rnd = M.rng(19), vel = Array.from({ length: 180 }, () => [(rnd() - .5) * 5, 3 + rnd() * 6, (rnd() - .5) * 5]);
  root.add(dust, spark);
  return { root, items: out, all, dust, spark, vel };
}

function Ranking({ data, lk }) {
  const { t } = useT(), L = useLayout();
  const words = WORDS[data.lang] || WORDS.en, n = data.items.length, S = data.scenes_t;
  const keys = useMemo(() => fillGaps(data.items.map(it => pickModel(it, data))), [data]);
  const assets = useAssets(keys, data.assets?.models || []);
  const set = useMemo(() => assets && build(data, lk, assets, keys), [assets]);
  const { i, s, k } = sceneAt(S, t);
  const card = useEnter(i === 0 ? 0 : s.voice - .05, lk.pop);
  if (!set) return null;

  // The #1 is held a beat longer: revealed on its name (the pipeline's reveal, where the music drops and the hit lands).
  const revealAt = j => j === n - 1 ? data.reveal ?? S[j + 1].voice + .55 : S[j + 1].voice - .05;
  set.items.forEach((o, j) => {
    const dt = t - revealAt(j), on = dt >= 0;
    o.sil(!on);
    const bounce = on ? 1 + .14 * Math.exp(-5 * dt) * Math.sin(dt * 13) : 1;
    o.obj.scale.setScalar(o.base * bounce);
    if (!o.tall) o.obj.rotation.y = .3 * Math.sin(t * .35 + j);
    o.ring.material.color.set(lk.P.accent).multiplyScalar(i === j + 1 ? 3 : on ? 1.6 : .5);
    const w = M.clamp(dt / .9);
    o.wave.visible = on && w < 1; o.wave.scale.setScalar(o.r * (1 + 4 * M.easeOut(w))); o.wave.material.opacity = 1 - w;
  });
  // #1 sparkles: a burst from the winner's top.
  const top = set.items[n - 1], dt = t - revealAt(n - 1), pos = set.spark.geometry.attributes.position;
  set.spark.visible = dt > 0 && dt < 3;
  if (set.spark.visible) {
    const sc = Math.max(1, top.size.y / 3);
    set.vel.forEach(([vx, vy, vz], q) => pos.setXYZ(q, top.x + vx * dt * sc * .6, top.size.y + .2 + (vy * dt - 4.9 * dt * dt) * sc * .6, vz * dt * sc * .6));
    pos.needsUpdate = true; set.spark.material.opacity = 1 - M.span(dt, 1.8, 1.2);
  }
  set.dust.rotation.y = t * .01;

  const shotFor = (b, kk) => {
    const base = { fov: lk.lens };
    // Wide shots look down the line-up at a three-quarter angle, so it recedes in depth instead of shrinking to a strip.
    if (b === 0) return shot({ ...base, c: set.all.c, s: set.all.s, move: 'push', yaw: .85 * lk.dir, pitch: .12, fill: .75, amount: .6, dof: .9 }, kk);
    if (b > n) return shot({ ...base, c: set.all.c, s: set.all.s, move: 'pull', yaw: -.7 * lk.dir, pitch: .22, fill: .8, amount: .5, dof: .6 }, kk);
    const o = set.items[b - 1], last = b === n;
    const move = last ? (o.tall ? 'rise' : 'push') : MOVES[(b + lk.offset) % MOVES.length];
    return shot({ ...base, c: o.c, s: new THREE.Vector3(Math.max(o.size.x, o.size.z) * 1.1, o.size.y * 1.05, Math.max(o.size.x, o.size.z) * 1.1),
                  move, yaw: .36 * lk.dir * (b % 2 ? 1 : -1), pitch: .15, fill: .58 }, kk);
  };
  const pose = cameraAt(S, t, shotFor, lk.T);
  const focusItem = i >= 1 && i <= n ? set.items[i - 1] : null;
  const light = { c: focusItem ? focusItem.c : set.all.c, r: focusItem ? Math.max(focusItem.size.y, focusItem.r * 2) : Math.max(set.all.s.x, set.all.s.y) / 2 };

  // Outro labels: emoji and value over each object, the biggest first.
  let labels = null;
  if (i > n) {
    const proj = projector(pose), f = FONTS.pick(data.lang, 'display');
    const want = set.items.map((o, j) => {
      const p = proj(new THREE.Vector3(o.x, o.size.y + .25, 0));
      const it = data.items[j], box = labelBox([{ text: '😀', font: FONTS.emoji, size: 54 }, { text: it.shown, font: f.family, size: 46, weight: f.weight }]);
      return { id: j, x: p.x, y: p.y, w: box.w, h: box.h, prio: j };
    });
    const at = placeLabels(want, L, [zoneRect(L, 'title'), zoneRect(L, 'info')]);
    const fade = M.span(t, s.start + .4, .4);
    labels = set.items.map((o, j) => (
      <Label key={j} id={`label${j}`} at={at[j]} style={{ opacity: fade }}>
        <div style={{ font: `54px/1.1 ${FONTS.emoji}` }}>{j === n - 1 ? '👑' : data.items[j].emoji}</div>
        <div style={{ font: `46px/1.1 ${FONTS.display}`, color: 'var(--accent)' }}>{data.items[j].shown}</div>
      </Label>
    ));
  }

  const it = focusItem && data.items[i - 1];
  const g = M.easeOut(counted(s, t));
  const out = i >= 1 && i <= n ? 1 - M.span(k, .93, .07) : 1;
  return (
    <>
      <Stage3D lk={lk} scale={data.gl_scale} pose={pose} light={light} opt={{ fogFar: 60 + Math.max(set.all.s.x, set.all.s.y) * 6 }}>
        <primitive object={set.root} />
      </Stage3D>
      <Zone name="title">
        {i === 0 ? <Fit id="kicker" text={`${words.top(n)} • ${data.unit}`} lang={data.lang} base={34} lines={1} upper style={{ color: 'var(--accent)', letterSpacing: 4 }} />
          : <Fit id="title" text={data.title} lang={data.lang} role="display" base={64} lines={2} maxH={200} upper />}
      </Zone>
      <Zone name="info">
        {i === 0 && <Fit id="hook-title" text={data.title} lang={data.lang} role="display" base={128} lines={3} maxH={380} upper />}
        {it && (
          <div style={{ ...card, opacity: card.opacity * out, display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 14 }}>
            <Pill id="rank">{`#${n - i + 1}`}</Pill>
            <Fit id="name" text={it.name} lang={data.lang} base={76} lines={1} />
            <Fit id="value" text={M.counting(it.shown, g)} lang={data.lang} role="display" base={150} lines={1} style={{ color: 'var(--accent)' }} />
          </div>
        )}
        {i > n && (
          <div style={{ ...card, display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 18 }}>
            <Pill id="pick">{words.pick}</Pill>
          </div>
        )}
      </Zone>
      {labels}
    </>
  );
}

export default Ranking;
