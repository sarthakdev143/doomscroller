"""Bone rigs: a character is bones (each placed in its parent's space) plus parts drawn on bones in depth order.
A pose rotates, scales (squash and stretch) and shifts bones; ``ik`` bends a two-bone limb to reach a point."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import skia


@dataclass
class Bone:
    name: str
    parent: str | None
    x: float  # origin in the parent's space
    y: float
    angle: float = 0.0  # rest rotation, degrees, clockwise on screen (y points down)
    length: float = 0.0  # to its child, along local +y (limbs hang down at rest)


@dataclass
class Part:
    bone: str
    z: float
    draw: object  # draw(canvas, look) in the bone's space; ``look`` is the frame's face and prop state


@dataclass
class Pose:
    """Per bone: rotation (deg), scale (sx, sy) and offset added to the rest placement."""
    rot: dict = field(default_factory=dict)
    scale: dict = field(default_factory=dict)
    shift: dict = field(default_factory=dict)


class Rig:
    def __init__(self, bones: list[Bone]):
        self.bones = {b.name: b for b in bones}
        self.order = bones  # parents before children

    def matrices(self, root: skia.Matrix, pose: Pose) -> dict[str, skia.Matrix]:
        out = {}
        for b in self.order:
            m = skia.Matrix()  # a copy of the parent's (skia's Matrix has no copy constructor)
            m.preConcat(root if b.parent is None else out[b.parent])
            dx, dy = pose.shift.get(b.name, (0.0, 0.0))
            m.preTranslate(b.x + dx, b.y + dy)
            m.preRotate(b.angle + pose.rot.get(b.name, 0.0))
            sx, sy = pose.scale.get(b.name, (1.0, 1.0))
            m.preScale(sx, sy)
            out[b.name] = m
        return out

    def draw(self, canvas: skia.Canvas, parts: list[Part], mats: dict, look) -> None:
        for part in sorted(parts, key=lambda p: p.z(look) if callable(p.z) else p.z):
            canvas.save()
            canvas.concat(mats[part.bone])
            part.draw(canvas, look)
            canvas.restore()

    def ik(self, upper: str, lower: str, target_world: tuple, root: skia.Matrix, pose: Pose, bend: float = 1.0):
        """Set ``pose`` rotations of ``upper`` and ``lower`` so the end of ``lower`` reaches ``target_world``,
        the joint bending to the ``bend`` side (+1 or -1); a target out of reach straightens the limb towards it."""
        ub, lb = self.bones[upper], self.bones[lower]
        pose.rot[upper], pose.rot[lower] = 0.0, 0.0
        parent = self.matrices(root, pose)[ub.parent]
        inv = skia.Matrix()
        parent.invert(inv)
        tx, ty = inv.mapXY(*target_world)
        dx, dy = tx - ub.x, ty - ub.y
        a, b = ub.length, lb.length
        d = min(max(math.hypot(dx, dy), abs(a - b) + 1e-3), a + b - 1e-3)
        cos_j = (a * a + b * b - d * d) / (2 * a * b)
        joint = math.pi - math.acos(max(-1.0, min(1.0, cos_j)))  # how far the lower bone turns from straight
        cos_u = (a * a + d * d - b * b) / (2 * a * d)
        aim = math.atan2(dy, dx) - math.pi / 2  # a bone at rest points along +y
        up = aim - bend * math.acos(max(-1.0, min(1.0, cos_u)))
        pose.rot[upper] = math.degrees(up) - ub.angle
        pose.rot[lower] = math.degrees(bend * joint) - lb.angle
