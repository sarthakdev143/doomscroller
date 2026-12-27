"""#257: the brand page's logo upload shows its busy state on the visible choose label, not the hidden Remove button.

The label is present with and without a logo, gets a spinner (.btn[aria-busy="true"] .spinner) and the disabled look
(.btn[aria-disabled="true"]), the hidden file input is disabled while the upload runs, and a busy guard rejects a
second in-flight upload. Remove keeps its own busy state; during an upload it is disabled too.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
JS = ROOT / "saas" / "web" / "static" / "js"
TEMPLATE = ROOT / "saas" / "web" / "templates" / "app" / "brand.html"
NODE = shutil.which("node")


def _upload_handler() -> str:
    js = (JS / "app-brand.js").read_text(encoding="utf-8")
    handler = js[js.index('$("[data-logo-input]").addEventListener("change"'):]
    return handler[:handler.index('$("[data-logo-delete]").addEventListener("click"')]


def test_logo_upload_busy_targets_the_visible_choose_label():
    handler = _upload_handler()
    assert 'busy($("[data-logo-choose]")' in handler
    assert 'busy($("[data-logo-delete]")' not in handler


def test_logo_upload_guards_against_a_second_upload_and_disables_the_picker():
    handler = _upload_handler()
    assert 'choose.getAttribute("aria-busy")' in handler
    assert "input.disabled = true" in handler and "input.disabled = false" in handler
    assert 'choose.setAttribute("aria-disabled", "true")' in handler
    assert 'choose.removeAttribute("aria-disabled")' in handler
    assert "remove.disabled = true" in handler and "remove.disabled = false" in handler
    assert "try {" in handler and "} finally {" in handler


def test_brand_template_gives_the_choose_label_a_spinner_and_text_span():
    html = TEMPLATE.read_text(encoding="utf-8")
    label = html[html.index('data-track="brand-logo-choose"'):]
    label = label[:label.index("</label>")]
    assert "data-logo-choose" in label
    assert 'class="spinner" aria-hidden="true"' in label
    assert "data-logo-choose-text" in label and "Upload a logo" in label
    js = (JS / "app-brand.js").read_text(encoding="utf-8")
    assert '$("[data-logo-choose-text]").textContent = "Replace the logo"' in js
    assert '$("[data-logo-choose-text]").textContent = "Upload a logo"' in js
    # Remove still uses its own visible button for its busy state
    remove = js[js.index('$("[data-logo-delete]").addEventListener("click"'):]
    assert "busy(e.currentTarget" in remove


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_brand_script_parses(tmp_path):
    target = tmp_path / "app-brand.mjs"
    target.write_text((JS / "app-brand.js").read_text(encoding="utf-8"), encoding="utf-8")
    r = subprocess.run([NODE, "--check", str(target)], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                       timeout=60)
    assert r.returncode == 0, r.stderr
