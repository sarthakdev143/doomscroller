// Palettes, camera transitions and motion presets, picked per video from its title (or set in script.style), so a
// channel posting daily does not look the same every day.
export const M = {
  clamp: (x, a = 0, b = 1) => Math.min(b, Math.max(a, x)),
  lerp: (a, b, k) => a + (b - a) * k,
  smooth: k => { k = Math.min(1, Math.max(0, k)); return k * k * (3 - 2 * k); },
  easeOut: k => 1 - Math.pow(1 - Math.min(1, Math.max(0, k)), 3),
  easeInOut: k => { k = Math.min(1, Math.max(0, k)); return k < .5 ? 4 * k * k * k : 1 - Math.pow(-2 * k + 2, 3) / 2; },
  span: (t, a, d) => Math.min(1, Math.max(0, (t - a) / d)),
  hash(s) { let h = 2166136261; for (const c of String(s)) { h ^= c.codePointAt(0); h = Math.imul(h, 16777619); } return h >>> 0; },
  rng(a) { return () => { a |= 0; a = a + 0x6D2B79F5 | 0; let t = Math.imul(a ^ a >>> 15, 1 | a); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; }; },
  // "$2.1T" counts as "$0.0T".."$2.1T": only the number moves.
  counting(shown, g) {
    const m = String(shown).match(/^(\D*?)(\d[\d,]*(?:\.\d+)?)(.*)$/);
    if (!m) return String(shown);
    const raw = m[2].replace(/,/g, ''), dec = (raw.split('.')[1] || '').length, v = (parseFloat(raw) * g).toFixed(dec);
    return m[1] + (m[2].includes(',') ? Number(v).toLocaleString('en-US', { minimumFractionDigits: dec, maximumFractionDigits: dec }) : v) + m[3];
  },
};

// How far scene s's counter has run at t (0..1, before easing): the pipeline's window scenes_t[].count, which ends as
// the narrator says the number (and the tick SFX are spaced on it); about a second from the voice when absent.
export const counted = (s, t, d = 1.2) =>
  s.count ? M.span(t, s.count[0], Math.max(.1, s.count[1] - s.count[0])) : M.span(t - s.voice, -.1, d);

// The scene playing at t and how far into it we are.
export function sceneAt(scenes, t) {
  let i = scenes.findIndex(s => t < s.end);
  if (i < 0) i = scenes.length - 1;
  const s = scenes[i];
  return { i, s, local: t - s.start, k: M.clamp((t - s.start) / Math.max(.01, s.end - s.start)) };
}

export const PALETTES = {
  midnight: { sky: ['#05071a', '#28306e', '#0a0c1c'], floor: '#11142a', fog: '#1b1f48', accent: '#ffd23f', accent2: '#7aa2ff', key: '#fff0dc', rim: '#7b5cff', pop: ['#7b5cff', '#ff4fa3', '#22d3ee', '#a3e635', '#ff8a3d', '#ffd23f', '#7aa2ff'], grade: [1.08, .02] },
  sunset:   { sky: ['#1b0930', '#ff7a59', '#2a0f24'], floor: '#2b1427', fog: '#6b2a4a', accent: '#ffcf5a', accent2: '#ff6b9a', key: '#ffd6ad', rim: '#ff4f8b', pop: ['#ff6b6b', '#ffb84d', '#ffd93d', '#6bcbff', '#c084fc', '#5ef2c3', '#ff8fab'], grade: [1.1, .03] },
  ocean:    { sky: ['#02121e', '#0e6ba8', '#031520'], floor: '#062234', fog: '#0b4468', accent: '#5ef2c3', accent2: '#7cc7ff', key: '#e8fbff', rim: '#3aa0ff', pop: ['#3aa0ff', '#5ef2c3', '#9b8cff', '#ffd166', '#ff8fab', '#a3e635', '#ff8a3d'], grade: [1.05, 0] },
  ember:    { sky: ['#0d0202', '#7a1a12', '#140404'], floor: '#1c0807', fog: '#4a120c', accent: '#ff5a36', accent2: '#ffb347', key: '#ffe2c4', rim: '#ff3b1f', pop: ['#ff5a36', '#ffb347', '#f1c40f', '#ecf0f1', '#c0392b', '#ff8fab', '#8fd3ff'], grade: [1.1, .04] },
  mint:     { sky: ['#03201b', '#1f8f6e', '#04221c'], floor: '#082b24', fog: '#145c4b', accent: '#d4ff4f', accent2: '#5ef2c3', key: '#f4fff6', rim: '#2ee6a8', pop: ['#2ee6a8', '#d4ff4f', '#ffd166', '#7aa2ff', '#ff8fab', '#c084fc', '#ff8a3d'], grade: [1.06, .01] },
  royal:    { sky: ['#0c0220', '#5b2bd6', '#12042a'], floor: '#1a0b33', fog: '#3a1a7a', accent: '#ffd166', accent2: '#ff6fb5', key: '#fff3e6', rim: '#ff4fa3', pop: ['#ff6fb5', '#ffd166', '#5ef2c3', '#7aa2ff', '#ff8a3d', '#a3e635', '#22d3ee'], grade: [1.1, .02] },
  candy:    { sky: ['#ff7ac0', '#7c4dff', '#ff9ad0'], floor: '#5a2ab8', fog: '#b05cff', accent: '#fff23a', accent2: '#00e0ff', key: '#ffffff', rim: '#00e0ff', pop: ['#00e0ff', '#fff23a', '#ff8a00', '#7cff4f', '#ff4f7b', '#ffffff', '#c084fc'], grade: [1.12, 0] },
  steel:    { sky: ['#07090d', '#3a4558', '#0a0c11'], floor: '#151a22', fog: '#2a3240', accent: '#ffb020', accent2: '#8fd3ff', key: '#f3f6ff', rim: '#8fd3ff', pop: ['#ffb020', '#8fd3ff', '#ff6b6b', '#a3e635', '#c084fc', '#5ef2c3', '#ff8fab'], grade: [1.02, .02] },
};
const TONE_PALETTES = {
  curious: ['midnight', 'ocean', 'royal', 'steel'], dramatic: ['ember', 'midnight', 'steel'],
  funny: ['candy', 'royal', 'mint', 'sunset'], inspiring: ['sunset', 'ocean', 'mint', 'midnight'],
};
// How the camera travels between beats. glide: a smooth move; whip: fast, with a lens kick; arc: a crane over the set.
export const TRANSITIONS = { glide: { tt: .9, kick: 0, arc: .12 }, whip: { tt: .4, kick: 9, arc: .04 }, arc: { tt: 1.0, kick: 2, arc: .5 } };

export function look(data, template) {
  const style = data.style || {};
  const rnd = M.rng(M.hash(`${data.title}|${template}|${style.seed ?? ''}`));
  const pick = a => a[Math.floor(rnd() * a.length) % a.length];
  const name = PALETTES[style.palette] ? style.palette : pick(TONE_PALETTES[data.tone] || TONE_PALETTES.curious);
  const transition = TRANSITIONS[style.transition] ? style.transition : pick(['glide', 'whip', 'arc']);
  return {
    name, P: PALETTES[name], rnd, transition, T: TRANSITIONS[transition],
    dir: rnd() < .5 ? -1 : 1,     // orbit direction for the whole video
    lens: pick([30, 34, 38]),     // vertical field of view, degrees
    pop: pick(['spring', 'slide']), // how cards enter
    offset: Math.floor(rnd() * 6),  // where each template starts its cycle of camera moves
  };
}
