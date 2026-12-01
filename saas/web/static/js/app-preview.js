// The new job's preview: a 9:16 frame drawn the way the renderer lays a Short out, from the video's own picture
// (the link's thumbnail, or a frame taken from the chosen file before it uploads), and redrawn as the options
// move: Framed (the whole picture over a dimmed, zoomed copy of itself) morphs into Fill (cropped to the screen),
// captions and memes come and go, the logo sits in its corner, and one card stands behind it per clip asked for.
// Until there is a source it shows a picture from the sample Shorts.

const MAX_STACK = 6;

/** A frame from a local video file, as a JPEG data URL (or "" if the browser cannot decode it). */
export function frameOf(file) {
  return new Promise((resolve) => {
    const url = URL.createObjectURL(file);
    const v = document.createElement("video");
    v.muted = true;
    v.playsInline = true;
    v.preload = "auto";
    let done = false;
    const finish = (out) => {
      if (done) return;
      done = true;
      URL.revokeObjectURL(url);
      v.removeAttribute("src");
      v.load();
      resolve(out);
    };
    v.addEventListener("loadedmetadata", () => {
      v.currentTime = Math.min(Math.max(1, (v.duration || 0) * 0.3), 45);
    });
    v.addEventListener("seeked", () => {
      try {
        const w = 640;
        const h = Math.round((w * (v.videoHeight || 9)) / (v.videoWidth || 16));
        const c = document.createElement("canvas");
        c.width = w;
        c.height = h;
        c.getContext("2d").drawImage(v, 0, 0, w, h);
        finish(c.toDataURL("image/jpeg", 0.82));
      } catch (_) {
        finish("");
      }
    });
    v.addEventListener("error", () => finish(""));
    window.setTimeout(() => finish(""), 8000);
    v.src = url;
  });
}

export function preview(root) {
  if (!root) return { set() {} };
  const imgs = [...root.querySelectorAll("[data-preview-img]")];
  const stack = root.querySelector("[data-preview-stack]");
  const logo = root.querySelector("[data-preview-logo]");
  const slot = root.querySelector("[data-preview-slot]"); // where a logo will sit, until there is one
  const label = root.parentElement?.querySelector("[data-preview-label]");
  const styleImg = root.querySelector("[data-preview-style]"); // the chosen caption look, as libass draws it
  let styleLabel = "";
  let src = imgs[0]?.getAttribute("src") || "";

  return {
    /** Any of: src (+ remote: a third-party image, drawn with no referrer; sample: not the user's), layout,
     *  captions, memes, logo (a URL, or "" for none), clips (a number, or "auto": the whole stack),
     *  captionStyle + lang ("en"|"hi") + captionLabel. */
    set(o = {}) {
      if (o.src && o.src !== src) {
        src = o.src;
        imgs.forEach((img) => {
          img.referrerPolicy = o.remote ? "no-referrer" : "";
          img.src = o.src;
        });
        root.dataset.source = o.sample ? "sample" : "own";
      }
      if (o.layout) root.dataset.layout = o.layout === "fill" ? "fill" : "framed";
      if (o.captions !== undefined) root.dataset.captions = o.captions ? "on" : "off";
      if (o.memes !== undefined) root.dataset.memes = o.memes ? "on" : "off";
      if (o.captionLabel !== undefined) styleLabel = o.captionLabel;
      if (styleImg && (o.captionStyle || o.lang)) {
        if (o.captionStyle) root.dataset.style = o.captionStyle;
        if (o.lang) root.dataset.lang = o.lang;
        const url = `/static/media/caption-styles/${root.dataset.style || "bold"}-${root.dataset.lang || "en"}.webp`;
        if (styleImg.dataset.url !== url) {
          styleImg.dataset.url = url;
          // Shown once loaded, so the placeholder bars never blink out before the real look arrives.
          styleImg.onload = () => root.setAttribute("data-style-ready", "");
          styleImg.src = url;
        }
      }
      if (o.logo !== undefined) {
        logo.hidden = !o.logo;
        if (o.logo) logo.src = o.logo;
        if (slot) slot.hidden = Boolean(o.logo);
      }
      if (o.clips !== undefined) {
        const n = o.clips === "auto" ? MAX_STACK : Math.max(0, Math.min(MAX_STACK, (Number(o.clips) || 1) - 1));
        while (stack.children.length < n) {
          const card = document.createElement("i");
          card.style.setProperty("--k", String(stack.children.length + 1));
          stack.append(card);
        }
        [...stack.children].forEach((card, i) => card.classList.toggle("is-on", i < n));
      }
      if (label) {
        const bits = [root.dataset.layout === "fill" ? "Fill the screen" : "Framed"];
        if (root.dataset.captions === "on") bits.push(styleLabel ? `${styleLabel} captions` : "word captions");
        if (root.dataset.memes === "on") bits.push("memes");
        label.textContent = bits.join(" · ");
      }
    },
  };
}
