// Scene 7, the way in, as D shows it. waitlist.js does the work (validation, the post, Turnstile, the messages); this
// only gives it D's states: the button says it is working, an error sits under the field in the one red, and joining
// turns the form into its confirmation in place (your place in line and your link), instead of leaving the page.
// The form opts in with data-waitlist-inline (templates/partials/waitlist_form.html), so every other page keeps its
// own thanks page.

export class Join {
  constructor(scene) {
    this.scene = scene;
    this.form = scene ? scene.querySelector("form[data-waitlist-inline]") : null;
    this.done = scene ? scene.querySelector("[data-d-joined]") : null;
    if (!this.form) return;
    this.email = this.form.elements.email;
    this.form.addEventListener("waitlist:state", (e) => this.state(e.detail || {}));
    this.form.addEventListener("waitlist:joined", (e) => this.joined(e.detail || {}));
    this.email?.addEventListener("input", () => this.form.classList.remove("is-error"));
    const copy = this.done?.querySelector("[data-d-ref-copy]");
    copy?.addEventListener("click", () => this.copy(copy));
  }

  /** Focus the field without scrolling (the cut has already put it on screen). */
  focus() {
    if (this.email && !this.form.hidden) {
      try {
        this.email.focus({ preventScroll: true });
      } catch (_) {
        this.email.focus();
      }
    }
  }

  state({ state }) {
    const f = this.form;
    f.classList.toggle("is-busy", state === "busy");
    f.classList.toggle("is-error", state === "error");
  }

  joined(d) {
    if (!this.done) return;
    const pos = Number(d.position);
    const posEl = this.done.querySelector("[data-d-pos]");
    if (posEl) {
      posEl.hidden = !(Number.isFinite(pos) && pos > 0);
      const n = posEl.querySelector("[data-d-pos-n]");
      if (n && !posEl.hidden) n.textContent = pos.toLocaleString();
    }
    const title = this.done.querySelector("[data-d-joined-title]");
    if (title && d.already) title.textContent = title.dataset.already || title.textContent;
    const ref = this.done.querySelector("[data-d-ref]");
    if (ref) {
      ref.hidden = !d.referral_url;
      const field = ref.querySelector("input");
      if (field) field.value = d.referral_url || "";
    }
    this.form.hidden = true;
    this.scene.querySelector(".d-join__consent")?.setAttribute("hidden", "");
    this.done.hidden = false;
    title?.focus({ preventScroll: true });
  }

  async copy(btn) {
    const field = this.done.querySelector("[data-d-ref] input");
    if (!field) return;
    let ok = false;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(field.value);
        ok = true;
      }
    } catch (_) {
      ok = false;
    }
    if (!ok) {
      field.select();
      try {
        ok = document.execCommand("copy");
      } catch (_) {
        ok = false;
      }
    }
    btn.classList.toggle("is-done", ok);
    const label = btn.querySelector("[data-d-copy-label]");
    if (label) label.textContent = ok ? "Copied" : "Selected";
    const status = this.done.querySelector("[data-d-join-status]");
    if (status) status.textContent = ok ? "Link copied" : "Link selected";
  }
}
