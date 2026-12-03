// Camera language for a vertical frame, in the shot-director vocabulary: frame a subject, then one sealed move per
// beat (push = dolly in, pull = dolly out / zoom-out reveal, orbit, crane, rise = tilt up a tall subject, drift = a
// held shot that breathes), and a transition from the previous beat's end pose (glide, whip or arc; see look.js).
import * as THREE from 'three';
import { M, sceneAt } from './look.js';

export const W = 1080, H = 1920;
const UP = new THREE.Vector3(0, 1, 0);

// Where the camera sits to show a box of size s centred at c, filling `fill` of the frame height (and at most
// 1.45 x fill of its width), looking from yaw/pitch.
export function frame(c, s, { yaw = 0, pitch = .16, fill = .5, fov = 34 } = {}) {
  const t = Math.tan(THREE.MathUtils.degToRad(fov) / 2), a = W / H;
  // The box as seen from this yaw: its width across the frame and its depth along the view.
  const wide = Math.abs(s.x * Math.cos(yaw)) + Math.abs(s.z * Math.sin(yaw)), deep = Math.abs(s.x * Math.sin(yaw)) + Math.abs(s.z * Math.cos(yaw));
  const d = Math.max(s.y / fill / (2 * t), wide / (fill * 1.45) / (2 * t * a)) + deep / 2;
  const dir = new THREE.Vector3(Math.sin(yaw) * Math.cos(pitch), Math.sin(pitch), Math.cos(yaw) * Math.cos(pitch));
  return { p: c.clone().addScaledVector(dir, d), l: c.clone(), fov };
}

export function shot(o, k) {
  const e = M.smooth(k);
  let yaw = o.yaw ?? 0, pitch = o.pitch ?? .16, fill = o.fill ?? .5;
  const c = o.c.clone(), amt = o.amount ?? 1;
  switch (o.move) {
    case 'push': fill *= M.lerp(.84, 1.06, e) ** amt; break;
    case 'pull': fill *= M.lerp(1.08, .62, e) ** amt; break;
    case 'orbit': yaw += .55 * amt * (e - .5); break;
    case 'crane': pitch = M.lerp(pitch - .14, pitch + .26, e); fill *= M.lerp(1.02, .9, e); break;
    case 'rise': c.y += o.s.y * M.lerp(-.25, .2, e); pitch = M.lerp(pitch - .12, pitch + .05, e); fill *= 1.15; break;
    default: yaw += .06 * amt * (e - .5); fill *= M.lerp(1, 1.03, e);
  }
  const f = frame(c, o.s, { yaw, pitch, fill, fov: o.fov ?? 34 });
  f.dof = o.dof ?? 1;
  return f;
}

// The camera at time t: the current beat's shot, eased in from where the previous beat's shot ended.
export function cameraAt(scenes, t, shotFor, T) {
  const { i, local, k } = sceneAt(scenes, t);
  const cur = shotFor(i, k);
  if (i === 0 || !T.tt) return cur;
  const b = M.easeInOut(local / T.tt);
  if (b >= 1) return cur;
  const prev = shotFor(i - 1, 1);
  const lift = Math.sin(Math.PI * b) * T.arc * prev.p.distanceTo(cur.p);
  return {
    p: prev.p.clone().lerp(cur.p, b).addScaledVector(UP, lift), l: prev.l.clone().lerp(cur.l, b),
    fov: M.lerp(prev.fov, cur.fov, b) + T.kick * Math.sin(Math.PI * b), dof: M.lerp(prev.dof ?? 1, cur.dof ?? 1, b),
    focus: M.lerp(prev.p.distanceTo(prev.l), cur.p.distanceTo(cur.l), b),
  };
}

// A camera matching a pose, for projecting 3D anchors to screen pixels (labels). `shift` is the lens shift in px.
export function projector(pose, shift = 110) {
  const cam = new THREE.PerspectiveCamera(pose.fov, W / H, .1, 3000);
  cam.setViewOffset(W, H, 0, -shift, W, H);
  cam.position.copy(pose.p); cam.lookAt(pose.l); cam.updateProjectionMatrix(); cam.updateMatrixWorld();
  return v => { const p = v.clone().project(cam); return { x: (p.x + 1) / 2 * W, y: (1 - p.y) / 2 * H, behind: p.z > 1 }; };
}

// Union box {c, s} of boxes [{c, s}].
export function union(boxes) {
  const b = new THREE.Box3();
  for (const x of boxes) b.union(new THREE.Box3().setFromCenterAndSize(x.c, x.s));
  return { c: b.getCenter(new THREE.Vector3()), s: b.getSize(new THREE.Vector3()) };
}
