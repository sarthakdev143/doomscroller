// The word captions in the preview, in the look the customer picked. The render burns them in with libass
// (app/clipper/captions.py); this draws the same words, grouped the same way (group_words), at the same place and
// size, in each style's look, so a style or a cut can be judged before rendering. The grouping and the per-word
// state are pure (tests run them under node); paint() is the only part that touches the DOM.

// app/clipper/caption_styles.py, mirrored (tests/saas/test_web_editor_transcript.py keeps them in step).
export const STYLES = {
  bold: { label: "Bold", highlight: "color", upper: true, size: 92, grow: 1.12, maxWords: 3, lineChars: 16, outline: 8, shadow: 3, blur: 0 },
  minimal: { label: "Minimal", highlight: "reveal", upper: false, size: 80, grow: 1.0, maxWords: 4, lineChars: 20, outline: 4, shadow: 0, blur: 4 },
  karaoke: { label: "Karaoke", highlight: "karaoke", upper: true, size: 90, grow: 1.0, maxWords: 3, lineChars: 16, outline: 7, shadow: 3, blur: 0 },
  pop: { label: "Pop", highlight: "pop", upper: true, size: 96, grow: 1.07, maxWords: 3, lineChars: 14, outline: 8, shadow: 3, blur: 0 },
  boxed: { label: "Boxed", highlight: "box", upper: true, size: 86, grow: 1.0, maxWords: 3, lineChars: 16, outline: 7, shadow: 2, blur: 0 },
  twotone: { label: "Two-tone", highlight: "accent", upper: false, size: 88, grow: 1.06, maxWords: 3, lineChars: 17, outline: 7, shadow: 3, blur: 0 },
};
export const STYLE_NAMES = Object.keys(STYLES);
const GROUP_GAP = 0.5; // captions._MAX_GROUP_GAP_SEC
const HOLD = 0.35; // captions._MAX_HOLD_SEC
const STOPS = [".", "?", "!", ",", "।", "॥"]; // captions._GROUP_STOPS
const PLAIN = new Set(["really", "actually", "because", "something", "everything", "anything", "nothing", "probably",
  "basically", "literally", "obviously", "definitely", "absolutely", "honestly"]);

/** Columns a word takes (captions.visual_len): combining marks and joiners take none. */
export function visualLen(text) {
  return [...String(text || "")].filter((c) => !/[\p{Mn}\p{Me}\p{Cf}]/u.test(c)).length;
}

/** captions.group_words: words (cut time, {text, start_s, end_s}) into the groups shown together. */
export function groupWords(words, maxWords = 3, lineChars = 16) {
  const groups = [];
  let current = [];
  for (const word of words) {
    const last = current[current.length - 1];
    const tooFar = last && word.start_s - last.end_s > GROUP_GAP;
    const tooLong = last && current.reduce((n, w) => n + visualLen(w.text) + 1, 0) + visualLen(word.text) > lineChars * 2;
    if (current.length && (tooFar || tooLong || current.length >= maxWords)) {
      groups.push(current);
      current = [];
    }
    current.push(word);
    if (STOPS.some((s) => word.text.endsWith(s))) {
      groups.push(current);
      current = [];
    }
  }
  if (current.length) groups.push(current);
  return groups;
}

/** captions._line_breaks: where a group's words wrap onto a second line (the index the second line starts at). */
export function lineBreak(texts, lineChars) {
  const width = texts.reduce((n, t) => n + visualLen(t) + 1, 0) - 1;
  if (width <= lineChars || texts.length < 2) return texts.length;
  let best = 1;
  let diff = Infinity;
  for (let split = 1; split < texts.length; split += 1) {
    const left = texts.slice(0, split).reduce((n, t) => n + visualLen(t) + 1, 0);
    const right = texts.slice(split).reduce((n, t) => n + visualLen(t) + 1, 0);
    if (Math.abs(left - right) < diff) {
      best = split;
      diff = Math.abs(left - right);
    }
  }
  return best;
}

/** The `accent` style's emphasis (captions._emphasised): every number, else the line's one long content word. */
export function emphasised(texts) {
  const marked = new Set();
  texts.forEach((t, n) => {
    if (/[0-9$%₹€£]/.test(t)) marked.add(n);
  });
  if (marked.size || !texts.length) return marked;
  const bare = texts.map((t) => t.replace(/^[.,?!:;"'()।॥…“”‘’]+|[.,?!:;"'()।॥…“”‘’]+$/g, ""));
  let best = 0;
  bare.forEach((b, n) => {
    if (visualLen(b) > visualLen(bare[best])) best = n;
  });
  const shortest = /[ऀ-ॿ]/.test(bare[best]) ? 5 : 7;
  if (visualLen(bare[best]) >= shortest && !PLAIN.has(bare[best].toLowerCase())) marked.add(best);
  return marked;
}

/** The caption groups of a cut, each with when it shows: [{words, start, end}]. */
export function timedGroups(words, style) {
  const s = STYLES[style] || STYLES.bold;
  const groups = groupWords(words, s.maxWords, s.lineChars);
  return groups.map((g, n) => {
    const next = groups[n + 1];
    const end = g[g.length - 1].end_s + HOLD;
    return { words: g, start: g[0].start_s, end: next ? Math.min(end, next[0].start_s) : end };
  });
}

/** The group showing at `t`, or -1 (binary search: groups are in time order and never overlap). */
export function groupAt(groups, t) {
  let lo = 0;
  let hi = groups.length - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (t < groups[mid].start) hi = mid - 1;
    else if (t >= groups[mid].end) lo = mid + 1;
    else return mid;
  }
  return -1;
}

/** Each word's state at `t`: "said", "now" or "waiting", and how far the karaoke fill has run (0-1). */
export function wordStates(group, t) {
  return group.words.map((w, n) => {
    const next = group.words[n + 1];
    const until = next ? next.start_s : w.end_s + HOLD;
    if (t < w.start_s) return { state: "waiting", fill: 0 };
    if (t < until) return { state: "now", fill: Math.min(1, (t - w.start_s) / Math.max(0.05, w.end_s - w.start_s)) };
    return { state: "said", fill: 1 };
  });
}

/** Draws the captions into `box` (the overlay's caption layer). */
export class CaptionLayer {
  constructor(box) {
    this.box = box;
    this.groups = [];
    this.style = "bold";
    this.shown = -2;
    this.spans = [];
    this.key = "";
  }

  /** `words`: the cut's words in cut time with fixes applied ({text, start_s, end_s}); `upper`: style casing. */
  set(words, style, { on = true } = {}) {
    const key = `${style}|${on}|${words.map((w) => `${w.text}@${w.start_s.toFixed(3)}`).join(" ")}`;
    if (key === this.key) return;
    this.key = key;
    this.style = STYLES[style] ? style : "bold";
    this.groups = on ? timedGroups(words, this.style) : [];
    this.box.dataset.style = this.style;
    this.shown = -2;
  }

  paint(t) {
    const k = groupAt(this.groups, t);
    if (k !== this.shown) {
      this.shown = k;
      this.box.textContent = "";
      this.spans = [];
      if (k >= 0) this.build(this.groups[k]);
    }
    if (k < 0) return;
    wordStates(this.groups[k], t).forEach((s, n) => {
      const span = this.spans[n];
      if (span.dataset.state !== s.state) span.dataset.state = s.state;
      if (this.style === "karaoke") span.style.setProperty("--fill", `${Math.round(s.fill * 100)}%`);
    });
  }

  build(group) {
    const s = STYLES[this.style];
    const texts = group.words.map((w) => (s.upper ? w.text.toLocaleUpperCase() : w.text));
    const wrap = lineBreak(texts, s.lineChars);
    const accent = s.highlight === "accent" ? emphasised(texts) : new Set();
    const line = document.createElement("span");
    line.className = "ed-cap__line";
    texts.forEach((text, n) => {
      if (n === wrap) line.append(document.createElement("br"));
      else if (n) line.append(" ");
      const span = document.createElement("span");
      span.className = "ed-cap__w";
      span.textContent = text;
      span.dataset.text = text; // karaoke draws its yellow copy from it
      span.dataset.state = "waiting";
      if (accent.has(n)) span.dataset.accent = "true";
      line.append(span);
      this.spans.push(span);
    });
    this.box.append(line);
  }

  clear() {
    this.key = "";
    this.groups = [];
    this.shown = -2;
    this.box.textContent = "";
  }
}
