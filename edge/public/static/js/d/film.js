// The film's renderer. It runs inside a worker on an OffscreenCanvas (film-worker.js), so decoding frames, uploading
// them to the GPU and drawing never touch the page's main thread; where a browser has no OffscreenCanvas it runs on the
// main thread instead (stage.js), with the same code.
//
// The frames arrive as a few packs of WebP images (frames.js). A frame is decoded once, uploaded once into a small
// ring of GPU textures, and its decoded bitmap is closed at once: the film never holds a cache of decoded frames in
// memory (a 1280x720 frame is 3.7 MB decoded; the old cache held 28 of them). Each draw blends the two resident frames
// either side of the playhead; frames near the playhead are decoded ahead in the direction of travel, two at a time.
// When a wanted frame is not resident yet, the nearest resident ones stand in (the critical pack holds every fourth
// frame), so the picture always follows the scroll and sharpens a moment later.
//
// The pointer is a small warm light. It is not painted on top: it reads the normal pass Blender rendered beside the
// frames, so it catches the bevels and the glass where a real light would, and leaves the dark air alone.

import { FrameStore } from "./frames.js?v=a2d0bcfa4c";

const VERT = `#version 300 es
in vec2 aPos;
out vec2 vUv;
void main() {
  vUv = aPos * 0.5 + 0.5;
  gl_Position = vec4(aPos, 0.0, 1.0);
}`;

const FRAG = `#version 300 es
precision highp float;
uniform sampler2D uA;
uniform sampler2D uB;
uniform sampler2D uL0;
uniform sampler2D uL1;
uniform float uMix;
uniform float uLMix;
uniform vec2 uScale;
uniform float uAspect;     // frame width / height
uniform vec3 uPointer;     // x, y in frame uv (y up), intensity
uniform float uLight;      // 1 when the light pass is bound
uniform float uLinear;     // light pass stored linear (1) or sRGB (0)
uniform vec3 uWarm;
uniform float uDim;        // 1 in the film's own scenes; lower behind scenes 4-7
in vec2 vUv;
out vec4 outColor;

vec3 pass(sampler2D t, vec2 uv) {
  return texture(t, vec2(uv.x, 1.0 - uv.y)).rgb;
}

void main() {
  vec2 uv = (vUv - 0.5) * uScale + 0.5;
  vec3 c = mix(pass(uA, uv), pass(uB, uv), uMix);
  // a screen taller than the film: past the frame's top and bottom the stage's own black takes over, softly
  if (uScale.y > 1.0) {
    float edge = smoothstep(0.0, 0.06, uv.y) * smoothstep(1.0, 0.94, uv.y);
    c = mix(vec3(7.0, 7.0, 10.0) / 255.0, c, edge);
  }
  // the top edge of the stage meets the header's black band: the film comes out of the dark, never a hard seam
  float top = smoothstep(1.0, 0.965, vUv.y);
  c = mix(vec3(7.0, 7.0, 10.0) / 255.0, c, top);
  if (uPointer.z > 0.001) {
    vec2 d = (uPointer.xy - uv) * vec2(uAspect, 1.0);
    float r2 = dot(d, d);
    c += uWarm * 0.05 * exp(-r2 * 14.0) * uPointer.z;
    if (uLight > 0.5) {
      vec3 n0 = mix(pass(uL0, uv), pass(uL1, uv), uLMix);
      if (uLinear < 0.5) n0 = pow(n0, vec3(2.2));
      float gloss = n0.b;
      if (gloss > 0.02) {
        vec2 nxy = n0.rg * 2.0 - 1.0;
        vec3 n = normalize(vec3(nxy, sqrt(max(0.0, 1.0 - dot(nxy, nxy)))));
        vec3 L = normalize(vec3(d, 0.22));
        vec3 H = normalize(L + vec3(0.0, 0.0, 1.0));
        float spec = pow(max(dot(n, H), 0.0), 70.0);
        float sheen = pow(max(dot(n, H), 0.0), 7.0) * 0.14;
        float fall = exp(-r2 * 3.6);
        c += uWarm * (spec * 1.6 + sheen) * gloss * fall * uPointer.z;
      }
    }
  }
  c *= uDim;
  // a static one-step dither, so the haze's dark gradients do not band at 8 bits (not grain: it never moves)
  float ign = fract(52.9829189 * fract(dot(gl_FragCoord.xy, vec2(0.06711056, 0.00583715))));
  c += (ign - 0.5) / 255.0;
  outColor = vec4(c, 1.0);
}`;

const clamp = (x, a, b) => Math.max(a, Math.min(b, x));
const now = () => (typeof performance !== "undefined" ? performance.now() : Date.now());

/** The cover fit shared by the renderer and the page (stage.js): how a frame of fw x fh sits in a cw x ch stage. */
export function coverScale(fw, fh, cw, ch) {
  const fa = fw / fh;
  const va = cw / Math.max(1, ch);
  if (va > fa) return [1, fa / va]; // wider than the film: crop top and bottom
  // taller than the film (a tall phone): crop the sides by at most 7%, so the decks of scene 3 stay whole, and let
  // the rest fall into the stage's black above and below
  const z = Math.max(va / fa, 0.93);
  return [z, (z * fa) / va];
}

/** Render scale per quality level: 0 full, 1 no pointer light, 2 and 3 fewer pixels. */
const LEVELS = [1, 1, 0.78, 0.62];

export class FilmEngine {
  /**
   * @param {HTMLCanvasElement|OffscreenCanvas} canvas
   * @param {(msg: object) => void} send  reports to the page (progress, acks, stats)
   */
  constructor(canvas, send) {
    this.canvas = canvas;
    this.send = send;
    this.store = null;
    this.size = { w: 1, h: 1 };
    this.view = { cw: 1, ch: 1, dpr: 1 };
    this.st = { seq: 0, head: 1, dir: 1, pointer: [0.5, 0.5, 0], dim: 1, quality: 0, light: false };
    this.ring = new Map(); // frame -> { tex, used }
    this.capacity = 14;
    this.pool = []; // free textures
    this.decoding = new Map(); // frame -> promise
    this.lightTex = new Map(); // light index -> { tex, used }
    this.lightDecoding = new Map();
    this.bound = [null, null, null, null]; // what each texture unit holds
    this.drawnKey = "";
    this.stats = { draws: 0, uploads: 0, decodes: 0, decodeMs: [], drawMs: [], fallbacks: 0 };
    this.dirty = true;
    this.first = false;
    this.lost = false;
    this.wake = () => {}; // set by the host: something new can be drawn (a frame landed, a pack arrived)
    this.gl = this.initGL();
  }

  initGL() {
    const gl = this.canvas.getContext("webgl2", {
      antialias: false,
      alpha: false,
      depth: false,
      stencil: false,
      premultipliedAlpha: false,
      preserveDrawingBuffer: false,
      powerPreference: "high-performance",
      desynchronized: false,
    });
    if (!gl) throw new Error("no webgl2");
    this.gl = gl;
    const prog = gl.createProgram();
    for (const [type, src] of [[gl.VERTEX_SHADER, VERT], [gl.FRAGMENT_SHADER, FRAG]]) {
      const sh = gl.createShader(type);
      gl.shaderSource(sh, src);
      gl.compileShader(sh);
      if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(sh));
      gl.attachShader(prog, sh);
    }
    gl.bindAttribLocation(prog, 0, "aPos");
    gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(prog));
    gl.useProgram(prog);
    this.u = {};
    for (const name of ["uA", "uB", "uL0", "uL1", "uMix", "uLMix", "uScale", "uAspect", "uPointer", "uLight",
      "uLinear", "uWarm", "uDim"]) {
      this.u[name] = gl.getUniformLocation(prog, name);
    }
    const vao = gl.createVertexArray();
    gl.bindVertexArray(vao);
    const buf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
    gl.enableVertexAttribArray(0);
    gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
    gl.pixelStorei(gl.UNPACK_COLORSPACE_CONVERSION_WEBGL, gl.NONE);
    gl.uniform1i(this.u.uA, 0);
    gl.uniform1i(this.u.uB, 1);
    gl.uniform1i(this.u.uL0, 2);
    gl.uniform1i(this.u.uL1, 3);
    gl.uniform3f(this.u.uWarm, 1.0, 0.9, 0.78);
    this.blank = this.texture(1, 1);
    for (let unit = 0; unit < 4; unit++) {
      gl.activeTexture(gl.TEXTURE0 + unit);
      gl.bindTexture(gl.TEXTURE_2D, this.blank.tex);
    }
    this.canvas.addEventListener?.("webglcontextlost", (e) => {
      e.preventDefault();
      this.lost = true;
      this.send({ t: "error", msg: "webgl context lost" });
    });
    return gl;
  }

  texture(w, h) {
    const gl = this.gl;
    const tex = gl.createTexture();
    gl.activeTexture(gl.TEXTURE0 + 3);
    gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, w, h, 0, gl.RGBA, gl.UNSIGNED_BYTE,
      w === 1 ? new Uint8Array([7, 7, 10, 255]) : null);
    this.bound[3] = null;
    return { tex, w, h };
  }

  // ---- frames ------------------------------------------------------------------------------------------------

  /** A camera's frames: a new store (the critical pack first, with byte progress), then the rest in order. */
  async load({ base, cam, hover }) {
    const store = new FrameStore(base, cam);
    const fresh = !this.store;
    this.dropAll();
    this.store = store;
    this.size = { w: cam.w, h: cam.h };
    this.capacity = 14;
    this.resize(this.view.cw, this.view.ch, this.view.dpr);
    const critical = store.packBytes(0);
    await store.loadPack(0, (n) => this.send({ t: "progress", pack: 0, bytes: n, total: critical }));
    if (this.store !== store) return;
    this.send({ t: "pack", i: 0, fresh });
    this.dirty = true;
    this.pump();
    this.wake();
    for (let i = 1; i < cam.packs.length; i++) {
      try {
        await store.loadPack(i);
      } catch (err) {
        this.send({ t: "error", msg: `pack ${i}: ${err && err.message ? err.message : err}` });
      }
      if (this.store !== store) return;
      this.send({ t: "pack", i });
      this.pump();
      this.wake();
    }
    this.send({ t: "film-loaded", bytes: cam.packs.reduce((s, p) => s + p.bytes, 0) });
    if (hover) {
      try {
        await store.loadLight();
        if (this.store === store) this.send({ t: "light-loaded", bytes: cam.light ? cam.light.bytes : 0 });
      } catch (_) {
        /* no light pass: the pointer still warms the air, it just cannot find the glass */
      }
    }
  }

  dropAll() {
    const gl = this.gl;
    for (const e of this.ring.values()) gl.deleteTexture(e.tex.tex);
    for (const t of this.pool) gl.deleteTexture(t.tex);
    for (const e of this.lightTex.values()) gl.deleteTexture(e.tex.tex);
    this.ring.clear();
    this.pool = [];
    this.lightTex.clear();
    this.decoding.clear();
    this.lightDecoding.clear();
    this.bound = [null, null, null, null];
    this.drawnKey = "";
  }

  /** Decode frame f and upload it into the ring (evicting the frame farthest from the playhead). */
  want(f) {
    const store = this.store;
    if (!store || f < 1 || f > store.count || !store.have[f] || this.ring.has(f) || this.decoding.has(f)) return;
    if (this.decoding.size >= 2) return;
    const t0 = now();
    const job = createImageBitmap(store.blobOf(f))
      .then((bmp) => {
        this.decoding.delete(f);
        this.stats.decodes++;
        this.stats.decodeMs.push(now() - t0);
        if (this.stats.decodeMs.length > 240) this.stats.decodeMs.shift();
        if (this.store !== store || this.lost) {
          bmp.close?.();
          return;
        }
        this.upload(f, bmp);
        bmp.close?.();
        this.dirty = true;
        this.pump();
        this.wake();
      })
      .catch(() => {
        this.decoding.delete(f);
      });
    this.decoding.set(f, job);
  }

  upload(f, bmp) {
    const gl = this.gl;
    let tex = this.pool.pop() || null;
    if (!tex && this.ring.size >= this.capacity) {
      // evict the resident frame farthest from the playhead (never one of the pair on screen)
      const head = this.st.head;
      let worst = null;
      let far = -1;
      for (const [k, e] of this.ring) {
        if (e.tex === this.bound[0] || e.tex === this.bound[1]) continue;
        const d = Math.abs(k - head) + (Math.sign(k - head) === -this.st.dir ? 2 : 0);
        if (d > far) {
          far = d;
          worst = k;
        }
      }
      if (worst !== null) {
        tex = this.ring.get(worst).tex;
        this.ring.delete(worst);
      }
    }
    if (!tex) tex = this.texture(bmp.width, bmp.height);
    gl.activeTexture(gl.TEXTURE0 + 3);
    gl.bindTexture(gl.TEXTURE_2D, tex.tex);
    if (tex.w === bmp.width && tex.h === bmp.height) {
      gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, gl.RGBA, gl.UNSIGNED_BYTE, bmp);
    } else {
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, bmp);
      tex.w = bmp.width;
      tex.h = bmp.height;
    }
    this.bound[3] = null;
    this.stats.uploads++;
    this.ring.set(f, { tex, used: now() });
  }

  /** The resident frames either side of x (fractional), nearest first; exact when both neighbours are resident. */
  pair(x) {
    const lo0 = Math.floor(x);
    const hi0 = Math.ceil(x);
    if (this.ring.has(lo0) && this.ring.has(hi0)) return [lo0, hi0, true];
    let lo = null;
    let hi = null;
    for (const k of this.ring.keys()) {
      if (k <= x && (lo === null || k > lo)) lo = k;
      if (k >= x && (hi === null || k < hi)) hi = k;
    }
    if (lo === null && hi === null) return null;
    if (lo === null) lo = hi;
    if (hi === null) hi = lo;
    return [lo, hi, false];
  }

  /** Keep the frames around the playhead coming: the pair first, then ahead in the direction of travel. */
  pump() {
    const store = this.store;
    if (!store) return;
    const x = this.st.head;
    const dir = this.st.dir || 1;
    const lo = Math.floor(x);
    const order = [lo, lo + 1];
    for (let k = 1; k <= 5; k++) order.push(dir > 0 ? lo + 1 + k : lo - k);
    order.push(dir > 0 ? lo - 1 : lo + 2);
    for (const f of order) {
      if (this.decoding.size >= 2) break;
      this.want(clamp(f, 1, store.count));
    }
    // the light pass, near the playhead, only while the pointer is on and quality allows it
    if (this.st.light && this.st.pointer[2] > 0.004 && store.light && this.st.quality < 1) {
      const lp = store.lightPair(x);
      if (lp) for (const i of [lp[0], lp[1]]) this.wantLight(i);
    }
  }

  wantLight(i) {
    const store = this.store;
    if (this.lightTex.has(i) || this.lightDecoding.has(i) || this.lightDecoding.size >= 1) return;
    const job = createImageBitmap(store.lightBlob(i), { colorSpaceConversion: "none", premultiplyAlpha: "none" })
      .then((bmp) => {
        this.lightDecoding.delete(i);
        if (this.store !== store || this.lost) {
          bmp.close?.();
          return;
        }
        let tex = null;
        if (this.lightTex.size >= 4) {
          let old = null;
          for (const [k, e] of this.lightTex) if (old === null || e.used < this.lightTex.get(old).used) old = k;
          tex = this.lightTex.get(old).tex;
          this.lightTex.delete(old);
        }
        if (!tex) tex = this.texture(bmp.width, bmp.height);
        const gl = this.gl;
        gl.activeTexture(gl.TEXTURE0 + 3);
        gl.bindTexture(gl.TEXTURE_2D, tex.tex);
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, bmp);
        tex.w = bmp.width;
        tex.h = bmp.height;
        this.bound[3] = null;
        bmp.close?.();
        this.lightTex.set(i, { tex, used: now() });
        this.dirty = true;
        this.wake();
      })
      .catch(() => this.lightDecoding.delete(i));
    this.lightDecoding.set(i, job);
  }

  // ---- the view ----------------------------------------------------------------------------------------------

  resize(cw, ch, dpr) {
    this.view = { cw: Math.max(1, cw), ch: Math.max(1, ch), dpr: dpr || 1 };
    const level = LEVELS[clamp(this.st.quality | 0, 0, LEVELS.length - 1)];
    // behind the shelf and after it the film is a dim, breathing dark: fewer pixels there cost nothing anyone can see
    // (not behind the Short's handoff, where the decks are still plainly visible)
    const low = this.st.dim < 0.32 ? 0.6 : 1;
    // never wider than the frames need: past ~1.3x their size, extra pixels only cost fill rate
    const cap = Math.max(this.size.w, this.size.h) * 1.3;
    const s = Math.min(Math.min(dpr || 1, 2), cap / Math.max(cw, ch)) * level * low;
    const w = Math.max(1, Math.round(cw * s));
    const h = Math.max(1, Math.round(ch * s));
    if (this.canvas.width !== w || this.canvas.height !== h) {
      this.canvas.width = w;
      this.canvas.height = h;
      this.gl.viewport(0, 0, w, h);
    }
    this.scale = coverScale(this.size.w, this.size.h, this.view.cw, this.view.ch);
    this.res = s;
    this.dirty = true;
  }

  /** The page's latest state: playhead, direction, pointer light, dim, quality. */
  set(st) {
    const prevDim = this.st.dim;
    const prevQ = this.st.quality;
    Object.assign(this.st, st);
    if ((prevDim < 0.32) !== (this.st.dim < 0.32) || prevQ !== this.st.quality) {
      this.resize(this.view.cw, this.view.ch, this.view.dpr);
    }
    this.dirty = true;
    this.pump();
  }

  bind(unit, tex) {
    if (this.bound[unit] === tex) return;
    const gl = this.gl;
    gl.activeTexture(gl.TEXTURE0 + unit);
    gl.bindTexture(gl.TEXTURE_2D, tex.tex);
    this.bound[unit] = tex;
  }

  /** Draw if anything changed. Returns { seq, exact, head } for the page's ack, or null when nothing was drawn. */
  draw(force = false) {
    if (this.lost || !this.store) return null;
    const st = this.st;
    const x = clamp(st.head, 1, this.store.count);
    const pr = this.pair(x);
    if (!pr) return { seq: st.seq, exact: false, head: x };
    const [lo, hi, exact] = pr;
    const mix = hi > lo ? clamp((x - lo) / (hi - lo), 0, 1) : 0;
    const A = this.ring.get(lo);
    const B = this.ring.get(hi);
    A.used = B.used = now();
    let lightOn = 0;
    let lmix = 0;
    let lightKey = "";
    const pointer = st.quality >= 1 ? [st.pointer[0], st.pointer[1], 0] : st.pointer;
    if (pointer[2] > 0.004 && this.store.light && st.light) {
      const lp = this.store.lightPair(x);
      const L0 = lp && this.lightTex.get(lp[0]);
      if (L0) {
        const L1 = this.lightTex.get(lp[1]) || L0;
        this.bind(2, L0.tex);
        this.bind(3, L1.tex);
        lmix = L1 === L0 ? 0 : lp[2];
        lightOn = 1;
        lightKey = `${lp[0]}:${lmix.toFixed(3)}`;
      }
    }
    const key = `${lo}:${hi}:${mix.toFixed(4)}:${pointer.map((v) => v.toFixed(4)).join(",")}:${st.dim.toFixed(3)}:` +
      `${lightKey}:${this.canvas.width}x${this.canvas.height}`;
    if (!force && !this.dirty && key === this.drawnKey) return { seq: st.seq, exact, head: x, same: true };
    const t0 = now();
    this.bind(0, A.tex);
    this.bind(1, B.tex);
    const gl = this.gl;
    const u = this.u;
    gl.uniform1f(u.uMix, mix);
    gl.uniform1f(u.uLMix, lmix);
    gl.uniform2f(u.uScale, this.scale[0], this.scale[1]);
    gl.uniform1f(u.uAspect, this.size.w / this.size.h);
    gl.uniform3f(u.uPointer, pointer[0], pointer[1], pointer[2]);
    gl.uniform1f(u.uLight, lightOn);
    gl.uniform1f(u.uLinear, this.store.cam.light && this.store.cam.light.encoding === "linear" ? 1 : 0);
    gl.uniform1f(u.uDim, st.dim);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    this.drawnKey = key;
    this.dirty = false;
    this.stats.draws++;
    if (!exact) this.stats.fallbacks++;
    this.stats.drawMs.push(now() - t0);
    if (this.stats.drawMs.length > 240) this.stats.drawMs.shift();
    if (!this.first) {
      this.first = true;
      this.send({ t: "first" });
    }
    return { seq: st.seq, exact, head: x };
  }

  /** What the page's probe reports. */
  report() {
    const q = (a, p) => {
      if (!a.length) return null;
      const v = a.slice().sort((m, n) => m - n);
      return Math.round(v[Math.min(v.length - 1, Math.floor(v.length * p))] * 100) / 100;
    };
    const s = this.stats;
    return {
      draws: s.draws, uploads: s.uploads, decodes: s.decodes, fallbacks: s.fallbacks,
      decode_ms: { p50: q(s.decodeMs, 0.5), p95: q(s.decodeMs, 0.95) },
      draw_ms: { p50: q(s.drawMs, 0.5), p95: q(s.drawMs, 0.95) },
      resident: this.ring.size, decoding: this.decoding.size, canvas: [this.canvas.width, this.canvas.height],
      packs: this.store ? this.store.packs.map(Boolean) : [], light: !!(this.store && this.store.light),
    };
  }

  /** Busy: a decode the current pair is waiting for. */
  pending() {
    if (!this.store) return 1;
    const x = this.st.head;
    const lo = Math.floor(x);
    const hi = Math.ceil(x);
    const need = [lo, hi].filter((f) => f >= 1 && f <= this.store.count && this.store.have[f] && !this.ring.has(f));
    return need.length + (this.drawnKey ? 0 : 1);
  }
}
