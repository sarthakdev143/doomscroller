"""The strip's layout rule, shared by prep.py (system Python) and film.py (Blender's Python, which has no Pillow)."""
from __future__ import annotations

COLS = 8  # tiles per atlas row


def cells_from(cfg: dict) -> list[dict]:
    """The strip's tiles. Two rules, chosen by the config:

    * default (the NASA film): every sentence of film.json split into cells of about cell_seconds, so each sentence
      boundary falls in a gap between two tiles;
    * ``layout.tiles_per_piece`` (a source that talks fast, such as MrBeast's): the four cuts split the strip into
      pieces, and each piece gets exactly that many tiles, its gaps placed on the sentence ends that split it most
      evenly. The tile count per piece is then the approved film's, so the camera, the blades and the decks land
      exactly where they were choreographed. A piece with too few sentence ends gets a mid-sentence split (no
      hairline), as a long sentence does under the default rule.

    gap_after is "cut" where the pipeline cut, "sentence" at any other sentence end, else None."""
    tiles = (cfg.get("layout") or {}).get("tiles_per_piece")
    if tiles:
        return _cells_by_piece(cfg, [int(k) for k in tiles])
    edges = [0.0] + [b[0] for b in cfg["bounds"]] + [cfg["duration"]]
    cuts = {b[0] for b in cfg["bounds"] if b[1]}
    out: list[dict] = []
    for s in range(len(edges) - 1):
        a, b = edges[s], edges[s + 1]
        k = max(1, round((b - a) / cfg["cell_seconds"]))
        for j in range(k):
            lo, hi = a + (b - a) * j / k, a + (b - a) * (j + 1) / k
            clip = next((c for c, cl in enumerate(cfg["clips"])
                         if cl["start"] - 0.01 <= lo and hi <= cl["end"] + 0.01), -1)
            out.append({"i": len(out), "a": round(lo, 3), "b": round(hi, 3), "sentence": s, "clip": clip,
                        "gap_after": None})
        if s < len(edges) - 2:
            out[-1]["gap_after"] = "cut" if edges[s + 1] in cuts else "sentence"
    return out


def _even_pick(candidates: list[float], a: float, b: float, k: int) -> list[float]:
    """k - 1 of the candidate edges inside (a, b) that split it most evenly (least squared deviation of the cell
    lengths from (b - a) / k), by dynamic programming over the sorted candidates."""
    need = k - 1
    pts = sorted(c for c in candidates if a < c < b)
    if need <= 0 or not pts:
        return []
    if len(pts) <= need:
        return pts
    target = (b - a) / k
    inf = float("inf")
    n = len(pts)
    best = [[inf] * n for _ in range(need + 1)]   # best[j][i]: least cost with j edges chosen, the last pts[i]
    back = [[-1] * n for _ in range(need + 1)]
    for i in range(n):
        best[1][i] = (pts[i] - a - target) ** 2
    for j in range(2, need + 1):
        for i in range(n):
            for h in range(i):
                if best[j - 1][h] < inf:
                    cost = best[j - 1][h] + (pts[i] - pts[h] - target) ** 2
                    if cost < best[j][i]:
                        best[j][i], back[j][i] = cost, h
    end = min(range(n), key=lambda i: best[need][i] + (b - pts[i] - target) ** 2 if best[need][i] < inf else inf)
    chosen, j, i = [], need, end
    while j >= 1 and i >= 0:
        chosen.append(pts[i])
        i, j = back[j][i], j - 1
    return sorted(chosen)


def _cells_by_piece(cfg: dict, tiles: list[int]) -> list[dict]:
    bounds = [b[0] for b in cfg["bounds"]]
    edges = [0.0] + [b[0] for b in cfg["bounds"] if b[1]] + [cfg["duration"]]
    if len(edges) - 1 != len(tiles):
        raise ValueError(f"{len(edges) - 1} pieces between the cuts, but tiles_per_piece has {len(tiles)}")
    out: list[dict] = []
    for p, k in enumerate(tiles):
        a, b = edges[p], edges[p + 1]
        splits = [(x, "sentence") for x in _even_pick(bounds, a, b, k)]
        while len(splits) < k - 1:  # too few sentence ends: halve the longest cell mid-sentence
            marks = [a] + [x for x, _ in splits] + [b]
            widest = max(range(len(marks) - 1), key=lambda m: marks[m + 1] - marks[m])
            splits.append(((marks[widest] + marks[widest + 1]) / 2, None))
            splits.sort()
        marks = [a] + [x for x, _ in splits] + [b]
        kinds = [g for _, g in splits] + ["cut" if p < len(tiles) - 1 else None]
        for j in range(k):
            lo, hi = marks[j], marks[j + 1]
            clip = next((c for c, cl in enumerate(cfg["clips"])
                         if cl["start"] - 0.01 <= lo and hi <= cl["end"] + 0.01), -1)
            out.append({"i": len(out), "a": round(lo, 3), "b": round(hi, 3),
                        "sentence": sum(1 for x in bounds if x <= lo + 1e-6), "clip": clip, "gap_after": kinds[j]})
    return out
