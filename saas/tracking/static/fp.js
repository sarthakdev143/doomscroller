/*! fp.js - the device fingerprint for abuse checks, and nothing else. No dependencies, no network, no cookie.
 *
 * Loaded instead of t.js while first-party analytics are off (SAAS_FIRST_PARTY_ANALYTICS, the default). It fills
 * input[name=fp] / input[name=ts] on identity forms and exposes window.dsFingerprint() -> Promise<string>, so
 * one-free-tier-per-device, signup risk and fingerprint bans keep working. The fingerprint code between the
 * markers is t.js's own, byte for byte (tests/saas/test_web_app_analytics_off.py holds them equal), so a device gets
 * the same value whichever script ran.
 */
(function () {
  'use strict';
  var W = window, D = document, N = navigator;
  if (W.__dsTracker || W.__dsFp) return;
  W.__dsFp = 1;
  var BOOT = Date.now();
  var fpValue = null, fpPromise = null;
  function clip(s, n) { s = s == null ? '' : String(s); return s.length > n ? s.slice(0, n) : s; }

  // >>> shared with t.js
  // 128-bit non-cryptographic hash (cyrb128). Same answer in every context, secure or not.
  function hash128(str) {
    var h1 = 1779033703, h2 = 3144134277, h3 = 1013904242, h4 = 2773480762;
    for (var i = 0, k; i < str.length; i++) {
      k = str.charCodeAt(i);
      h1 = h2 ^ Math.imul(h1 ^ k, 597399067);
      h2 = h3 ^ Math.imul(h2 ^ k, 2869860233);
      h3 = h4 ^ Math.imul(h3 ^ k, 951274213);
      h4 = h1 ^ Math.imul(h4 ^ k, 2716044179);
    }
    h1 = Math.imul(h3 ^ (h1 >>> 18), 597399067);
    h2 = Math.imul(h4 ^ (h2 >>> 22), 2869860233);
    h3 = Math.imul(h1 ^ (h3 >>> 17), 951274213);
    h4 = Math.imul(h2 ^ (h4 >>> 19), 2716044179);
    h1 ^= (h2 ^ h3 ^ h4); h2 ^= h1; h3 ^= h1; h4 ^= h1;
    return [h1, h2, h3, h4].map(function (x) { return ('00000000' + (x >>> 0).toString(16)).slice(-8); }).join('');
  }

  // --------------------------------------------------------------------------------- fingerprint
  function canvasFp() {
    try {
      var c = D.createElement('canvas'); c.width = 240; c.height = 60;
      var x = c.getContext('2d'); if (!x) return 'nocanvas';
      x.textBaseline = 'top'; x.font = "14px 'Arial'"; x.fillStyle = '#f60'; x.fillRect(125, 1, 62, 20);
      x.fillStyle = '#069'; x.fillText('Cwm fjordbank glyphs vext quiz 😃', 2, 15);
      x.fillStyle = 'rgba(102,204,0,0.7)'; x.fillText('Cwm fjordbank glyphs vext quiz', 4, 17);
      x.globalCompositeOperation = 'multiply'; x.fillStyle = 'rgb(255,0,255)';
      x.beginPath(); x.arc(50, 50, 50, 0, Math.PI * 2, true); x.closePath(); x.fill();
      return hash128(c.toDataURL());
    } catch (e) { return 'err'; }
  }
  function webglInfo() {
    try {
      var c = D.createElement('canvas');
      var gl = c.getContext('webgl') || c.getContext('experimental-webgl');
      if (!gl) return { v: 'nogl' };
      var dbg = gl.getExtension('WEBGL_debug_renderer_info');
      var v = dbg ? gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL) : gl.getParameter(gl.VENDOR);
      var r = dbg ? gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER);
      var p = [gl.MAX_TEXTURE_SIZE, gl.MAX_VIEWPORT_DIMS, gl.MAX_RENDERBUFFER_SIZE, gl.MAX_VERTEX_ATTRIBS,
        gl.MAX_TEXTURE_IMAGE_UNITS, gl.ALIASED_LINE_WIDTH_RANGE].map(function (q) {
        var val = gl.getParameter(q); return val && val.length ? Array.prototype.join.call(val, 'x') : String(val);
      }).join(',');
      return { v: clip(v, 80), r: clip(r, 120), p: p, e: (gl.getSupportedExtensions() || []).length };
    } catch (e) { return { v: 'err' }; }
  }
  function audioFp() {
    return new Promise(function (resolve) {
      var done = false;
      function fin(v) { if (!done) { done = true; resolve(v); } }
      try {
        var AC = W.OfflineAudioContext || W.webkitOfflineAudioContext;
        if (!AC) return fin('noaudio');
        var ctx = new AC(1, 5000, 44100), osc = ctx.createOscillator(), comp = ctx.createDynamicsCompressor();
        osc.type = 'triangle'; osc.frequency.value = 10000;
        comp.threshold.value = -50; comp.knee.value = 40; comp.ratio.value = 12; comp.attack.value = 0; comp.release.value = 0.25;
        osc.connect(comp); comp.connect(ctx.destination); osc.start(0);
        setTimeout(function () { fin('timeout'); }, 1000);
        ctx.oncomplete = function (ev) {
          var d = ev.renderedBuffer.getChannelData(0), s = 0;
          for (var i = 4500; i < 5000; i++) s += Math.abs(d[i]);
          fin(s.toFixed(6));
        };
        var pr = ctx.startRendering();
        if (pr && pr.catch) pr.catch(function () { fin('err'); });
      } catch (e) { fin('err'); }
    });
  }
  var FONTS = ['Arial', 'Arial Black', 'Calibri', 'Cambria', 'Candara', 'Comic Sans MS', 'Consolas', 'Courier New',
    'Georgia', 'Helvetica', 'Helvetica Neue', 'Impact', 'Lucida Console', 'Lucida Grande', 'Menlo', 'Monaco',
    'Palatino', 'Segoe UI', 'Tahoma', 'Times New Roman', 'Trebuchet MS', 'Verdana', 'Roboto', 'Ubuntu',
    'Noto Sans', 'Noto Sans Devanagari', 'Mangal', 'Nirmala UI', 'Apple Color Emoji', 'Segoe UI Emoji',
    'Cantarell', 'DejaVu Sans', 'Liberation Sans', 'Fira Sans', 'Source Sans Pro', 'Open Sans', 'PingFang SC',
    'Microsoft YaHei', 'MS Gothic', 'Avenir', 'Futura', 'Gill Sans', 'Optima', 'Franklin Gothic Medium'];
  function fontsFp() {
    try {
      var c = D.createElement('canvas').getContext('2d'); if (!c) return 'nofonts';
      var text = 'mmMwWLliI0fiflO&1', bases = ['monospace', 'sans-serif', 'serif'], base = {}, bits = '';
      bases.forEach(function (b) { c.font = '72px ' + b; base[b] = c.measureText(text).width; });
      FONTS.forEach(function (f) {
        var hit = bases.some(function (b) { c.font = '72px "' + f + '", ' + b; return c.measureText(text).width !== base[b]; });
        bits += hit ? '1' : '0';
      });
      return bits;
    } catch (e) { return 'err'; }
  }
  function tzName() { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || ''; } catch (e) { return ''; } }
  function signals() {
    var s = {
      sw: screen.width, sh: screen.height, cd: screen.colorDepth, dpr: W.devicePixelRatio || 1,
      vw: W.innerWidth, vh: W.innerHeight, tz: tzName(), lang: N.language || '',
      langs: (N.languages || []).slice(0, 5), hc: N.hardwareConcurrency || 0, dm: N.deviceMemory || 0,
      touch: N.maxTouchPoints || 0, plat: (N.userAgentData && N.userAgentData.platform) || N.platform || '',
      vendor: N.vendor || '', pdf: !!N.pdfViewerEnabled, cookies: !!N.cookieEnabled
    };
    var g = webglInfo(); s.wgl = clip((g.v || '') + ' / ' + (g.r || ''), 120);
    var auto = [];
    if (N.webdriver) auto.push('webdriver');
    if (W.callPhantom || W._phantom) auto.push('phantom');
    if (W.__nightmare) auto.push('nightmare');
    if (W.domAutomation || W.domAutomationController) auto.push('selenium');
    if (W.__playwright__binding__ || W.__pwInitScripts) auto.push('playwright');
    try { if (Object.keys(D).some(function (k) { return /^\$?cdc_|^\$wdc_/.test(k); })) auto.push('cdc'); } catch (e) { }
    if (/HeadlessChrome/.test(N.userAgent)) auto.push('headless_ua');
    if (!N.languages || !N.languages.length) auto.push('no_languages');
    if (W.outerWidth === 0 && W.outerHeight === 0) auto.push('zero_outer');
    s.auto = auto;
    return s;
  }
  function fingerprint() {
    if (fpPromise) return fpPromise;
    fpPromise = audioFp().then(function (audio) {
      var s = signals(), g = webglInfo();
      var parts = [canvasFp(), JSON.stringify(g), audio, fontsFp(), [s.sw, s.sh, s.cd, s.dpr].join('x'), s.tz,
        s.langs.join(','), s.hc, s.dm, s.touch, s.plat, s.vendor].join('|');
      fpValue = hash128(parts);
      return fpValue;
    }, function () {
      fpValue = hash128('fallback|' + N.userAgent + '|' + screen.width + 'x' + screen.height + '|' + tzName());
      return fpValue;
    });
    return fpPromise;
  }
  W.dsFingerprint = fingerprint;

  // Identity forms: fp (abuse prevention, runs before consent) and ts (render time) if the page left it empty.
  function fillForms() {
    var fps = D.querySelectorAll('input[name=fp]'), tss = D.querySelectorAll('input[name=ts]');
    for (var i = 0; i < tss.length; i++) if (!tss[i].value) tss[i].value = String(BOOT);
    if (!fps.length) return;
    fingerprint().then(function (fp) {
      var list = D.querySelectorAll('input[name=fp]');
      for (var j = 0; j < list.length; j++) if (!list[j].value) list[j].value = fp;
    });
  }
  // <<< shared with t.js

  if (D.readyState === 'loading') D.addEventListener('DOMContentLoaded', fillForms);
  else fillForms();
})();
