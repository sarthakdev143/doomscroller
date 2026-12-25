// India's rupee copy of the site (functions/_middleware.js rupeePages): the export writes every page in dollars at its
// path and in rupees under /inr/; a visitor Cloudflare places in India gets the rupee copy at the same URL, everyone
// else (and an unknown country) the dollar one. On the real runtime, with a small public/ of its own.
//
// Run: npm test   (from edge/; this file alone: node --test test/rupee-pages.test.mjs)
import { after, before, describe, test } from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { rupeePath } from "../functions/_middleware.js";
import { SITE, makeSite } from "./site-helpers.mjs";

const PAGES = {
  "index.html": "<p>home in dollars</p>",
  "pricing/index.html": "<p>pricing in dollars</p>",
  "only-dollars/index.html": "<p>no rupee copy</p>",
  "inr/index.html": "<p>home in rupees</p>",
  "inr/pricing/index.html": "<p>pricing in rupees</p>",
  "404.html": "<p>not found</p>",
};

let mf;
const dir = mkdtempSync(join(tmpdir(), "rupee-pages-"));
const page = (html) => `<!doctype html><html><head><title>t</title><script>1</script></head><body>${html}</body></html>`;
const get = (path, country, init = {}) => mf.dispatchFetch(`${SITE}${path}`, {
  redirect: "manual", ...init, ...(country ? { cf: { country } } : {}),
  headers: { Accept: "text/html", "CF-Connecting-IP": "203.0.113.9", ...(init.headers || {}) },
});

before(async () => {
  for (const [rel, html] of Object.entries(PAGES)) {
    mkdirSync(join(dir, rel, ".."), { recursive: true });
    writeFileSync(join(dir, rel), page(html));
  }
  mf = await makeSite({ publicDir: dir });
});
after(async () => {
  if (mf) await mf.dispose();
  rmSync(dir, { recursive: true, force: true });
});

describe("rupee pages", () => {
  test("only pages have a rupee copy", () => {
    assert.equal(rupeePath("/"), "/inr/");
    assert.equal(rupeePath("/pricing/"), "/inr/pricing/");
    assert.equal(rupeePath("/alternatives/opus-clip/"), "/inr/alternatives/opus-clip/");
    for (const p of ["/static/css/site.css", "/og/pricing.png", "/robots.txt", "/sitemap.xml", "/api/waitlist",
      "/inr", "/inr/", "/inr/pricing/", "/waitlist-admin/"]) assert.equal(rupeePath(p), null, p);
  });

  test("India gets the rupee copy at the same URL, with the site's headers", async () => {
    for (const [path, words] of [["/", "home in rupees"], ["/pricing/", "pricing in rupees"]]) {
      const r = await get(path, "IN");
      assert.equal(r.status, 200, path);
      const html = await r.text();
      assert.ok(html.includes(words), path);
      const csp = r.headers.get("content-security-policy") || "";
      const nonce = (csp.match(/'nonce-([^']+)'/) || [])[1];
      assert.ok(nonce && html.includes(`<script nonce="${nonce}">`), "the nonce reaches the rupee copy too");
    }
  });

  test("every other country, and an unknown one, gets dollars", async () => {
    // D1 (2026-12-25 audit): unknown country is an explicit "XX" from Cloudflare — omitting cf
    // entirely makes the LOCAL miniflare default cf.country to IN (test-harness artifact, not
    // production behavior; real Cloudflare always sets cf.country, "XX" when unknown).
    for (const country of ["US", "GB", "DE", "XX"]) {
      const r = await get("/pricing/", country);
      assert.equal(r.status, 200, country);
      assert.ok((await r.text()).includes("pricing in dollars"), country);
    }
  });

  test("anything without a rupee copy is the dollar site's own answer", async () => {
    const only = await get("/only-dollars/", "IN");
    assert.ok((await only.text()).includes("no rupee copy"));
    const bare = await get("/pricing", "IN"); // the trailing-slash redirect names the page's own URL, never /inr/
    assert.ok([301, 307, 308].includes(bare.status), String(bare.status));
    assert.ok(!(bare.headers.get("location") || "").includes("/inr"), bare.headers.get("location"));
    await bare.arrayBuffer();
    const post = await get("/", "IN", { method: "POST", body: "x" });
    assert.ok(!(await post.text()).includes("home in rupees"), "only GET and HEAD are swapped");
  });
});
