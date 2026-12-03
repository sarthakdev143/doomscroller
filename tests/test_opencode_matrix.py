"""scripts/opencode_matrix.py: one tiny prompt per (model, key) pair, printed by key index and never by key."""
from __future__ import annotations

import importlib.util
from pathlib import Path

from app.clipper import ai
from app.config import settings

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("opencode_matrix", ROOT / "scripts" / "opencode_matrix.py")
matrix = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(matrix)


def test_cells_say_ok_timeout_or_the_refusal():
    assert matrix.cell(("ok", "", False)) == "ok"
    assert matrix.cell(None) == "timeout or could not start"
    limit = '{"message":"Free usage limit reached. Connect a provider","status":429}'
    assert matrix.cell(("", limit, True)) == "429 Free usage limit reached. Connect a provider"
    assert matrix.cell(("", "boom\nHTTP 403 Forbidden", True)) == "HTTP 403 Forbidden"
    assert matrix.cell(("", "", True)) == "no reply"


def test_every_pair_is_tried_once_and_no_key_is_printed(monkeypatch, capsys):
    keys = ["oc_SECRET_one", "oc_SECRET_two"]
    monkeypatch.setenv("OPENCODE_API_KEY", ",".join(keys))
    monkeypatch.setattr(settings, "opencode_model", "opencode/a-free,opencode/b-free")
    monkeypatch.setattr(ai, "opencode_path", lambda: "opencode")
    monkeypatch.setattr(ai, "_command_prefix", lambda b: [b])
    tried = []

    def once(command, kwargs, key, timeout):
        tried.append((command[-1], key))
        return ("ok", "", False) if key == keys[0] else ("", f'{{"message":"bad {key}","status":403}}', True)

    monkeypatch.setattr(ai, "_opencode_once", once)
    assert matrix.main() == 0
    out = capsys.readouterr().out
    assert tried == [("opencode/a-free", keys[0]), ("opencode/a-free", keys[1]),
                     ("opencode/b-free", keys[0]), ("opencode/b-free", keys[1])]
    assert "opencode/a-free | key 1: ok" in out and "opencode/b-free | key 2: 403 bad [key]" in out
    assert not any(k in out for k in keys) and "2 of 4 pairs answered" in out
