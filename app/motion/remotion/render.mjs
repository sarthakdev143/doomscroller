// Script JSON in, silent mp4 out: node render.mjs job.json
// job: {props, out, boxes, cache, concurrency}. props is the script plus the pipeline's timing; boxes receives every
// frame's visible text boxes for the overlap check (app/motion/quality.py). Models and the world map are fetched once
// into <cache>/remotion-public (served as Remotion's public dir); a model that will not download is left out and its
// template draws a procedural stand-in.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { bundle } from '@remotion/bundler';
import { renderMedia, selectComposition } from '@remotion/renderer';

const here = path.dirname(fileURLToPath(import.meta.url));
const job = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const pub = path.join(job.cache, 'remotion-public');
fs.mkdirSync(path.join(pub, 'models'), { recursive: true });

async function fetchTo(url, file) {
  if (fs.existsSync(file)) return true;
  try {
    // poly.pizza's CDN refuses requests without a browser user agent (403).
    const r = await fetch(url, { headers: { 'user-agent': 'Mozilla/5.0 (X11; Linux x86_64) doomscroller-motion' } });
    if (!r.ok) { console.warn(`${url}: HTTP ${r.status}`); return false; }
    fs.writeFileSync(`${file}.part`, Buffer.from(await r.arrayBuffer()));
    fs.renameSync(`${file}.part`, file);
    return true;
  } catch (e) { console.warn(`${url}: ${e.cause?.code || e.message}`); return false; }
}

// The curated set is committed (models/); poly.pizza answers 403 to datacenter IPs such as GitHub's runners, so the
// rest of the catalog is only tried remotely and falls back to procedural stand-ins where that fails.
const catalog = JSON.parse(fs.readFileSync(path.join(here, 'src', 'models.json'), 'utf8'));
const got = [];
await Promise.all(Object.entries(catalog.models).filter(([, m]) => m.uuid).map(async ([key, m]) => {
  const file = path.join(pub, 'models', `${key}.glb`), committed = path.join(here, 'models', `${key}.glb`);
  if (fs.existsSync(committed)) { fs.copyFileSync(committed, file); got.push(key); return; }
  if (await fetchTo(`https://static.poly.pizza/${m.uuid}.glb`, file)) got.push(key);
}));
if (!await fetchTo('https://unpkg.com/world-atlas@2.0.2/countries-110m.json', path.join(pub, 'countries-110m.json')))
  console.warn('world map unavailable');
const missing = Object.keys(catalog.models).filter(k => catalog.models[k].uuid && !got.includes(k));
if (missing.length) console.warn(`models unavailable, procedural stand-ins: ${missing.join(', ')}`);

const props = { ...job.props, assets: { models: got.sort() } };
const chromiumOptions = { gl: 'swangle' };  // no GPU on the runners: ANGLE over SwiftShader
const started = Date.now();
const serveUrl = await bundle({ entryPoint: path.join(here, 'src', 'index.jsx'), publicDir: pub });
const composition = await selectComposition({ serveUrl, id: props.template, inputProps: props, chromiumOptions });
const boxes = {}, errors = [];
let shown = -1;
await renderMedia({
  composition, serveUrl, codec: 'h264', outputLocation: job.out, inputProps: props, muted: true,
  // x264 encodes while the tabs draw, on the same 4 cores: its fastest presets leave them the CPU (crf 16 keeps the
  // picture; the file is only an intermediate, the mux copies it).
  concurrency: job.concurrency || null, chromiumOptions, imageFormat: 'jpeg', jpegQuality: 92, crf: 16, x264Preset: 'veryfast',
  timeoutInMilliseconds: 240000,
  onBrowserLog: ({ text, type }) => {
    if (text.startsWith('__boxes ')) { const d = JSON.parse(text.slice(8)); boxes[d.f] = d.b; }
    else if (type === 'error') errors.push(text);
  },
  onProgress: ({ progress }) => { const p = Math.floor(progress * 10); if (p !== shown) { shown = p; console.log(`render ${p * 10}%`); } },
});
fs.writeFileSync(job.boxes, JSON.stringify(boxes));
const result = { frames: composition.durationInFrames, seconds: Math.round((Date.now() - started) / 100) / 10,
                 concurrency: job.concurrency || null, models: got.length, missing_models: missing, browser_errors: errors.slice(0, 20) };
fs.writeFileSync(`${job.out}.json`, JSON.stringify(result, null, 2));
console.log(JSON.stringify(result));
