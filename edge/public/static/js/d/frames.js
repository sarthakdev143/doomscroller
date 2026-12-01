// The film's frames: a few packs of WebP images (scripts/landing_film/encode.py), fetched with real byte progress and
// kept compressed (about 5 MB for one camera). Decoding is film.js's job, one frame at a time near the playhead.

/** Fetch a URL, reporting bytes as they arrive. Resolves to a Blob. */
export async function fetchBytes(url, onBytes) {
  const res = await fetch(url, { credentials: "same-origin" });
  if (!res.ok) throw new Error(`${url}: ${res.status}`);
  if (!res.body || !res.body.getReader) {
    const buf = await res.arrayBuffer();
    onBytes?.(buf.byteLength);
    return new Blob([buf]);
  }
  const reader = res.body.getReader();
  const chunks = [];
  let got = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    chunks.push(value);
    got += value.byteLength;
    onBytes?.(got);
  }
  return new Blob(chunks);
}

export class FrameStore {
  /**
   * @param {string} base  folder of the manifest, e.g. "/static/media/d/"
   * @param {object} cam   the manifest entry for one camera
   */
  constructor(base, cam) {
    this.base = base;
    this.cam = cam;
    this.count = cam.frames.length;
    this.packs = cam.packs.map(() => null); // Blob per loaded pack
    this.have = new Uint8Array(this.count + 2); // 1-based: is frame f's pack here
    this.light = null; // Blob of the light pass
  }

  url(file, v) {
    return `${this.base}${file}?v=${v}`;
  }

  packBytes(i) {
    return this.cam.packs[i].bytes;
  }

  async loadPack(i, onBytes) {
    if (this.packs[i]) return;
    const p = this.cam.packs[i];
    this.packs[i] = await fetchBytes(this.url(p.file, p.v), onBytes);
    this.cam.frames.forEach(([pack], k) => {
      if (pack === i) this.have[k + 1] = 1;
    });
  }

  async loadLight() {
    const l = this.cam.light;
    if (!l || this.light) return;
    this.light = await fetchBytes(this.url(l.file, l.v));
  }

  blobOf(f) {
    const [pack, off, len] = this.cam.frames[f - 1];
    return this.packs[pack].slice(off, off + len, "image/webp");
  }

  /** Light pass frames are every `every` frames: the pair around x, and how far between them. */
  lightPair(x) {
    const l = this.cam.light;
    if (!l || !this.light) return null;
    const step = l.every;
    const i0 = Math.max(0, Math.min(l.frames.length - 1, Math.floor((x - 1) / step)));
    const i1 = Math.min(l.frames.length - 1, i0 + 1);
    const t = Math.max(0, Math.min(1, (x - 1 - i0 * step) / step));
    return [i0, i1, t];
  }

  lightBlob(i) {
    const [off, len] = this.cam.light.frames[i];
    return this.light.slice(off, off + len, "image/webp");
  }
}
