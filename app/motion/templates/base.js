// Shared by every template. A template is a pure function of time: window.seek(t) draws the frame at t seconds,
// so headless Chromium can render frames in any order and in parallel pages.
const M = {
  clamp: (x, a = 0, b = 1) => Math.min(b, Math.max(a, x)),
  lerp: (a, b, k) => a + (b - a) * k,
  easeOut: k => 1 - Math.pow(1 - M.clamp(k), 3),
  easeInOut: k => { k = M.clamp(k); return k < .5 ? 4 * k * k * k : 1 - Math.pow(-2 * k + 2, 3) / 2; },
  easeBack: k => { k = M.clamp(k); const c = 1.70158; return 1 + (c + 1) * Math.pow(k - 1, 3) + c * Math.pow(k - 1, 2); },
  // 0..1 over [a, a+d]
  span: (t, a, d) => M.clamp((t - a) / d),
  // The scene playing at t and how far into it we are.
  sceneAt(scenes, t) {
    let i = scenes.findIndex(s => t < s.end);
    if (i < 0) i = scenes.length - 1;
    return { i, s: scenes[i], local: t - scenes[i].start, sinceVoice: t - scenes[i].voice };
  },
  // "$2.1T" -> {pre: "$", num: 2.1, dec: 1, post: "T"}; the number counts, the rest stays.
  splitShown(shown) {
    const m = String(shown).match(/^(\D*?)(\d[\d,]*(?:\.\d+)?)(.*)$/);
    if (!m) return null;
    const raw = m[2].replace(/,/g, '');
    return { pre: m[1], num: parseFloat(raw), dec: (raw.split('.')[1] || '').length, comma: m[2].includes(','), post: m[3] };
  },
  formatNum(v, dec, comma) {
    const s = v.toFixed(dec);
    return comma ? Number(s).toLocaleString('en-US', { minimumFractionDigits: dec, maximumFractionDigits: dec }) : s;
  },
  palettes: {
    curious:   { bg1: '#1b1440', bg2: '#05030f', accent: '#ffd23f', pop: ['#7b5cff', '#ff4fa3', '#22d3ee', '#a3e635', '#ff8a3d', '#ffd23f'] },
    dramatic:  { bg1: '#3a0a0a', bg2: '#050101', accent: '#ff3b3b', pop: ['#8a1c1c', '#c0392b', '#e67e22', '#f1c40f', '#ecf0f1', '#ff3b3b'] },
    funny:     { bg1: '#ff6fb5', bg2: '#5b2bd6', accent: '#fff23a', pop: ['#00e0ff', '#fff23a', '#ff8a00', '#7cff4f', '#ff4f7b', '#ffffff'] },
    inspiring: { bg1: '#0b3c5d', bg2: '#02111c', accent: '#5ef2c3', pop: ['#3aa0ff', '#5ef2c3', '#9b8cff', '#ffd166', '#ff8fab', '#5ef2c3'] },
  },
  async load(data) {
    const a = data.assets;
    await new Promise((ok, bad) => { const s = document.createElement('script'); s.src = a.dir + '/three.min.js'; s.onload = ok; s.onerror = bad; document.head.appendChild(s); });
    const faces = [new FontFace('Anton', `url(${a.dir}/Anton-Regular.ttf)`),
                   new FontFace('Mont', `url(${a.dir}/Montserrat.ttf)`, { weight: '100 900' }),
                   new FontFace('Emoji', `url(${a.dir}/NotoColorEmoji.ttf)`)];
    if (a.deva && a.deva !== 'file:///') faces.push(new FontFace('Deva', `url(${a.deva})`));
    for (const f of faces) { await f.load(); document.fonts.add(f); }
    document.documentElement.lang = data.lang;
    await document.fonts.ready;
  },
};
