// Bar-chart race: glossy 3D bars racing through time in the stage zone (under the captions), the year huge in the
// info zone and the leader under it. Values ease between the script's frames across the narrated beats; rows swap
// places smoothly (each row's place is its rank averaged over the last 0.45 s). Hook (poster): the first year, full
// line-up. Outro: the final standings held, a slow push in.
import React, { useMemo } from 'react';
import * as THREE from 'three';
import { RoundedBoxGeometry } from 'three/addons/geometries/RoundedBoxGeometry.js';
import { Stage3D } from '../lib/stage.jsx';
import { W } from '../lib/camera.js';
import { M, sceneAt } from '../lib/look.js';
import { measureText } from '@remotion/layout-utils';
import { useLayout } from '../lib/layout.jsx';
import { FONTS } from '../lib/fonts.js';
import { Fit, Label, Pill, Zone, useT } from '../lib/ui.jsx';

const LEAD = { en: 'leads', hi: 'सबसे आगे', mr: 'सर्वात पुढे' };
const BAR_X0 = 190;    // screen px: flags left of the bars, name + value after each bar's end
const fmt0 = v => Math.round(v).toLocaleString('en-US');

// The race clock: 0 during the hook, then 0..frames-1 across the narrated beats, held through the outro.
function raceAt(data, S, t) {
  const n = data.frames.length - 1, a = S[1].start, b = S[S.length - 1].start;
  return n * M.smooth(M.clamp((t - a) / Math.max(.1, b - a)) ** .9);
}
function valuesAt(data, f) {
  const i = Math.min(Math.floor(f), data.frames.length - 2), k = M.easeInOut(f - i);
  return data.series.map((_, s) => M.lerp(data.frames[i].values[s], data.frames[i + 1].values[s], k));
}
const ranks = v => { const order = v.map((x, i) => i).sort((a, b) => v[b] - v[a]); const r = []; order.forEach((s, k) => { r[s] = k; }); return r; };

function BarRace({ data, lk }) {
  const { t } = useT(), L = useLayout();
  const S = data.scenes_t, n = data.series.length, P = lk.P;
  // Rows fill the stage zone; the camera is placed so 1 world unit = `ppu` screen px at the bars' depth.
  const zone = L.stage, rowPx = (zone.y1 - zone.y0) / n, fov = 30, ppu = 60;
  const set = useMemo(() => {
    const root = new THREE.Group(), geo = new RoundedBoxGeometry(1, 1, 1, 3, .12);
    const bars = data.series.map((s, j) => {
      const m = new THREE.Mesh(geo, new THREE.MeshPhysicalMaterial({ color: P.pop[j % P.pop.length], roughness: .25, clearcoat: 1, clearcoatRoughness: .1,
        emissive: new THREE.Color(P.pop[j % P.pop.length]), emissiveIntensity: .12 }));
      m.castShadow = true; root.add(m);
      return m;
    });
    const back = new THREE.Mesh(new THREE.PlaneGeometry(60, 40), new THREE.MeshStandardMaterial({ color: new THREE.Color(P.floor), roughness: .6, metalness: .1 }));
    back.position.z = -1.2; back.receiveShadow = true; root.add(back);
    return { root, bars };
  }, []);

  // World <-> screen at depth 0: camera on +z looking at the stage zone's centre.
  const d = (1920 / ppu) / (2 * Math.tan(THREE.MathUtils.degToRad(fov) / 2));
  const cy = (zone.y0 + zone.y1) / 2, toX = px => (px - W / 2) / ppu, toY = py => (cy - py) / ppu;
  const f = raceAt(data, S, t), vals = valuesAt(data, f);
  const smooth = data.series.map(() => 0);
  for (let q = 0; q < 6; q++) ranks(valuesAt(data, raceAt(data, S, t - q * .075))).forEach((r, s) => { smooth[s] += r / 6; });
  const max = Math.max(...vals), barH = rowPx * .62 / ppu;
  // The longest bar stops where its name and the biggest value still fit inside the safe area.
  const fs = Math.min(44, rowPx * .5), disp = FONTS.pick(data.lang, 'display');
  const top = fmt0(Math.max(...data.frames.flatMap(x => x.values)));
  const room = Math.max(...data.series.map(s => measureText({ text: `${s.name} ${top}`, fontFamily: disp.family, fontSize: fs, fontWeight: disp.weight }).width));
  const barX1 = Math.max(BAR_X0 + 200, L.safe.x1 - 20 - room);
  const rows = data.series.map((s, j) => {
    const len = Math.max(.04, vals[j] / max) * (barX1 - BAR_X0), y = zone.y0 + rowPx * (smooth[j] + .5);
    const bar = set.bars[j];
    bar.scale.set(len / ppu, barH, .9);
    bar.position.set(toX(BAR_X0 + len / 2), toY(y), 0);
    return { j, y, end: BAR_X0 + len };
  });
  const sway = Math.sin(t * .25) * .05;
  const look = new THREE.Vector3(0, 0, 0), push = M.lerp(1, .93, M.smooth(M.span(t, S[S.length - 1].start, 3)));
  const pose = { p: new THREE.Vector3(Math.sin(sway) * d * push, 0, Math.cos(sway) * d * push), l: look, fov, dof: 0 };

  // Numeric labels (years) count between frames; any other label switches at the halfway point.
  const fi = Math.min(Math.floor(f), data.frames.length - 2), numeric = data.frames.every(x => /^\d{1,4}$/.test(x.label));
  const year = numeric ? String(Math.round(M.lerp(+data.frames[fi].label, +data.frames[fi + 1].label, f - fi))) : data.frames[Math.round(f)].label;
  const leader = data.series[vals.indexOf(max)];
  const fmt = fmt0;
  // While two rows cross during an overtake, only the bigger one keeps its words, so labels never overlap.
  const crossing = j => rows.some(r => r.j !== j && Math.abs(r.y - rows[j].y) < rowPx * .9 && vals[r.j] > vals[j]);
  return (
    <>
      <Stage3D lk={lk} scale={data.gl_scale} pose={pose} light={{ c: new THREE.Vector3(0, toY(cy), 0), r: 10 }}
               opt={{ shift: cy - 960, floor: false, dof: false, fogNear: 200, fogFar: 400 }}>
        <primitive object={set.root} />
      </Stage3D>
      <Zone name="title">
        <Fit id="title" text={data.title} lang={data.lang} role="display" base={78} lines={2} maxH={160} upper />
        <Fit id="unit" text={data.unit} lang={data.lang} base={30} lines={1} upper style={{ color: 'var(--accent)', letterSpacing: 4, marginTop: 8 }} />
      </Zone>
      <Zone name="info" style={{ gap: 10 }}>
        <Fit id="year" text={year} lang="en" role="display" base={250} lines={1} style={{ color: 'var(--accent)' }} />
        <Pill id="leader">{`👑 ${leader.emoji ? `${leader.emoji} ` : ''}${leader.name} ${LEAD[data.lang] || LEAD.en}`}</Pill>
      </Zone>
      {rows.map(({ j, y, end }) => (
        <React.Fragment key={j}>
          <Label id={`flag${j}`} at={{ x: BAR_X0 - 50, y: y + fs * .62 }} style={{ font: `${fs * 1.15}px/1 ${FONTS.emoji}`, padding: 0, opacity: crossing(j) ? 0 : 1 }}>{data.series[j].emoji}</Label>
          <Label id={`row${j}`} at={{ x: 0, y: y + fs * .62 }} style={{ transform: 'translate(0, -100%)', left: end + 14, padding: 0, font: `${fs}px/1 ${disp.family}`, opacity: crossing(j) ? 0 : 1 }}>
            {data.series[j].name} <span style={{ color: 'var(--accent)' }}>{fmt(vals[j])}</span>
          </Label>
        </React.Fragment>
      ))}
    </>
  );
}
export default BarRace;
