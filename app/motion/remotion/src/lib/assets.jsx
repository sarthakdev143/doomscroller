// Models and map data. render.mjs downloads the CC0 glTF catalog (models.json) into the public dir before bundling
// and lists what it got in props.assets.models; anything missing gets a stylised procedural stand-in.
import { useEffect, useState } from 'react';
import { continueRender, delayRender, cancelRender, staticFile } from 'remotion';
import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { RoundedBoxGeometry } from 'three/addons/geometries/RoundedBoxGeometry.js';
import * as SkeletonUtils from 'three/addons/utils/SkeletonUtils.js';
import CATALOG from '../models.json';
import { M } from './look.js';

export { CATALOG };
const loaded = new Map();

// The model key for an item: its own model, the script's, a money-type unit's, its emoji, then its name; '' = tile.
export function pickModel(item, data = {}) {
  if (item.model && CATALOG.models[item.model]) return item.model;
  if (data.model && CATALOG.models[data.model]) return data.model;
  const u = String(data.unit || '').toLowerCase();
  for (const [w, k] of Object.entries(CATALOG.units)) if (u.includes(w)) return k;
  const e = String(item.emoji || '').trim();
  if (CATALOG.emoji[e]) return CATALOG.emoji[e];
  const name = ` ${String(item.name || item.title || item.label || '').toLowerCase()} `;
  for (const [w, k] of Object.entries(CATALOG.words)) if (name.match(new RegExp(`[^a-z]${w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}[^a-z]`))) return k;
  return '';
}
export const dimOf = key => (CATALOG.models[key] || {}).dim || 'h';

// A line-up reads as one family: items with no model of their own borrow models of the family most items have.
export function fillGaps(keys) {
  const kinds = keys.filter(Boolean).map(k => CATALOG.models[k].kind);
  if (!kinds.length || kinds.length === keys.length) return keys;
  const kind = kinds.sort((a, b) => kinds.filter(x => x === b).length - kinds.filter(x => x === a).length)[0];
  // The line-up's own models of that family first, then the rest of the family.
  const mates = [...new Set([...keys.filter(k => k && CATALOG.models[k].kind === kind),
    ...Object.keys(CATALOG.models).filter(k => CATALOG.models[k].kind === kind && CATALOG.models[k].uuid)])];
  let gap = 0;
  return keys.map(k => k || mates[gap++ % mates.length]);
}

// Load the glTF scenes for `keys` (and the world map when `geo`), holding the render until they are in.
export function useAssets(keys, available = [], geo = false) {
  const [state, set] = useState(null);
  const [handle] = useState(() => delayRender('motion assets'));
  useEffect(() => {
    const want = [...new Set(keys.filter(k => k && available.includes(k)))];
    Promise.all([
      ...want.map(k => {
        if (!loaded.has(k)) loaded.set(k, new GLTFLoader().loadAsync(staticFile(`models/${k}.glb`)).then(g => g.scene).catch(() => null));
        return loaded.get(k).then(s => [k, s]);
      }),
      geo ? countries().then(c => ['__geo', c]) : null,
    ].filter(Boolean)).then(rows => { set(Object.fromEntries(rows)); continueRender(handle); }).catch(e => cancelRender(e));
  }, []);
  return state;
}

// A fresh copy of model `key`, normalised: centred on x/z, standing on y=0, its measured dimension 1 unit (height for
// dim h, length for l, the cube root of its volume for v), its long side along x. userData.size is its box.
export function instance(assets, key, P, emoji = '') {
  const src = key && assets[key], spec = CATALOG.models[key];
  const obj = src ? SkeletonUtils.clone(src) : spec?.kind === 'planet' ? planet(spec) : procedural(spec ? spec.kind : 'icon', P, emoji);
  return normalise(obj, key ? dimOf(key) : 'h');
}

function normalise(obj, dim) {
  // Skinned models (Quaternius animals and people) keep a bounding sphere from before rescaling and get culled.
  obj.traverse(o => { if (o.isMesh) { o.castShadow = true; o.receiveShadow = true; o.frustumCulled = false; } });
  // Skinned models (Quaternius) are tiny raw vertices under a x100 armature: measure the posed mesh, after the world
  // matrices exist, or the normalising scale is off by orders of magnitude.
  const measure = () => { obj.updateMatrixWorld(true); obj.traverse(o => o.isSkinnedMesh && o.skeleton.update()); return new THREE.Box3().setFromObject(obj, true); };
  let box = measure(), sz = box.getSize(new THREE.Vector3());
  if (dim !== 'h' && sz.z > sz.x * 1.15) { obj.rotation.y = Math.PI / 2; box = measure(); sz = box.getSize(new THREE.Vector3()); }
  const unit = dim === 'h' ? sz.y : dim === 'l' ? Math.max(sz.x, sz.z) : Math.cbrt(sz.x * sz.y * sz.z);
  const s = 1 / Math.max(1e-6, unit), c = box.getCenter(new THREE.Vector3());
  obj.position.set(-c.x, -box.min.y, -c.z);
  const inner = new THREE.Group(); inner.add(obj); inner.scale.setScalar(s);
  const g = new THREE.Group(); g.add(inner);
  g.userData.size = sz.multiplyScalar(s);
  return g;
}

export function emojiTexture(e, size = 256) {
  const cv = document.createElement('canvas'); cv.width = cv.height = size;
  const g = cv.getContext('2d');
  g.font = `${size * .76}px "Noto Color Emoji"`; g.textAlign = 'center'; g.textBaseline = 'middle';
  g.fillText(e || '⭐', size / 2, size * .55);
  const t = new THREE.CanvasTexture(cv); t.colorSpace = THREE.SRGBColorSpace;
  return t;
}

function windowsTexture(color) {
  const cv = document.createElement('canvas'); cv.width = 128; cv.height = 512;
  const g = cv.getContext('2d'); g.fillStyle = '#0b0f18'; g.fillRect(0, 0, 128, 512);
  const r = M.rng(7);
  for (let y = 6; y < 512; y += 16) for (let x = 6; x < 128; x += 16) { g.fillStyle = r() < .55 ? color : '#1c2433'; g.fillRect(x, y, 10, 11); }
  const t = new THREE.CanvasTexture(cv); t.colorSpace = THREE.SRGBColorSpace;
  return t;
}

const gold = () => new THREE.MeshStandardMaterial({ color: '#ffc93c', metalness: 1, roughness: .28 });
const paint = c => new THREE.MeshPhysicalMaterial({ color: c, roughness: .3, clearcoat: 1, clearcoatRoughness: .15 });

// Stylised stand-ins: never a grey slab.
export function procedural(kind, P, emoji = '') {
  const g = new THREE.Group();
  if (kind === 'tower') {
    const tex = windowsTexture(P.accent);
    const m = new THREE.MeshStandardMaterial({ color: '#9fb4d0', metalness: .6, roughness: .25, map: tex, emissiveMap: tex, emissive: '#ffffff', emissiveIntensity: .6 });
    const body = new THREE.Mesh(new THREE.BoxGeometry(.24, .82, .24), m); body.position.y = .41;
    const top = new THREE.Mesh(new THREE.BoxGeometry(.16, .12, .16), m); top.position.y = .88;
    const spire = new THREE.Mesh(new THREE.ConeGeometry(.03, .14, 8), gold()); spire.position.y = .93;
    g.add(body, top, spire);
  } else if (kind === 'gold') {
    const bar = new RoundedBoxGeometry(.3, .1, .14, 2, .02), mat = gold();
    [[-.16, 0, -.08], [.16, 0, -.08], [0, 0, .08], [-.16, 0, .08], [.16, 0, .08], [-.08, 1, 0], [.08, 1, 0], [0, 2, 0]].forEach(([x, row, z]) => {
      const m = new THREE.Mesh(bar, mat); m.position.set(x, .05 + row * .1, z); g.add(m);
    });
  } else if (kind === 'person') {
    const m = paint(P.pop[0]);
    const body = new THREE.Mesh(new THREE.CapsuleGeometry(.14, .5, 6, 16), m); body.position.y = .39;
    const head = new THREE.Mesh(new THREE.SphereGeometry(.11, 24, 16), m); head.position.y = .88;
    g.add(body, head);
  } else if (kind === 'phone') {
    const body = new THREE.Mesh(new RoundedBoxGeometry(.48, 1, .06, 4, .06), paint('#1b1d24'));
    const screen = new THREE.Mesh(new THREE.PlaneGeometry(.42, .9), new THREE.MeshBasicMaterial({ color: P.accent2 }));
    body.position.y = .5; screen.position.set(0, .5, .031); g.add(body, screen);
  } else {
    // The emoji tile: a glossy rounded block with the emoji on its face.
    const tile = new THREE.Mesh(new RoundedBoxGeometry(1, 1, .28, 6, .16), paint(kind === 'box' ? P.pop[1] : P.accent2));
    tile.position.y = .5;
    const face = new THREE.Mesh(new THREE.PlaneGeometry(.8, .8), new THREE.MeshBasicMaterial({ map: emojiTexture(emoji), transparent: true }));
    face.position.set(0, .5, .145); g.add(tile, face);
  }
  return g;
}

// Drawn worlds (catalog entries with kind "planet"): a sphere with a painted surface, a glow for stars, rings for Saturn.
function planet(spec) {
  const r = M.rng(M.hash(spec.tint)), cv = document.createElement('canvas'); cv.width = 1024; cv.height = 512;
  const g = cv.getContext('2d'), base = new THREE.Color(spec.tint);
  g.fillStyle = base.getStyle(); g.fillRect(0, 0, 1024, 512);
  for (let q = 0; q < 260; q++) {   // blotches: craters, continents, storms
    const c = base.clone().offsetHSL(0, (r() - .5) * .2, (r() - .5) * .25);
    if (spec.land && r() < .5) c.set(spec.land).offsetHSL(0, 0, (r() - .5) * .1);
    g.fillStyle = c.getStyle(); g.globalAlpha = .35 + .5 * r();
    g.beginPath(); g.ellipse(r() * 1024, r() * 512, 6 + r() * (spec.land ? 70 : 28), 4 + r() * (spec.land ? 40 : 22), r() * 3, 0, 7); g.fill();
  }
  const map = new THREE.CanvasTexture(cv); map.colorSpace = THREE.SRGBColorSpace;
  const mat = spec.glow ? new THREE.MeshBasicMaterial({ map, color: new THREE.Color(1.6, 1.3, 1) })
    : new THREE.MeshStandardMaterial({ map, roughness: .9, metalness: 0 });
  const grp = new THREE.Group(), ball = new THREE.Mesh(new THREE.SphereGeometry(.5, 64, 32), mat);
  ball.position.y = .5; grp.add(ball);
  if (spec.ring) {
    const ring = new THREE.Mesh(new THREE.RingGeometry(.62, .95, 96), new THREE.MeshStandardMaterial({ color: spec.ring, side: THREE.DoubleSide, roughness: .8, transparent: true, opacity: .85 }));
    ring.rotation.x = -Math.PI / 2 + .45; ring.position.y = .5; grp.add(ring);
  }
  return grp;
}

// Swap an object to a dark glossy silhouette and back (the ranking teaser).
export function silhouette(obj, P) {
  const dark = new THREE.MeshStandardMaterial({ color: '#05060a', roughness: .35, metalness: .7, emissive: new THREE.Color(P.rim), emissiveIntensity: .08 });
  const orig = new Map();
  obj.traverse(o => { if (o.isMesh) orig.set(o, o.material); });
  return on => orig.forEach((m, o) => { o.material = on ? dark : m; });
}

// Soft round points (dust, sparkles).
export function dots(n, spread, color, size, seed = 3) {
  const cv = document.createElement('canvas'); cv.width = cv.height = 64;
  const g = cv.getContext('2d'), gr = g.createRadialGradient(32, 32, 0, 32, 32, 32);
  gr.addColorStop(0, 'rgba(255,255,255,1)'); gr.addColorStop(.4, 'rgba(255,255,255,.5)'); gr.addColorStop(1, 'rgba(255,255,255,0)');
  g.fillStyle = gr; g.fillRect(0, 0, 64, 64);
  const r = M.rng(seed), pos = [];
  for (let i = 0; i < n; i++) pos.push((r() - .5) * spread.x, r() * spread.y, (r() - .5) * spread.z);
  const geo = new THREE.BufferGeometry(); geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
  const p = new THREE.Points(geo, new THREE.PointsMaterial({ map: new THREE.CanvasTexture(cv), color, size, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, opacity: .7 }));
  p.frustumCulled = false;
  return p;
}

// ---- World map: a small TopoJSON decoder for world-atlas countries-110m (Natural Earth, public domain) ----
let geo = null;
export function countries() {
  return geo || (geo = fetch(staticFile('countries-110m.json')).then(r => r.json()).then(topo => {
    const [sx, sy] = topo.transform.scale, [tx, ty] = topo.transform.translate;
    const arcs = topo.arcs.map(a => { let x = 0, y = 0; return a.map(([dx, dy]) => [(x += dx) * sx + tx, (y += dy) * sy + ty]); });
    const ring = ids => ids.flatMap((id, j) => { const a = id < 0 ? arcs[~id].slice().reverse() : arcs[id]; return j ? a.slice(1) : a; });
    return topo.objects.countries.geometries.map(g => ({
      id: g.id, name: g.properties.name,
      polys: g.type === 'Polygon' ? [g.arcs.map(ring)] : g.type === 'MultiPolygon' ? g.arcs.map(p => p.map(ring)) : [],
    }));
  }));
}
