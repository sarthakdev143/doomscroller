// 3D globe: the Earth drawn from Natural Earth country shapes (world-atlas), an atmosphere glow and stars. Hook
// (poster): the whole globe turning, every pin waiting. Each beat the camera flies over the globe's surface on a great
// circle to the next place (lifting off mid-flight), then pushes in while its pin pulses and its number counts up.
// Outro: a pull-back to the whole globe with every visited pin labelled.
import React, { useMemo } from 'react';
import * as THREE from 'three';
import { Stage3D } from '../lib/stage.jsx';
import { useAssets } from '../lib/assets.jsx';
import { projector } from '../lib/camera.js';
import { M, counted, sceneAt } from '../lib/look.js';
import { placeLabels, useLayout, zoneRect } from '../lib/layout.jsx';
import { FONTS } from '../lib/fonts.js';
import { Fit, Label, Pill, Zone, labelBox, useEnter, useT } from '../lib/ui.jsx';

const R = 5;
const WORDS = { en: { places: n => `${n} places`, pick: 'Would you go? 👇' }, hi: { places: n => `${n} जगहें`, pick: 'आप जाएंगे? 👇' },
                mr: { places: n => `${n} ठिकाणं`, pick: 'तुम्ही जाल? 👇' } };

// Unit vector for a latitude/longitude, matching SphereGeometry's UVs (u = 0 at longitude -180).
export function dirOf(lat, lon) {
  const phi = (lon + 180) * Math.PI / 180, th = lat * Math.PI / 180;
  return new THREE.Vector3(-Math.cos(phi) * Math.cos(th), Math.sin(th), Math.sin(phi) * Math.cos(th));
}

function earthTexture(list) {
  const w = 2048, h = 1024, cv = document.createElement('canvas'); cv.width = w; cv.height = h;
  const g = cv.getContext('2d');
  const sea = g.createLinearGradient(0, 0, 0, h);
  sea.addColorStop(0, '#0a2340'); sea.addColorStop(.5, '#0d3a66'); sea.addColorStop(1, '#0a2340');
  g.fillStyle = sea; g.fillRect(0, 0, w, h);
  const land = '#2d6e46';   // natural land, whatever the palette: an olive Earth reads as wrong
  g.fillStyle = land; g.strokeStyle = 'rgba(255,255,255,.35)'; g.lineWidth = 1.2;
  for (const c of list) for (const poly of c.polys) {
    // Unwrap rings that cross the antimeridian, then draw them three times (shifted a world left and right).
    for (const shift of [-w, 0, w]) {
      g.beginPath();
      for (const ring of poly) {
        let prev = null;
        ring.forEach(([lon, lat], k) => {
          if (prev !== null) { while (lon - prev > 180) lon -= 360; while (prev - lon > 180) lon += 360; }
          prev = lon;
          const x = (lon + 180) / 360 * w + shift, y = (90 - lat) / 180 * h;
          if (k) g.lineTo(x, y); else g.moveTo(x, y);
        });
        g.closePath();
      }
      g.fill('evenodd'); g.stroke();
    }
  }
  // Antarctica's ring runs round the pole without closing over it: the ice south of 82°S is filled in directly.
  g.fillStyle = land; g.fillRect(0, (90 + 82) / 180 * h, w, h);
  // No anisotropic filtering: with the limb in frame, its extra taps are costly on software GL.
  const t = new THREE.CanvasTexture(cv); t.colorSpace = THREE.SRGBColorSpace;
  return t;
}

function build(data, lk, list) {
  const P = lk.P, root = new THREE.Group();
  const earth = new THREE.Mesh(new THREE.SphereGeometry(R, 128, 64), new THREE.MeshStandardMaterial({ map: earthTexture(list), roughness: .75, metalness: 0 }));
  const air = new THREE.Mesh(new THREE.SphereGeometry(R * 1.08, 64, 32), new THREE.ShaderMaterial({
    side: THREE.BackSide, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
    uniforms: { c: { value: new THREE.Color(P.accent2).multiplyScalar(1.6) } },
    vertexShader: 'varying vec3 vN; void main(){ vN = normalize(normalMatrix * normal); gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }',
    fragmentShader: 'uniform vec3 c; varying vec3 vN; void main(){ float k = pow(max(0.0, .72 + dot(vN, vec3(0, 0, 1.0))), 3.0); gl_FragColor = vec4(c * k, k); }',
  }));
  const rnd = M.rng(42), sky = [];
  for (let q = 0; q < 2400; q++) {   // a shell of stars far behind everything
    const v = new THREE.Vector3(rnd() - .5, rnd() - .5, rnd() - .5).normalize().multiplyScalar(300 + 80 * rnd());
    sky.push(v.x, v.y, v.z);
  }
  const stars = new THREE.Points(new THREE.BufferGeometry().setAttribute('position', new THREE.Float32BufferAttribute(sky, 3)),
    new THREE.PointsMaterial({ color: '#ffffff', size: 1.4, sizeAttenuation: true, transparent: true, opacity: .85, depthWrite: false, fog: false }));
  root.add(earth, air, stars);
  const pins = data.places.map(p => {
    const d = dirOf(p.lat, p.lon), g = new THREE.Group();
    const stem = new THREE.Mesh(new THREE.CylinderGeometry(.018, .018, .45, 8), new THREE.MeshStandardMaterial({ color: '#ffffff', metalness: .3, roughness: .4 }));
    stem.position.y = .225;
    const head = new THREE.Mesh(new THREE.SphereGeometry(.09, 24, 16), new THREE.MeshBasicMaterial({ color: new THREE.Color(P.accent).multiplyScalar(3) }));
    head.position.y = .47;
    const ring = new THREE.Mesh(new THREE.RingGeometry(.9, 1, 48), new THREE.MeshBasicMaterial({ color: new THREE.Color(P.accent).multiplyScalar(2.5), transparent: true, side: THREE.DoubleSide, depthWrite: false }));
    ring.rotation.x = -Math.PI / 2; ring.position.y = .01;
    g.add(stem, head, ring);
    g.position.copy(d).multiplyScalar(R);
    g.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), d);
    root.add(g);
    return { g, ring, d, top: d.clone().multiplyScalar(R + .55) };
  });
  return { root, pins };
}

// The camera for beat b at progress k: wide and turning for the hook and outro, pushing in over a place otherwise.
// Never closer than 2.7 R from the centre, and over a place the view tilts up (tilt, radians) so the Earth's limb
// arcs across the top of the frame while the place sits under the captions: the curve always reads as a planet.
function framing(data, b, k, lk) {
  const n = data.places.length;
  if (b === 0 || b > n) {
    const p0 = data.places[0], lon = (b ? data.places[n - 1].lon : p0.lon - 40) + 25 * lk.dir * k, lat = b ? 15 : 20;
    return { d: dirOf(lat, lon), dist: R * (b ? M.lerp(3.6, 4.3, M.smooth(k)) : M.lerp(4.4, 4.0, M.smooth(k))), tilt: 0 };
  }
  const p = data.places[b - 1];
  return { d: dirOf(p.lat, p.lon + 6 * lk.dir * (k - .5)), dist: R * M.lerp(3.1, 2.75, M.smooth(k)), tilt: .095 };
}

function poseAt(data, S, t, lk) {
  const { i, local, k } = sceneAt(S, t);
  let f = framing(data, i, k, lk), lift = 0;
  if (i > 0 && local < 1.2) {
    const a = framing(data, i - 1, 1, lk), b = M.easeInOut(local / 1.2);
    const q = new THREE.Quaternion().slerpQuaternions(new THREE.Quaternion(), new THREE.Quaternion().setFromUnitVectors(a.d, f.d), b);
    lift = Math.sin(Math.PI * b) * R * .7;
    f = { d: a.d.clone().applyQuaternion(q), dist: M.lerp(a.dist, f.dist, b), tilt: M.lerp(a.tilt, f.tilt, b) };
  }
  const p = f.d.clone().multiplyScalar(f.dist + lift);
  // Aim above the centre by `tilt`: up, made perpendicular to the view line (zero straight over a pole).
  const up = new THREE.Vector3(0, 1, 0).addScaledVector(f.d, -f.d.y);
  const l = up.lengthSq() > 1e-6 ? up.normalize().multiplyScalar((f.dist + lift) * Math.tan(f.tilt)) : new THREE.Vector3();
  return { p, l, fov: lk.lens, focus: f.dist + lift - R, dof: .6, d: f.d };
}

function Globe({ data, lk }) {
  const { t } = useT(), L = useLayout();
  const words = WORDS[data.lang] || WORDS.en, S = data.scenes_t, n = data.places.length;
  const assets = useAssets([], [], true);
  const set = useMemo(() => assets && build(data, lk, assets.__geo), [assets]);
  const { i, s, k } = sceneAt(S, t);
  const card = useEnter(i === 0 ? 0 : s.voice - .05, lk.pop);
  if (!set) return null;

  set.pins.forEach((p, j) => {
    const active = i === j + 1, w = active ? ((t - S[j + 1].voice) * .8) % 1 : 0;
    p.ring.visible = active && t >= S[j + 1].voice;
    p.ring.scale.setScalar(.1 + .5 * w); p.ring.material.opacity = 1 - w;
  });
  const pose = poseAt(data, S, t, lk);
  const sun = pose.d.clone().add(new THREE.Vector3(.4, .6, 0)).normalize();
  const place = i >= 1 && i <= n ? data.places[i - 1] : null;

  // Labels for visited pins on the side facing the camera (the active one is on the card instead).
  const proj = projector(pose), f = FONTS.pick(data.lang, 'ui');
  const want = set.pins.map((p, j) => ({ p, j })).filter(({ p, j }) => (i > n || (j < i - 1)) && p.d.dot(pose.d) > .35).map(({ p, j }) => {
    // Measured as drawn (emoji included, the same face), so a label placed inside the safe area stays inside it.
    const at = proj(p.top), box = labelBox([{ text: `${data.places[j].emoji} ${data.places[j].name}`, font: f.family, size: 36, weight: f.weight }]);
    return { id: j, x: at.x, y: at.y, w: box.w, h: box.h, prio: j };
  });
  const at = placeLabels(want, L, [zoneRect(L, 'title'), zoneRect(L, 'info')]);
  return (
    <>
      <Stage3D lk={lk} scale={data.gl_scale} pose={pose} light={{ c: new THREE.Vector3(), r: R * 1.2, dir: sun }}
               opt={{ floor: false, sky: ['#000004', lk.P.sky[0], '#000004'], fogNear: 900, fogFar: 2000, hemi: .25, rimI: 1.2, keyI: 1.8, env: .25, bloom: .6 }}>
        <primitive object={set.root} />
      </Stage3D>
      <Zone name="title">
        {i === 0 ? <Pill id="count">{words.places(n)}</Pill>
          : <Fit id="title" text={data.title} lang={data.lang} role="display" base={64} lines={2} maxH={200} upper />}
      </Zone>
      <Zone name="info">
        {i === 0 && <Fit id="hook-title" text={data.title} lang={data.lang} role="display" base={124} lines={3} maxH={380} upper />}
        {place && (
          <div style={{ ...card, opacity: card.opacity * (1 - M.span(k, .93, .07)), display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 12 }}>
            <Fit id="name" text={`${place.emoji} ${place.name}`} lang={data.lang} base={74} lines={1} />
            <Fit id="value" text={M.counting(place.shown, M.easeOut(counted(s, t)))} lang={data.lang} role="display" base={170} lines={1} style={{ color: 'var(--accent)' }} />
          </div>
        )}
        {i > n && <div style={card}><Pill id="pick">{words.pick}</Pill></div>}
      </Zone>
      {want.map(w => (
        <Label key={w.id} id={`pin${w.id}`} at={at[w.id]} style={{ font: `${f.weight} 36px/1.1 ${f.family}` }}>{data.places[w.id].emoji} {data.places[w.id].name}</Label>
      ))}
    </>
  );
}
export default Globe;
