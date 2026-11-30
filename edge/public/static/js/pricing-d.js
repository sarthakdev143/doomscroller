// /pricing's estimator (templates/pricing.html): your video's length and the Shorts you take, the two terms of the
// charge drawn as bars, and the larger one paid. Every number is a row of the server's tables (data-estimate, from
// saas/web/routes.py estimate, which reads billing's own functions): this script looks them up and does no price
// arithmetic of its own, so what it shows is what billing charges.
//   caps[m - 1]     the most Shorts an m-minute video gives
//   shorts[k - 1]   the Shorts' term, in minutes, for k Shorts
//   amounts[c - 1]  what c minutes cost (absent without a catalog: the page then shows minutes only)

const box = document.querySelector("[data-p-est]");

if (box) {
  const table = JSON.parse(box.dataset.estimate);
  const minutes = box.querySelector('[data-p-range="minutes"]');
  const shorts = box.querySelector('[data-p-range="shorts"]');
  const one = (sel) => box.querySelector(sel);
  const out = {
    minutes: one("[data-p-minutes]"),
    shorts: one("[data-p-shorts]"),
    cap: one("[data-p-cap]"),
    video: one('[data-p-val="video"]'),
    fin: one('[data-p-val="shorts"]'),
    barVideo: one('[data-p-bar="video"]'),
    barShorts: one('[data-p-bar="shorts"]'),
    amount: one("[data-p-amount]"),
    charged: one("[data-p-charged]"),
    unit: one("[data-p-unit]"),
  };
  const text = (el, value) => {
    if (el && el.textContent !== value) el.textContent = value;
  };
  // the range's own track fills up to the thumb (a CSS variable: no style attribute, CSP-clean)
  const fill = (range) => {
    const lo = Number(range.min);
    const hi = Number(range.max);
    const k = hi > lo ? (Number(range.value) - lo) / (hi - lo) : 1;
    range.style.setProperty("--pd-fill", `${(k * 100).toFixed(2)}%`);
  };

  const paint = () => {
    const m = Number(minutes.value);
    const cap = table.caps[m - 1];
    if (shorts.max !== String(cap)) shorts.max = String(cap);
    if (Number(shorts.value) > cap) shorts.value = String(cap);
    const k = Number(shorts.value);
    const fin = table.shorts[k - 1];
    const charged = Math.max(m, fin); // billing's charge_for: the larger term, the video's on a tie
    const big = Math.max(1, charged);
    box.dataset.win = fin > m ? "shorts" : "video";
    text(out.minutes, String(m));
    text(out.shorts, String(k));
    text(out.cap, String(cap));
    text(out.video, String(m));
    text(out.fin, String(fin));
    text(out.charged, String(charged));
    text(out.unit, charged === 1 ? "minute" : "minutes");
    if (table.amounts) text(out.amount, table.amounts[charged - 1]);
    out.barVideo.style.transform = `scale(${(m / big).toFixed(4)}, 1)`;
    out.barShorts.style.transform = `scale(${(fin / big).toFixed(4)}, 1)`;
    minutes.setAttribute("aria-valuetext", `${m} ${m === 1 ? "minute" : "minutes"}`);
    shorts.setAttribute("aria-valuetext", `${k} ${k === 1 ? "Short" : "Shorts"}`);
    fill(minutes);
    fill(shorts);
  };

  for (const range of [minutes, shorts]) {
    range.addEventListener("input", paint);
    // the thumb turns recording red while a hand is on it, as the home page's does
    range.addEventListener("pointerdown", () => range.classList.add("is-live"));
    for (const end of ["pointerup", "pointercancel", "blur"]) {
      range.addEventListener(end, () => range.classList.remove("is-live"));
    }
  }
  box.classList.add("is-ready");
  paint();
}
