// 3D size comparison: real objects side by side at true scale, smallest to biggest. Hook (poster): a low eye-level
// look across the whole line-up in silhouette, the giant looming behind the small human. Each beat the newest object
// rises into place and the camera pulls back until everything so far fits: one continuous zoom-out reveal. A metre
// grid on the floor and the "x times" line on the card give the scale a ruler. Outro: a slow orbit of the full set.
import React, { useMemo } from 'react';
import * as THREE from 'three';
import { Stage3D } from '../lib/stage.jsx';
import { instance, pickModel, silhouette, useAssets } from '../lib/assets.jsx';
import { cameraAt, projector, shot, union } from '../lib/camera.js';
import { M, counted, sceneAt } from '../lib/look.js';
import { placeLabels, useLayout, zoneRect } from '../lib/layout.jsx';
import { FONTS } from '../lib/fonts.js';
import { Fit, Label, Pill, Zone, labelBox, useEnter, useT } from '../lib/ui.jsx';

const WORDS = { en: { times: (r, n) => `${r}× ${n}`, scale: 'True scale', pick: 'Which one shocked you? 👇' },
                hi: { times: (r, n) => `${r}× ${n}`, scale: 'असली साइज़', pick: 'आपको क्या लगा? 👇' },
                mr: { times: (r, n) => `${r}× ${n}`, scale: 'खरा आकार', pick: 'तुम्हाला काय वाटलं? 👇' } };

function build(data, lk, assets, keys) {
  const P = lk.P, root = new THREE.Group(), items = data.items;
  const k = 12 / Math.max(...items.map(it => it.value));       // world units per metre: the biggest is 12 units
  let x = 0, prev = 0;
  const out = items.map((it, j) => {
    const obj = instance(assets, keys[j], P, it.emoji, it.name);
    const s = it.value * k;
    obj.scale.setScalar(s);
    const size = obj.userData.size.clone().multiplyScalar(s), half = size.x / 2;
    x += j ? prev + Math.max(.25, size.x * .18) + half : half;
    prev = half;
    obj.position.set(x, 0, 0);
    root.add(obj);
    return { obj, size, x, half, base: s, sil: silhouette(obj, P), c: new THREE.Vector3(x, size.y / 2, 0) };
  });
  const shift = -(out[out.length - 1].x + out[out.length - 1].half) / 2;
  root.position.x = shift;
  for (const o of out) { o.x += shift; o.c.x += shift; }
  // A metre grid (one line per metre, or every 5 m once things get big): the ruler the eye measures against.
  const step = (items[items.length - 1].value > 20 ? 5 : 1) * k;
  const grid = new THREE.GridHelper(Math.ceil(80 / step) * step * 2, Math.ceil(80 / step) * 2, new THREE.Color(P.accent2), new THREE.Color(P.accent2));
  grid.material.transparent = true; grid.material.opacity = .14; grid.position.y = .004;
  root.add(grid);
  return { root, items: out };
}

function Sizes({ data, lk }) {
  const { t } = useT(), L = useLayout();
  const words = WORDS[data.lang] || WORDS.en, n = data.items.length, S = data.scenes_t;
  const keys = useMemo(() => data.items.map(it => pickModel(it)), [data]);
  const assets = useAssets(keys, data.assets?.models || []);
  const set = useMemo(() => assets && build(data, lk, assets, keys), [assets]);
  const { i, s, k } = sceneAt(S, t);
  const card = useEnter(i === 0 ? 0 : s.voice - .05, lk.pop);
  if (!set) return null;

  set.items.forEach((o, j) => {
    // The biggest rises on its name (the pipeline's reveal, where the music drops), the others as their line starts.
    const at = j === n - 1 && data.reveal != null ? data.reveal - .1 : S[j + 1].voice - .1;
    const dt = i === 0 ? -1 : t - at, on = i > j || (i === j + 1 && dt >= 0) || i > n;
    o.sil(!on);
    const rise = i === j + 1 ? M.easeOut(M.clamp(dt / .8)) : 1;
    o.obj.scale.set(o.base, o.base * (on ? Math.max(.02, rise) : 1), o.base);
  });
  const upto = j => union(set.items.slice(0, j + 1).map(o => ({ c: o.c, s: o.size })));
  const whole = upto(n - 1);
  const shotFor = (b, kk) => {
    if (b === 0) return shot({ c: whole.c, s: whole.s, move: 'push', yaw: .5 * lk.dir, pitch: .02, fill: .62, fov: lk.lens, amount: .4, dof: .5 }, kk);
    if (b > n) return shot({ c: whole.c, s: whole.s, move: 'orbit', yaw: .2 * lk.dir, pitch: .14, fill: .66, fov: lk.lens, amount: .8, dof: .4 }, kk);
    const from = upto(Math.max(0, b - 2)), to = upto(b - 1), e = M.smooth(kk);
    // The pull-back: from the previous items to everything so far, as the new one rises.
    const c = from.c.clone().lerp(to.c, e), sz = from.s.clone().lerp(to.s, e);
    return shot({ c, s: sz, move: 'drift', yaw: .28 * lk.dir, pitch: .06, fill: .6, fov: lk.lens, dof: .7 }, kk);
  };
  const pose = cameraAt(S, t, shotFor, lk.T);
  const light = { c: whole.c, r: Math.max(whole.s.x, whole.s.y) / 2 };

  const active = i >= 1 && i <= n ? i - 1 : -1;
  const f = FONTS.pick(data.lang, 'display'), proj = projector(pose);
  const want = set.items.map((o, j) => ({ j, o })).filter(({ j }) => (i > n || (j < i && j !== active)) && i > 0).map(({ j, o }) => {
    const p = proj(new THREE.Vector3(o.x, o.size.y * 1.04 + .1, 0)), box = labelBox([{ text: data.items[j].shown, font: f.family, size: 44, weight: f.weight }]);
    return { id: j, x: p.x, y: p.y, w: box.w, h: box.h, prio: j };
  });
  const at = placeLabels(want, L, [zoneRect(L, 'title'), zoneRect(L, 'info')]);
  const it = active >= 0 && data.items[active];
  const g = M.easeOut(counted(s, t));
  const ratio = it && active > 0 ? (it.value / data.items[0].value) : 0;
  return (
    <>
      <Stage3D lk={lk} scale={data.gl_scale} pose={pose} light={light} opt={{ fogFar: 200 }}>
        <primitive object={set.root} />
      </Stage3D>
      <Zone name="title">
        {i === 0 ? <Fit id="kicker" text={words.scale} lang={data.lang} base={34} lines={1} upper style={{ color: 'var(--accent)', letterSpacing: 4 }} />
          : <Fit id="title" text={data.title} lang={data.lang} role="display" base={64} lines={2} maxH={200} upper />}
      </Zone>
      <Zone name="info">
        {i === 0 && <Fit id="hook-title" text={data.title} lang={data.lang} role="display" base={128} lines={3} maxH={380} upper />}
        {it && (
          <div style={{ ...card, opacity: card.opacity * (1 - M.span(k, .93, .07)), display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 12 }}>
            <Fit id="name" text={`${it.emoji} ${it.name}`} lang={data.lang} base={72} lines={1} />
            <Fit id="value" text={M.counting(it.shown, g)} lang={data.lang} role="display" base={160} lines={1} style={{ color: 'var(--accent)' }} />
            {ratio >= 1.5 && <Pill id="ratio">{words.times(ratio >= 10 ? Math.round(ratio) : ratio.toFixed(1), data.items[0].name)}</Pill>}
          </div>
        )}
        {i > n && <div style={card}><Pill id="pick">{words.pick}</Pill></div>}
      </Zone>
      {want.map(w => (
        <Label key={w.id} id={`label${w.id}`} at={at[w.id]} style={{ font: `44px/1.1 ${f.family}`, color: 'var(--accent)' }}>{data.items[w.id].shown}</Label>
      ))}
    </>
  );
}
export default Sizes;
