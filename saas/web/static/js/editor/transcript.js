// Editing by transcript: the excerpt's words, the words the clip keeps, and the cut those make. Pure (no DOM), so
// tests run it under node, and a test checks the cut against the engine's own (app/clipper/timeline.py).
//
// A word's number is its place in GET /edit `transcript.words` (every word of the excerpt, the clip's and the
// sentences around it). `keep` is the words the clip plays, as ascending [first, last] ranges: the spec's
// `cut.keep`. Times: `start_s`/`end_s` of a transcript word are excerpt seconds; "cut time" is seconds from the
// edited clip's first frame (what the timeline, the trim and the memes are placed on).

export const FPS = 30;
export const LEAD_IN = 0.06; // timeline.LEAD_IN_SEC
export const TAIL = 0.1; // timeline.TAIL_SEC
export const END_HOLD = 0.45; // render._END_HOLD: the run-on after a clip's last word, once its ending changed
const ENDS = /[.?!।॥]["'”’)\]]*$/;

/** Python's round(): an exact half goes to the even neighbour (timeline.on_grid rounds with it). */
export function roundEven(x) {
  return Math.abs(x % 1) === 0.5 ? 2 * Math.round(x / 2) : Math.round(x);
}

/** timeline.on_grid: a time on the 30 fps grid. */
export function onGrid(t) {
  return !Number.isFinite(t) || t <= 0 ? 0 : roundEven(t * FPS) / FPS;
}

/**
 * timeline.edit_segments, line for line: the segments that play `kept` (indexes into `words`, ascending). Removing
 * a word always cuts, however short the pause around it, and an edge never reaches a word that is not kept.
 */
export function editSegments(words, kept, maxGap, start = null, end = null) {
  const segs = [];
  let previous = null;
  for (const index of kept) {
    const word = words[index];
    let begin = Math.max(0, word.start_s - LEAD_IN);
    const adjacent = previous !== null && index === previous + 1;
    if (!adjacent && index > 0) begin = Math.max(begin, words[index - 1].end_s);
    if (segs.length && adjacent && begin - segs[segs.length - 1][1] <= maxGap) {
      segs[segs.length - 1][1] = word.end_s + TAIL;
    } else {
      if (segs.length && !adjacent) segs[segs.length - 1][1] = Math.min(segs[segs.length - 1][1], words[previous + 1].start_s);
      segs.push([begin, word.end_s + TAIL]);
    }
    previous = index;
  }
  if (segs.length && previous !== null && previous + 1 < words.length) {
    segs[segs.length - 1][1] = Math.min(segs[segs.length - 1][1], words[previous + 1].start_s);
  }
  if (segs.length && start !== null) segs[0][0] = Math.max(segs[0][0], start);
  if (segs.length && end !== null) segs[segs.length - 1][1] = Math.min(segs[segs.length - 1][1], end);
  return segs.map(([a, b]) => [onGrid(a), onGrid(b)]).filter(([a, b]) => b > a);
}

export const total = (segments) => segments.reduce((n, [a, b]) => n + Math.max(0, b - a), 0);

/** Every index in `keep`, ascending. */
export function flat(keep) {
  const out = [];
  for (const [a, b] of keep || []) for (let n = a; n <= b; n += 1) out.push(n);
  return out;
}

/** Ascending indexes as [first, last] ranges, touching ones joined. */
export function rangesOf(indexes) {
  const out = [];
  for (const n of [...new Set(indexes)].sort((a, b) => a - b)) {
    if (out.length && n === out[out.length - 1][1] + 1) out[out.length - 1][1] = n;
    else out.push([n, n]);
  }
  return out;
}

export function sameKeep(a, b) {
  return JSON.stringify(rangesOf(flat(a))) === JSON.stringify(rangesOf(flat(b)));
}

/**
 * GET /edit `transcript` in one shape, or null when the clip has none (a visual clip). Sentences come from the
 * manifest; a bundle from before they were kept gets them from punctuation and pauses here.
 */
export function readTranscript(raw) {
  if (!raw || typeof raw !== "object" || !Array.isArray(raw.words) || !raw.words.length) return null;
  const num = (v, d) => (Number.isFinite(Number(v)) && v !== null && v !== "" ? Number(v) : d);
  const words = raw.words.map((w, n) => ({
    w: n,
    text: String(w.text || ""),
    start_s: num(w.start_s, 0),
    end_s: Math.max(num(w.start_s, 0), num(w.end_s, 0)),
    i: Number.isInteger(w.i) ? w.i : null,
  }));
  const valid = (r) => Array.isArray(r) && r.length === 2 && Number.isInteger(r[0]) && Number.isInteger(r[1]) &&
    r[0] >= 0 && r[1] >= r[0] && r[1] < words.length;
  const cut = rangesOf(flat((Array.isArray(raw.cut) ? raw.cut : []).filter(valid)));
  const sentences = Array.isArray(raw.sentences) && raw.sentences.every(valid) && raw.sentences.length
    ? raw.sentences.map(([a, b]) => [a, b]) : sentencesOf(words);
  const segments = (Array.isArray(raw.segments) ? raw.segments : [])
    .filter((s) => Array.isArray(s) && s.length === 2).map(([a, b]) => [num(a, 0), num(b, 0)]);
  const speed = num(raw.speed, 1) > 0 ? num(raw.speed, 1) : 1;
  return {
    words,
    sentences,
    cut: cut.length ? cut : [[0, words.length - 1]],
    segments,
    speed,
    timed: raw.timed !== false,
    gap: num(raw.gap_s, 0.12),
    excerpt: num(raw.excerpt_s, words[words.length - 1].end_s + TAIL),
    extra: Math.max(0, num(raw.extra_s, 0)),
    max: num(raw.max_s, 90),
  };
}

/** Sentences from punctuation and pauses (bundles that did not keep their own). */
export function sentencesOf(words) {
  const out = [];
  let first = 0;
  words.forEach((w, n) => {
    const next = words[n + 1];
    const pause = next ? next.start_s - w.end_s : 0;
    if (!next || ENDS.test(w.text) || pause > 0.9) {
      out.push([first, n]);
      first = n + 1;
    }
  });
  return out;
}

/** The sentence ([first, last]) holding word `n`. */
export function sentenceOf(t, n) {
  return t.sentences.find(([a, b]) => a <= n && n <= b) || [n, n];
}

/** [a, b] widened to whole sentences (phrase-timed speech is cut only at them). */
export function wholeSentences(t, a, b) {
  return [sentenceOf(t, Math.min(a, b))[0], sentenceOf(t, Math.max(a, b))[1]];
}

/* ---- the cut ------------------------------------------------------------------------------------- */

/**
 * The segments (excerpt seconds) that play `keep`: the clip's own when it keeps what it kept (nothing is recut), else
 * cut exactly as the engine cuts (app/clipper/editor.py timed_cut). Phrase-timed speech is cut at the sentence's
 * words; the engine then moves each edge into the pause beside it, which only the audio shows.
 */
export function cutSegments(t, keep) {
  if (!keep.length) return [];
  if (sameKeep(keep, t.cut) && t.segments.length) return t.segments.map((s) => [...s]);
  if (t.timed) return editSegments(t.words, flat(keep), t.gap, 0, t.excerpt);
  return keep.map(([a, b]) => [onGrid(Math.max(0, t.words[a].start_s - LEAD_IN)), onGrid(t.words[b].end_s + TAIL)])
    .filter(([a, b]) => b > a);
}

/** timeline.output_time at the clip's speed: where an excerpt moment lands in the cut, or null past its end. */
export function toCut(segments, speed, x) {
  if (!Number.isFinite(x)) return null;
  let elapsed = 0;
  for (const [a, b] of segments) {
    if (x < a) return elapsed / speed;
    if (x <= b) return (elapsed + x - a) / speed;
    elapsed += b - a;
  }
  return null;
}

/** timeline.source_time at the clip's speed: the excerpt moment shown at cut time `t`. */
export function toSource(segments, speed, t) {
  if (!segments.length) return 0;
  if (!Number.isFinite(t)) return segments[0][0];
  let remaining = Math.max(0, t * speed);
  for (const [a, b] of segments) {
    if (remaining < b - a) return a + remaining;
    remaining -= b - a;
  }
  return segments[segments.length - 1][1];
}

/** Whether excerpt moment `x` still plays in the cut (the engine's rule for what stays anchored there). */
export function covers(segments, x, after = 0.15) {
  return segments.some(([a, b]) => a - 0.05 <= x && x <= b + after);
}

/**
 * Everything the page needs about one cut: its segments, how long the clip runs on its timeline (the cut at the
 * clip's speed, plus the held ending while it still ends on its first ending), and the words it plays on that
 * timeline. app/clipper/editor.py cut_timeline is the engine's side.
 */
export function cutModel(t, keep) {
  const segments = cutSegments(t, keep);
  const seconds = total(segments) / t.speed;
  const lastBefore = t.cut.length ? t.cut[t.cut.length - 1][1] : -1;
  const sameEnd = keep.length > 0 && keep[keep.length - 1][1] === lastBefore;
  const length = seconds + (sameEnd ? t.extra : END_HOLD);
  const kept = new Set(flat(keep));
  const words = [];
  for (const n of flat(keep)) {
    const w = t.words[n];
    const start = toCut(segments, t.speed, w.start_s);
    if (start === null) continue;
    const end = toCut(segments, t.speed, w.end_s);
    words.push({ w: n, i: w.i, text: w.text, start_s: start, end_s: Math.max(start, end === null ? seconds : end) });
  }
  return { keep, segments, speed: t.speed, seconds, length, endChanged: !sameEnd, kept, words };
}

/** Cut time `t` on cut `before`, carried to cut `after` through the excerpt moment it shows. */
export function carry(before, after, t) {
  const y = toCut(after.segments, after.speed, toSource(before.segments, before.speed, t));
  return y === null ? after.length : y;
}

/** `keep` with words [a, b] kept (`on`) or removed. */
export function setRange(keep, a, b, on) {
  const set = new Set(flat(keep));
  for (let n = Math.min(a, b); n <= Math.max(a, b); n += 1) {
    if (on) set.add(n);
    else set.delete(n);
  }
  return rangesOf([...set]);
}

/**
 * The sentences outside the cut that could join it, nearest first: those wholly before its first word (`before`)
 * and wholly after its last (`after`). An excerpt from before bundles kept sentences around the cut has none.
 */
export function context(t, keep) {
  if (!keep.length) return { before: [], after: [] };
  const first = keep[0][0];
  const last = keep[keep.length - 1][1];
  return {
    before: t.sentences.filter(([, b]) => b < first).reverse(),
    after: t.sentences.filter(([a]) => a > last),
  };
}

/** Words removed inside the cut's span (what the transcript shows struck through), as ranges. */
export function removed(t, keep) {
  if (!keep.length) return [];
  const kept = new Set(flat(keep));
  const out = [];
  for (let n = keep[0][0]; n <= keep[keep.length - 1][1]; n += 1) if (!kept.has(n)) out.push(n);
  return rangesOf(out);
}
