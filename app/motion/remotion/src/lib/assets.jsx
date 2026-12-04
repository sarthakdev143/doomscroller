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

// A catalog word found in text, as a whole word (any script: "टावर" as much as "tower").
function wordIn(text) {
  const s = ` ${String(text || '').toLowerCase()} `;
  for (const [w, k] of Object.entries(CATALOG.words))
    if (s.match(new RegExp(`[^\\p{L}\\p{M}]${w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}[^\\p{L}\\p{M}]`, 'u'))) return k;
  return '';
}

// The model key for an item: its own model, the script's, a money-type unit's, a word of its name (the most specific:
// "Sputnik" beats its 🛰️), its emoji, then a word of what is said about it (facts); '' = emoji tile.
export function pickModel(item, data = {}) {
  if (item.model && CATALOG.models[item.model]) return item.model;
  if (data.model && CATALOG.models[data.model]) return data.model;
  const u = String(data.unit || '').toLowerCase();
  for (const [w, k] of Object.entries(CATALOG.units)) if (u.includes(w)) return k;
  const named = wordIn([item.name, item.title, item.headline, item.label].filter(Boolean).join(' '));
  if (named) return named;
  const e = String(item.emoji || '').trim();
  return CATALOG.emoji[e] || CATALOG.emoji[e.replace(/\uFE0F/g, '')] || wordIn(item.say);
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
// seed varies a drawn form per item (two skyscrapers in one ranking are different towers).
export function instance(assets, key, P, emoji = '', seed = '') {
  const src = key && assets[key], spec = CATALOG.models[key];
  const obj = src ? SkeletonUtils.clone(src) : spec?.kind === 'planet' ? planet(spec) : procedural(spec ? spec.kind : 'icon', P, emoji, seed);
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

// A facade: rows of windows, some lit in the accent colour. cols x rows windows over the texture.
function windowsTexture(color, cols, rows, seed) {
  const cv = document.createElement('canvas'); cv.width = 16 * cols; cv.height = 16 * rows;
  const g = cv.getContext('2d'); g.fillStyle = '#0b0f18'; g.fillRect(0, 0, cv.width, cv.height);
  const r = M.rng(seed);
  for (let y = 0; y < rows; y++) for (let x = 0; x < cols; x++) {
    g.fillStyle = r() < .42 ? color : r() < .5 ? '#2a3650' : '#1a2132'; g.fillRect(x * 16 + 3, y * 16 + 3, 10, 11);
  }
  const t = new THREE.CanvasTexture(cv); t.colorSpace = THREE.SRGBColorSpace;
  return t;
}

const gold = () => new THREE.MeshStandardMaterial({ color: '#ffc93c', metalness: 1, roughness: .28 });
const paint = c => new THREE.MeshPhysicalMaterial({ color: c, roughness: .3, clearcoat: 1, clearcoatRoughness: .15 });
const metal = (c, r = .3) => new THREE.MeshStandardMaterial({ color: c, metalness: .9, roughness: r });

// A skyscraper 1 unit tall (normalised to the item's true height by the template), slim like the real ones (a
// footprint of ~1/9 of its height): 3-5 tiers stepping back, each a glass shaft with lit windows, a crown and a spire.
// The seed (the item's name) picks the silhouette: square setbacks, a round twisting stack, or a tapering needle.
function skyscraper(P, seed) {
  const r = M.rng(M.hash(seed || 'tower')), g = new THREE.Group();
  const style = Math.floor(r() * 3), tiers = 3 + Math.floor(r() * 3), spire = .06 + r() * .1, w0 = .1 + r() * .03;
  const glass = new THREE.Color(['#8fb3d9', '#9fc4c8', '#b9c2d6'][Math.floor(r() * 3)]);
  let y = 0, w = w0;
  const bodyH = 1 - spire;
  for (let i = 0; i < tiers; i++) {
    const h = bodyH * (i === 0 ? .42 : .58 / (tiers - 1)) * (i === tiers - 1 ? .9 : 1);
    const rows = Math.max(4, Math.round(h / .012)), cols = 6;
    const tex = windowsTexture(P.accent, cols, rows, M.hash(`${seed}${i}`));
    const mat = new THREE.MeshStandardMaterial({ color: glass, metalness: .55, roughness: .18, map: tex, emissiveMap: tex,
                                                 emissive: '#ffffff', emissiveIntensity: .7 });
    const top = style === 2 ? w * .78 : w;
    const geo = style === 0 ? new THREE.BoxGeometry(w, h, w)
      : new THREE.CylinderGeometry(top / 2 * (style === 1 ? 1 : .98), w / 2, h, style === 1 ? 24 : 6, 1, true);
    const shaft = new THREE.Mesh(geo, mat); shaft.position.y = y + h / 2;
    if (style === 1) shaft.rotation.y = i * .35;   // a twist up the stack, like Shanghai Tower
    const ledge = new THREE.Mesh(style === 0 ? new THREE.BoxGeometry(w * 1.08, .006, w * 1.08) : new THREE.CylinderGeometry(w * .54, w * .54, .006, 24), metal('#cfd6e2'));
    ledge.position.y = y + h;
    g.add(shaft, ledge);
    y += h; w = (style === 2 ? top : w * (.72 + r() * .12));
  }
  const crown = new THREE.Mesh(new THREE.CylinderGeometry(w * .3, w * .45, spire * .25, 12), metal('#d9dee8', .2));
  crown.position.y = y + spire * .125;
  const needle = new THREE.Mesh(new THREE.ConeGeometry(w * .12, spire * .8, 10), gold());
  needle.position.y = y + spire * .25 + spire * .4;
  const beacon = new THREE.Mesh(new THREE.SphereGeometry(w * .08, 10, 8), new THREE.MeshBasicMaterial({ color: new THREE.Color('#ff4040').multiplyScalar(3) }));
  beacon.position.y = 1;
  g.add(crown, needle, beacon);
  return g;
}

// A satellite: a foil-wrapped bus, two blue solar wings and a dish. Sputnik: the polished ball and its four antennas.
function satellite(P, sputnik) {
  const g = new THREE.Group();
  if (sputnik) {
    const ball = new THREE.Mesh(new THREE.SphereGeometry(.2, 48, 32), metal('#e6e9ef', .12));
    ball.position.y = .32; g.add(ball);
    // Four whip antennas swept back from one side, splayed a little apart (about five ball widths long).
    [[1, 1], [1, -1], [-1, 1], [-1, -1]].forEach(([a, b]) => {
      const rod = new THREE.Mesh(new THREE.CylinderGeometry(.006, .004, 1.1, 6), metal('#c9ced8'));
      rod.rotation.set(0, a * .14, Math.PI / 2 + b * .14);
      rod.position.set(-.62, .32 + b * .125, a * .125);
      g.add(rod);
    });
    return g;
  }
  const bus = new THREE.Mesh(new RoundedBoxGeometry(.22, .3, .22, 2, .02), new THREE.MeshStandardMaterial({ color: '#d4a537', metalness: 1, roughness: .35 }));
  bus.position.y = .3; g.add(bus);
  const cv = document.createElement('canvas'); cv.width = 128; cv.height = 64;
  const c2 = cv.getContext('2d'); c2.fillStyle = '#0b1f4d'; c2.fillRect(0, 0, 128, 64); c2.strokeStyle = '#6f8fd8'; c2.lineWidth = 2;
  for (let x = 0; x <= 128; x += 16) { c2.beginPath(); c2.moveTo(x, 0); c2.lineTo(x, 64); c2.stroke(); }
  for (let y = 0; y <= 64; y += 16) { c2.beginPath(); c2.moveTo(0, y); c2.lineTo(128, y); c2.stroke(); }
  const cells = new THREE.CanvasTexture(cv); cells.colorSpace = THREE.SRGBColorSpace;
  const wingMat = new THREE.MeshStandardMaterial({ map: cells, metalness: .6, roughness: .25, side: THREE.DoubleSide });
  [-1, 1].forEach(s => {
    // Wings stand face-on to the camera: flat, they vanish edge-on from a low shot.
    const wing = new THREE.Mesh(new THREE.BoxGeometry(.5, .2, .012), wingMat); wing.position.set(s * .38, .3, 0);
    const arm = new THREE.Mesh(new THREE.CylinderGeometry(.008, .008, .14, 6), metal('#aab3c2')); arm.rotation.z = Math.PI / 2; arm.position.set(s * .12, .3, 0);
    g.add(wing, arm);
  });
  const dish = new THREE.Mesh(new THREE.SphereGeometry(.09, 24, 12, 0, Math.PI * 2, 0, Math.PI / 2.6), metal('#eef1f6', .2));
  dish.material.side = THREE.DoubleSide; dish.rotation.x = Math.PI; dish.position.set(0, .5, 0);
  g.add(dish);
  return g;
}

// Stylised stand-ins: never a grey slab, and never a form of another kind (a skyscraper is never a castle).
export function procedural(kind, P, emoji = '', seed = '') {
  const g = new THREE.Group();
  if (kind === 'skyscraper') return skyscraper(P, seed || emoji);
  if (kind === 'satellite' || kind === 'sputnik') return satellite(P, kind === 'sputnik');
  if (kind === 'battery') {
    const shell = new THREE.Mesh(new THREE.CylinderGeometry(.2, .2, .8, 40), paint('#1d2230'));
    shell.position.y = .4;
    const charge = new THREE.Mesh(new THREE.CylinderGeometry(.205, .205, .3, 40), paint(P.accent)); charge.position.y = .2;
    const cap = new THREE.Mesh(new THREE.CylinderGeometry(.07, .07, .07, 24), metal('#d6dbe4')); cap.position.y = .835;
    g.add(shell, charge, cap);
  } else if (kind === 'ice') {
    // Plain transparency, not transmission: transmission costs a second scene render per frame on software GL.
    const cube = new THREE.Mesh(new RoundedBoxGeometry(.7, .7, .7, 4, .1), new THREE.MeshPhysicalMaterial({
      color: '#cfeeff', roughness: .08, metalness: .1, clearcoat: 1, transparent: true, opacity: .78 }));
    cube.position.y = .35; cube.rotation.y = .4; g.add(cube);
  } else if (kind === 'hourglass') {
    const glassMat = new THREE.MeshPhysicalMaterial({ color: '#dff3ff', roughness: .05, clearcoat: 1, transparent: true, opacity: .45, side: THREE.DoubleSide });
    const sand = new THREE.MeshStandardMaterial({ color: '#e7c27d', roughness: .8 });
    const lo = new THREE.Mesh(new THREE.ConeGeometry(.24, .36, 32, 1, true), glassMat); lo.rotation.x = Math.PI; lo.position.y = .27;
    const hi = new THREE.Mesh(new THREE.ConeGeometry(.24, .36, 32, 1, true), glassMat); hi.position.y = .63;
    const pile = new THREE.Mesh(new THREE.ConeGeometry(.2, .14, 32), sand); pile.position.y = .16;
    const top = new THREE.Mesh(new THREE.CylinderGeometry(.06, .17, .12, 32), sand); top.rotation.x = Math.PI; top.position.y = .58;
    [.04, .86].forEach(y => { const plate = new THREE.Mesh(new THREE.CylinderGeometry(.3, .3, .08, 40), gold()); plate.position.y = y; g.add(plate); });
    g.add(lo, hi, pile, top);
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
