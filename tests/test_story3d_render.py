import importlib.util
from pathlib import Path

from app import balance

spec = importlib.util.spec_from_file_location("story3d_render", Path("scripts/story3d_render.py"))
story3d_render = importlib.util.module_from_spec(spec)
spec.loader.exec_module(story3d_render)


def test_the_cheapest_gpu_per_short_under_its_daily_cap_is_chosen(monkeypatch):
    monkeypatch.setattr(balance, "_state", {})
    monkeypatch.setattr(balance, "_path", lambda: "")
    assert story3d_render.choose(urgent=False) == "kaggle-t4"
    assert story3d_render.choose(urgent=True) == "colab-l4"  # Kaggle's queue is skipped when it can't wait
    balance.record("render-gpu:kaggle-t4", "kaggle-t4", units=240)
    assert story3d_render.choose(urgent=False) == "colab-l4"
    balance.record("render-gpu:colab-l4", "colab-l4", units=25)
    assert story3d_render.choose(urgent=False) == "colab-t4"
    balance.record("render-gpu:colab-t4", "colab-t4", units=75)
    assert story3d_render.choose(urgent=False) is None
