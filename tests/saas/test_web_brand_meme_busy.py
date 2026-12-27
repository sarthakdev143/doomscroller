"""#267: the brand page's meme uploads use the same busy/disabled guard as the logo upload.

The visible choose label gets a spinner and aria-busy, the hidden input and label are disabled while the files
upload, a second upload (picker or drop) is refused before it can clear the shared error/progress, and the
controls are restored in finally.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
JS = ROOT / "saas" / "web" / "static" / "js"
TEMPLATE = ROOT / "saas" / "web" / "templates" / "app" / "brand.html"


def _add_memes() -> str:
    js = (JS / "app-brand.js").read_text(encoding="utf-8")
    start = js.index("async function addMemes(files)")
    return js[start:js.index('$("[data-meme-input]").addEventListener("change"')]


def test_meme_upload_uses_the_choose_label_busy_state():
    block = _add_memes()
    assert 'busy($("[data-meme-choose]")' in block
    assert 'choose.getAttribute("aria-busy")' in block
    assert "input.disabled = true" in block and "input.disabled = false" in block
    assert 'choose.setAttribute("aria-disabled", "true")' in block
    assert 'choose.removeAttribute("aria-disabled")' in block
    assert "try {" in block and "} finally {" in block


def test_meme_upload_guard_runs_before_clearing_the_shared_error():
    block = _add_memes()
    assert block.index('choose.getAttribute("aria-busy")') < block.index('out.textContent = ""')
    assert block.index('out.textContent = ""') < block.index("await busy(")


def test_meme_choose_label_has_the_spinner_and_text_hooks():
    html = TEMPLATE.read_text(encoding="utf-8")
    label = html[html.index('data-track="brand-meme-choose"'):]
    label = label[:label.index("</label>")]
    assert "data-meme-choose" in label
    assert 'class="spinner" aria-hidden="true"' in label
    assert "data-meme-choose-text" in label and "Add memes" in label
