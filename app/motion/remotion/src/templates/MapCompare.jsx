// True size of countries: each country's real outline (world-atlas / Natural Earth), drawn in an equal-area projection
// around its own centre so areas compare honestly, extruded into a glossy slab. They stack on one centre, smallest on
// top: each beat a bigger country rises underneath and the camera cranes back so it fits (a zoom-out reveal).
// Hook (poster): the finished stack from above in silhouette colours. Outro: a slow orbit over the whole stack.
import React, { useMemo } from 'react';
import * as THREE from 'three';
import { Stage3D } from '../lib/stage.jsx';
import { useAssets } from '../lib/assets.jsx';
import { cameraAt, shot } from '../lib/camera.js';
import { M, counted, sceneAt } from '../lib/look.js';
import { Fit, Pill, Zone, useEnter, useT } from '../lib/ui.jsx';

const ALIASES = { 'united states': 'united states of america', usa: 'united states of america', us: 'united states of america',
  uk: 'united kingdom', britain: 'united kingdom', 'great britain': 'united kingdom', drc: 'dem. rep. congo',
  'democratic republic of the congo': 'dem. rep. congo', 'south korea': 'south korea', czechia: 'czechia' };
const WORDS = { en: { real: 'Real size', pick: 'Which one surprised you? 👇' }, hi: { real: 'असली साइज़', pick: 'आपको किसने चौंकाया? 👇' },
                mr: { real: 'खरा आकार', pick: 'तुम्हाला कशाने थक्क केलं? 👇' } };
const KM = 111.32, UNIT = 100;   // km per degree of latitude; km per world unit

export function findCountry(list, name) {
  const want = String(name || '').trim().toLowerCase(), alias = ALIASES[want] || want;
  return list.find(c => c.name.toLowerCase() === alias) || list.find(c => c.name.toLowerCase().startsWith(alias));
}

// Rings of [lon, lat] around the country's centre in km-true units (a sinusoidal projection about its own centre).
function shapes(country) {
  const big = country.polys.reduce((a, p) => (p[0].length > a[0].length ? p : a));
  const lon0 = big[0].reduce((s, p) => s + p[0], 0) / big[0].length, lat0 = big[0].reduce((s, p) => s + p[1], 0) / big[0].length;
  const proj = ([lon, lat]) => {
    const dl = ((lon - lon0 + 540) % 360) - 180;   // across the antimeridian (Russia's far east) stays contiguous
    return new THREE.Vector2(dl * Math.cos(lat * Math.PI / 180) * KM / UNIT, (lat - lat0) * KM / UNIT);
  };
  return country.polys.map(poly => {
    const s = new THREE.Shape(poly[0].map(proj));
    for (const hole of poly.slice(1)) s.holes.push(new THREE.Path(hole.map(proj)));
    return s;
  });
}

function build(data, lk, list) {
  const P = lk.P, root = new THREE.Group();
  const out = data.countries.map((c, j) => {
    const found = findCountry(list, c.name);
    const geoShapes = found ? shapes(found) : [new THREE.Shape([[-1, -1], [1, -1], [1, 1], [-1, 1]].map(([x, y]) => new THREE.Vector2(x, y)))];
    const geo = new THREE.ExtrudeGeometry(geoShapes, { depth: 1, bevelEnabled: false, curveSegments: 2 });
    geo.rotateX(-Math.PI / 2);   // lie flat, extruded upward
    geo.computeBoundingBox();
    const bb = geo.boundingBox, cx = (bb.min.x + bb.max.x) / 2, cz = (bb.min.z + bb.max.z) / 2;
    geo.translate(-cx, 0, -cz);
    const size = bb.getSize(new THREE.Vector3());
    const color = new THREE.Color(P.pop[j % P.pop.length]);
    const mesh = new THREE.Mesh(geo, new THREE.MeshPhysicalMaterial({ color, roughness: .3, clearcoat: 1, clearcoatRoughness: .2, emissive: color, emissiveIntensity: .1 }));
    mesh.castShadow = true; mesh.receiveShadow = true;
    const edge = new THREE.LineSegments(new THREE.EdgesGeometry(geo, 30), new THREE.LineBasicMaterial({ color: color.clone().multiplyScalar(2.2) }));
    const g = new THREE.Group(); g.add(mesh, edge); root.add(g);
    return { g, size, thick: Math.max(.15, Math.sqrt(size.x * size.z) * .035), found: !!found };
  });
  return { root, items: out };
}

function MapCompare({ data, lk }) {
  const { t } = useT();
  const words = WORDS[data.lang] || WORDS.en, S = data.scenes_t, n = data.countries.length;
  const assets = useAssets([], [], true);
  const set = useMemo(() => assets && build(data, lk, assets.__geo), [assets]);
  const { i, s, k } = sceneAt(S, t);
  const card = useEnter(i === 0 ? 0 : s.voice - .05, lk.pop);
  if (!set) return null;

  // Visible countries stack smallest on top; each rises (grows from flat) when its beat starts.
  const shown = j => i === 0 || i > n || j < i;
  let y = 0;
  for (let j = n - 1; j >= 0; j--) {
    const o = set.items[j], grow = i === j + 1 ? M.easeOut(M.clamp((t - S[j + 1].voice + .1) / .8)) : shown(j) ? 1 : 0;
    o.g.visible = grow > 0;
    o.g.scale.set(1, Math.max(.001, o.thick * grow), 1);
    o.g.position.y = y;
    y += o.thick * grow;
  }
  const fit = j => { const o = set.items[j]; return { c: new THREE.Vector3(0, 0, 0), s: new THREE.Vector3(o.size.x, Math.max(o.size.x, o.size.z) * .5, o.size.z) }; };
  const shotFor = (b, kk) => {
    if (b === 0 || b > n) { const f = fit(n - 1); return shot({ ...f, move: b ? 'orbit' : 'push', yaw: .3 * lk.dir, pitch: .95, fill: .62, fov: lk.lens, amount: .5, dof: .3 }, kk); }
    const a = fit(Math.max(0, b - 2)), z = fit(b - 1), e = M.smooth(kk);
    return shot({ c: a.c, s: a.s.clone().lerp(z.s, e), move: 'drift', yaw: .25 * lk.dir, pitch: .9, fill: .6, fov: lk.lens, dof: .3 }, kk);
  };
  const pose = cameraAt(S, t, shotFor, lk.T);
  const big = set.items[n - 1].size;
  const c = data.countries[i - 1];
  return (
    <>
      <Stage3D lk={lk} scale={data.gl_scale} pose={pose} light={{ c: new THREE.Vector3(), r: Math.max(big.x, big.z) / 2 }} opt={{ fogNear: 400, fogFar: 2000 }}>
        <primitive object={set.root} />
      </Stage3D>
      <Zone name="title">
        {i === 0 ? <Fit id="kicker" text={words.real} lang={data.lang} base={34} lines={1} upper style={{ color: 'var(--accent)', letterSpacing: 4 }} />
          : <Fit id="title" text={data.title} lang={data.lang} role="display" base={64} lines={2} maxH={200} upper />}
      </Zone>
      <Zone name="info">
        {i === 0 && <Fit id="hook-title" text={data.title} lang={data.lang} role="display" base={124} lines={3} maxH={380} upper />}
        {c && (
          <div style={{ ...card, opacity: card.opacity * (1 - M.span(k, .93, .07)), display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 12 }}>
            <Fit id="name" text={`${c.flag} ${c.name}`} lang={data.lang} base={76} lines={1} />
            <Fit id="value" text={M.counting(c.shown, M.easeOut(counted(s, t)))} lang={data.lang} role="display" base={140} lines={1} style={{ color: 'var(--accent)' }} />
          </div>
        )}
        {i > n && <div style={card}><Pill id="pick">{words.pick}</Pill></div>}
      </Zone>
    </>
  );
}
export default MapCompare;
