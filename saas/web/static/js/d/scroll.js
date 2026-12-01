// The page's scroll. Everything on the page is a function of one number, the scroll position, read once per frame
// from here (never from the DOM in the middle of a frame).
//
// A mouse wheel moves the page in 100 px jumps, and every scene is scrubbed by the scroll, so a raw wheel would make
// every scene stutter in steps. Wheel and keyboard input therefore set a target, and the position eases toward it on
// the page's frame clock (a critically damped follow, ~140 ms): the scenes move as continuously as the hand does, and
// they stop when the hand stops. Touch, the scrollbar, find-in-page and anchor jumps are the browser's own: the
// position simply follows them. Nothing here ever scrolls the page on its own.

const clamp = (x, a, b) => Math.max(a, Math.min(b, x));

/** Does an element between the target and the page scroll this way itself (a textarea, a list)? Then it is its own. */
function ownScroller(node, dy) {
  for (let el = node; el && el !== document.body && el !== document.documentElement; el = el.parentElement) {
    if (el.nodeType !== 1) continue;
    if (el.matches?.("textarea, select, [data-d-own-scroll]")) return true;
    const cs = getComputedStyle(el);
    if (!/(auto|scroll)/.test(cs.overflowY)) continue;
    if (el.scrollHeight <= el.clientHeight + 1) continue;
    if (dy > 0 ? el.scrollTop + el.clientHeight < el.scrollHeight - 1 : el.scrollTop > 0) return true;
  }
  return false;
}

export class Scroller {
  constructor({ smooth = true } = {}) {
    this.smooth = smooth;
    this.y = window.scrollY;
    this.target = this.y;
    this.vel = 0;
    this.moving = false;
    this.lastSet = -1;
    this.max = 0;
    this.vh = window.innerHeight;
    this.onInput = null; // called on every wheel, key, touch or pointer input (the idle clocks listen)
    this.measure();
    if (smooth) this.bind();
    window.addEventListener("scroll", () => this.native(), { passive: true });
  }

  measure() {
    this.vh = window.innerHeight;
    this.max = Math.max(0, document.documentElement.scrollHeight - this.vh);
    this.target = clamp(this.target, 0, this.max);
  }

  bind() {
    window.addEventListener("wheel", (e) => this.wheel(e), { passive: false });
    window.addEventListener("keydown", (e) => this.key(e));
  }

  wheel(e) {
    this.onInput?.();
    if (e.ctrlKey || e.defaultPrevented) return; // pinch-zoom and the page's own handlers
    let dx = e.deltaX;
    let dy = e.deltaY;
    if (e.deltaMode === 1) {
      dx *= 40;
      dy *= 40;
    } else if (e.deltaMode === 2) {
      dx *= this.vh;
      dy *= this.vh;
    }
    if (Math.abs(dx) > Math.abs(dy) || !dy) return; // sideways: the drags' business
    if (ownScroller(e.target, dy)) return;
    e.preventDefault();
    if (!this.moving) this.target = this.y = window.scrollY;
    this.target = clamp(this.target + dy, 0, this.max);
    this.moving = true;
  }

  key(e) {
    if (e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey) return;
    const t = e.target;
    if (t && t.closest?.("input, textarea, select, button, summary, [contenteditable], [role=slider], audio, video")) return;
    const page = this.vh * 0.86;
    const steps = {
      ArrowDown: 120, ArrowUp: -120, PageDown: page, PageUp: -page, " ": e.shiftKey ? -page : page,
      Home: -Infinity, End: Infinity,
    };
    if (!(e.key in steps)) return;
    this.onInput?.();
    e.preventDefault();
    if (!this.moving) this.target = this.y = window.scrollY;
    const d = steps[e.key];
    this.target = d === Infinity ? this.max : d === -Infinity ? 0 : clamp(this.target + d, 0, this.max);
    this.moving = true;
  }

  /** A scroll the browser made (touch, scrollbar, find, an anchor): follow it. One we made ourselves is ignored. */
  native() {
    const y = window.scrollY;
    if (this.moving && Math.abs(y - this.lastSet) < 1.5) return;
    this.moving = false;
    this.y = this.target = y;
    this.vel = 0;
  }

  /** Jump at once (a cut): no travel through what lies between. */
  jump(y) {
    this.moving = false;
    this.y = this.target = clamp(y, 0, this.max);
    this.vel = 0;
    window.scrollTo(0, this.y);
    this.lastSet = this.y;
  }

  /** Once per frame: advance toward the target and return the position everything is drawn at. */
  tick(dt) {
    if (!this.moving) {
      this.y = window.scrollY;
      return this.y;
    }
    // critically damped spring: no overshoot, no constant-speed tail (substepped, so a slow frame stays stable)
    const w = 14;
    const n = Math.max(1, Math.ceil(dt / (1 / 120)));
    const h = dt / n;
    for (let i = 0; i < n; i++) {
      const a = -w * w * (this.y - this.target) - 2 * w * this.vel;
      this.vel += a * h;
      this.y += this.vel * h;
    }
    if (Math.abs(this.y - this.target) < 0.4 && Math.abs(this.vel) < 8) {
      this.y = this.target;
      this.vel = 0;
      this.moving = false;
    }
    window.scrollTo(0, this.y);
    this.lastSet = this.y;
    return this.y;
  }
}
