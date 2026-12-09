"""Motion: easing curves, keyframe tracks, damped springs for secondary motion, smooth noise for idle life."""
from __future__ import annotations

import math


def clamp(u: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return lo if u < lo else hi if u > hi else u


def ease_in_out(u: float) -> float:
    u = clamp(u)
    return 4 * u ** 3 if u < 0.5 else 1 - (-2 * u + 2) ** 3 / 2


def ease_out(u: float) -> float:
    return 1 - (1 - clamp(u)) ** 3


def ease_in(u: float) -> float:
    return clamp(u) ** 3


def back_out(u: float, s: float = 1.7) -> float:
    """Ease out past the target and settle back: overshoot."""
    u = clamp(u) - 1
    return 1 + (s + 1) * u ** 3 + s * u ** 2


def back_in(u: float, s: float = 1.7) -> float:
    """Pull back first, then go: anticipation."""
    u = clamp(u)
    return (s + 1) * u ** 3 - s * u ** 2


def linear(u: float) -> float:
    return clamp(u)


EASES = {"inout": ease_in_out, "out": ease_out, "in": ease_in, "back": back_out, "anticipate": back_in,
         "linear": linear}


class Track:
    """A value over time from keys (time, value, ease into this key); values are numbers or tuples of numbers.
    Before the first key it holds the first value, after the last the last."""

    def __init__(self, *keys):
        self.keys = sorted(keys, key=lambda k: k[0])

    def __call__(self, t: float):
        keys = self.keys
        if t <= keys[0][0]:
            return keys[0][1]
        for (t0, a, *_), (t1, b, *e) in zip(keys, keys[1:]):
            if t <= t1:
                u = EASES[e[0] if e else "inout"]((t - t0) / max(t1 - t0, 1e-9))
                if isinstance(a, tuple):
                    return tuple(x + (y - x) * u for x, y in zip(a, b))
                return a + (b - a) * u
        return keys[-1][1]


def spring(target, t_end: float, fps: int = 24, stiffness: float = 180.0, damping: float = 12.0) -> list[float]:
    """A damped spring following ``target(t)`` sampled at ``fps`` up to ``t_end``: -> the follower per frame. The
    lag and wobble behind a moving target is the secondary motion of a hat brim, a rod tip or a tuft of hair."""
    x, v, out, dt = target(0.0), 0.0, [], 1.0 / fps
    for i in range(int(t_end * fps) + 2):
        for _ in range(4):  # four sub-steps a frame keep a stiff spring stable
            a = stiffness * (target(i * dt) - x) - damping * v
            v += a * dt / 4
            x += v * dt / 4
        out.append(x)
    return out


def noise(t: float, seed: int = 0, freq: float = 1.0) -> float:
    """Smooth pseudo-random wobble in about -1..1 (a few incommensurate sines): breathing, sway, flicker."""
    s = seed * 12.9898
    return (math.sin(t * freq * 1.0 + s) * 0.55 + math.sin(t * freq * 2.31 + s * 1.7) * 0.3
            + math.sin(t * freq * 5.17 + s * 2.3) * 0.15)


def pulse(t: float, start: float, attack: float, release: float) -> float:
    """0 before ``start``, rising to 1 over ``attack`` s, falling back to 0 over ``release`` s."""
    if t < start:
        return 0.0
    if t < start + attack:
        return ease_out((t - start) / attack)
    return 1 - ease_in_out((t - start - attack) / release)
