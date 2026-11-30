// The frame a clip is rendered into, and where its picture, captions, hook, logo and memes sit on it: the renderer's
// own numbers (app/clipper/canvas.py, render.py, captions.py), so the preview of any format lands where the render
// will. Pure (no DOM); a test checks it against the renderer. Every value is in pixels of the canvas.
import { roundEven } from "./transcript.js";

export const ASPECTS = ["9:16", "1:1", "4:5", "16:9"];
export const CANVASES = { "9:16": [1080, 1920], "1:1": [1080, 1080], "4:5": [1080, 1350], "16:9": [1920, 1080] };

const TOLERANCE = 0.03; // render._RATIO_TOLERANCE
const PILLARBOX_BELOW = 0.8; // canvas.PILLARBOX_BELOW
// Shorts (captions.Layout, framed_layout)
const SHORTS = { captionY: 1240, hookY: 250, brandY: 175, lowestCaption: 1440, lowestCredit: 1530 };
// Feeds (canvas._FEED_*)
const FEED = { margin: 54, brandY: 134, hookY: 200, captionShare: 0.8 };
const REACH_UP = 100;
const REACH_DOWN = 96;
const CREDIT_REACH = 22;
const CAPTION_TO_CREDIT = REACH_DOWN + 16 + CREDIT_REACH;
const PICTURE_GAP = 24;
// Memes (render._MEME_*) and the logo (render._LOGO_*)
const MEME_BAND_GAP = 90;
const MEME_FILL_Y = 230;
const LOGO_BOX = [220, 88];

/**
 * The frame of `aspect` for a source `width` x `height` in `layout` ("framed" | "fill"): {aspect, width, height,
 * picture: {x, y, w, h}, letterbox, captionY, hookY, hookTop (the hook's y is its top edge on a feed, its centre on
 * Shorts), brandY, meme: {width, top | bottom, minTop}}.
 */
export function frameOf(aspect, { layout = "framed", width = 16, height = 9 } = {}) {
  const key = CANVASES[aspect] ? aspect : "9:16";
  const [W, H] = CANVASES[key];
  const shorts = key === "9:16";
  const ratio = W / H;
  const src = width > 0 && height > 0 ? width / height : 16 / 9;
  let picture = { x: 0, y: 0, w: W, h: H };
  let fills = true;
  if (layout === "framed") {
    if (src > ratio + TOLERANCE) {
      const h = Math.max(2, roundEven((W * height) / width / 2) * 2);
      picture = { x: 0, y: Math.floor((H - h) / 2), w: W, h };
      fills = false;
    } else if (src < ratio - TOLERANCE) {
      const w = Math.max(2, roundEven((H * width) / height / 2) * 2);
      if (w < W * PILLARBOX_BELOW) {
        picture = { x: Math.floor((W - w) / 2), y: 0, w, h: H };
        fills = false;
      }
    }
  }
  const letterbox = !fills && picture.w >= W;
  const top = picture.y;
  const bottom = picture.y + picture.h;
  let captionY;
  let hookY;
  let brandY;
  if (shorts) {
    if (letterbox) {
      captionY = Math.min(bottom + PICTURE_GAP + REACH_UP, SHORTS.lowestCaption, SHORTS.lowestCredit - CAPTION_TO_CREDIT);
      hookY = Math.max(200, top - 300);
      brandY = Math.max(160, top - 48);
    } else {
      captionY = SHORTS.captionY;
      hookY = SHORTS.hookY;
      brandY = SHORTS.brandY;
    }
  } else {
    const lowestCredit = H - FEED.margin - CREDIT_REACH;
    const lowestCaption = H - FEED.margin - REACH_DOWN;
    captionY = letterbox
      ? Math.min(bottom + PICTURE_GAP + REACH_UP, lowestCaption, lowestCredit - CAPTION_TO_CREDIT)
      : Math.min(roundEven(H * FEED.captionShare), lowestCredit - CAPTION_TO_CREDIT);
    hookY = FEED.hookY;
    brandY = FEED.brandY;
  }
  const memeWidth = shorts ? 300 : W > H ? 340 : 260;
  const margin = shorts ? 0 : FEED.margin;
  let meme;
  if (letterbox) meme = { width: memeWidth, bottom: top - (shorts ? MEME_BAND_GAP : PICTURE_GAP), minTop: shorts ? 120 : margin };
  else meme = { width: memeWidth, top: shorts ? MEME_FILL_Y : margin + 66 };
  return { aspect: key, width: W, height: H, shorts, picture, fills, letterbox, captionY, hookY, hookTop: !shorts,
    brandY, meme, margin };
}

/** Where a logo sits ({x, y, w, h}, its box) for a logo `position` and `scale` (null: the default box). */
export function logoBox(f, position, scale) {
  const short = Math.min(f.width, f.height);
  const w = scale ? Math.max(2, Math.floor(roundEven(short * scale) / 2) * 2) : LOGO_BOX[0];
  const h = scale ? Math.max(2, Math.floor(roundEven(w * 0.5) / 2) * 2) : LOGO_BOX[1];
  const marginX = f.shorts ? 40 : f.margin;
  const rightBottomX = f.shorts ? 140 : f.margin;
  const topY = f.shorts ? 120 : f.margin;
  const lower = f.letterbox ? f.picture.y + f.picture.h - 24 : f.shorts ? 1530 : f.height - f.margin;
  switch (position) {
    case "top-left": return { x: marginX, y: topY, w, h, anchor: "left top" };
    case "top-right": return { x: f.width - w - marginX, y: topY, w, h, anchor: "right top" };
    case "bottom-left": return { x: marginX, y: lower - h, w, h, anchor: "left bottom" };
    case "bottom-right": return { x: f.width - w - rightBottomX, y: lower - h, w, h, anchor: "right bottom" };
    default: return { x: (f.width - w) / 2, y: f.brandY - h / 2, w, h, anchor: "center" };
  }
}

/** A canvas length as a share of the canvas: `pct(f, 300, "x")` -> "27.7778%". */
export function pct(f, value, axis = "x") {
  return `${((value / (axis === "x" ? f.width : f.height)) * 100).toFixed(4)}%`;
}

/** The label a format goes by. */
export const FORMAT_LABEL = { "9:16": "Shorts", "1:1": "Square", "4:5": "Portrait", "16:9": "Wide" };
