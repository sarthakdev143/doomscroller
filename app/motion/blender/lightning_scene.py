"""One hand-animated scene, built to a finished standard before any full film: Roy Sullivan fishing, struck by
lightning on the word "lightning", his hat flying off, his hair catching fire, a comic reaction.
``blender -b -P lightning_scene.py -- job.json`` (scripts/colab/lightning_job.py; app.motion.lightning_mix plans the
word times and finishes the sound and captions).

The look is the story3d whale sample's MPFB person, restyled cartoon: flat colours, a slightly big head.
Every action is keyed by hand, frame by frame, from smooth control curves timed to the narration's words: a
two-bone solver places the arms on the rod and the legs on planted feet (no foot sliding, no mocap that does not
fit), the spine and head bend about world axes, the upper body squashes and stretches on the hit. Three shots
(wide, medium, close) with a camera that always drifts; each shot renders its own frame range into
<frames>/NNNNN.png. Writes <frames>/scene.json: the head's place on screen per frame, for captions that never cover
the face.
"""
import json
import math
import os
import random
import sys

import bpy
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Matrix, Quaternion, Vector

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import people  # noqa: E402
import places  # noqa: E402

JOB = json.load(open(sys.argv[sys.argv.index("--") + 1], encoding="utf-8"))
FPS = 24
T = JOB["times"]  # word times (s): lightning, hit, hair, fire_end, end
T["out"] = T["end"] - 1.15  # the flames go out, the arms drop: a deadpan beat to end on
N = round(T["end"] * FPS)
SHOTS = [("wide", 0, round(T["cut1"] * FPS)), ("medium", round(T["cut1"] * FPS), round(T["cut2"] * FPS)),
         ("close", round(T["cut2"] * FPS), N)]


# ------------------------------------------------------------------ curves

def smooth(u):
    u = min(1.0, max(0.0, u))
    return u * u * (3 - 2 * u)


def keyed(t, keys):
    """A value from (time, value) keys, eased between them (values may be numbers or Vectors)."""
    if t <= keys[0][0]:
        return keys[0][1]
    for (t0, a), (t1, b) in zip(keys, keys[1:]):
        if t <= t1:
            u = smooth((t - t0) / max(t1 - t0, 1e-6))
            return a + (b - a) * u
    return keys[-1][1]


def wiggle(t, freq, seed):
    """A smooth pseudo-random wobble in -1..1 (sum of sines): life in every hold."""
    r = random.Random(seed)
    return sum(math.sin(t * freq * f + r.uniform(0, 6.28)) * a for f, a in ((1, 0.6), (2.3, 0.3), (5.1, 0.1)))


# ------------------------------------------------------------------ set

def setup_render():
    sc = bpy.context.scene
    sc.render.resolution_x, sc.render.resolution_y = JOB["size"]
    sc.render.fps = FPS
    sc.render.image_settings.file_format = "PNG"
    sc.render.engine = "CYCLES"
    sc.view_settings.view_transform = "AgX"
    sc.view_settings.look = "AgX - Punchy"
    sc.view_settings.exposure = 0.3
    sc.render.use_motion_blur = True
    sc.render.motion_blur_shutter = 0.4
    prefs = bpy.context.preferences.addons["cycles"].preferences
    for kind in ("OPTIX", "CUDA"):
        try:
            prefs.compute_device_type = kind
            prefs.get_devices()
            if any(d.type == kind for d in prefs.devices):
                break
        except TypeError:
            continue
    for d in prefs.devices:
        d.use = d.type != "CPU"
    sc.cycles.device = "GPU"
    sc.cycles.samples = JOB["samples"]
    sc.cycles.use_denoising = True
    sc.cycles.denoiser = "OPENIMAGEDENOISE"
    sc.cycles.denoising_use_gpu = True
    sc.cycles.max_bounces = 4
    sc.cycles.transparent_max_bounces = 8
    sc.render.use_persistent_data = True


def build_set():
    """A lakeshore under a storm: grass bank, a dark lake with moving ripples, shoreline rocks and reeds, fir and
    broadleaf trees behind, a moody overcast sky, a cool sun and a warm fill."""
    places.A.update(JOB["assets"])
    w = bpy.data.worlds.new("storm")
    bpy.context.scene.world = w
    w.use_nodes = True
    nt = w.node_tree
    bg = nt.nodes["Background"]
    bg.inputs["Strength"].default_value = 0.8
    if os.path.isfile(JOB.get("sky", "")):
        env = nt.nodes.new("ShaderNodeTexEnvironment")
        env.image = bpy.data.images.load(JOB["sky"])
        mix = nt.nodes.new("ShaderNodeMix")
        mix.data_type, mix.blend_type = "RGBA", "MULTIPLY"
        mix.inputs["Factor"].default_value = 1.0
        mix.inputs[7].default_value = (0.62, 0.68, 0.8, 1)  # a cooler, stormier sky
        nt.links.new(env.outputs["Color"], mix.inputs[6])
        nt.links.new(mix.outputs[2], bg.inputs["Color"])
    ground = places.plane(200, 0, places.pbr("Grass004", 2.0, (0.2, 0.36, 0.12), tint=(0.85, 0.95, 0.75)), cuts=80,
                          name="bank")
    places.displace(ground, 0.12, 6.0)
    for v in ground.data.vertices:  # the bank slopes down into the lake beyond x = 1.8
        if v.co.x > 1.8:
            v.co.z -= min(0.9, (v.co.x - 1.8) * 0.5)
    water = places.mat("lake", (0.03, 0.09, 0.11), 0.06)
    wn = water.node_tree
    wave = wn.nodes.new("ShaderNodeTexNoise")
    wave.inputs["Scale"].default_value = 3.0
    wave.inputs["Detail"].default_value = 4
    wave.noise_dimensions = "4D"
    bump = wn.nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = 0.08
    wn.links.new(wave.outputs["Fac"], bump.inputs["Height"])
    wn.links.new(bump.outputs["Normal"], wn.nodes["Principled BSDF"].inputs["Normal"])
    wave.inputs["W"].default_value = 0.0
    wave.inputs["W"].keyframe_insert("default_value", frame=0)
    wave.inputs["W"].default_value = 1.2
    wave.inputs["W"].keyframe_insert("default_value", frame=N)
    lake = places.plane(400, -0.25, water, name="lake")
    lake.location.x = 202.2
    rr = places.rng(3)
    for k in range(10):  # small stones along the waterline (coast_rocks_* are cliffs metres high: they buried him)
        places.prop(("sand_rocks_small_01", "rock_moss_set_01")[k % 2],
                    (2.0 + rr() * 0.6, -6 + k * 1.6 + rr(), -0.1), rr() * 360, 0.35 + rr() * 0.3)
    for k in range(14):
        x, y = 1.4 + rr() * 1.2, -7 + k * 1.1 + rr() * 0.6
        if not -4.5 < y < 1.5:  # none between the close cameras and him
            places.prop("fern_02", (x, y, -0.02), rr() * 360, 0.8 + rr() * 0.6)
    # the cameras look along the shore (+Y) and back up the bank (-X): the woods stand there, the far shore beyond
    places.scatter(["fir_tree_01", "island_tree_01", "island_tree_02", "pine_tree_01"], 34, ((-26, -3.5), (3, 40)), 11,
                   scale=(0.9, 1.4))
    places.scatter(["shrub_01", "shrub_02", "fern_02"], 24, ((-8, 1.2), (2, 16)), 13, scale=(0.8, 1.4))
    places.scatter(["fir_tree_01", "pine_tree_01"], 40, ((24, 40), (-20, 70)), 12, z=-0.6, scale=(1.2, 2.0))
    if JOB.get("preview"):  # full trees need ~10 GB in Cycles: a preview on a 12 GB T4 machine draws them lighter
        for coll in bpy.data.collections:
            for o in coll.objects if "tree" in coll.name else ():
                if o.type == "MESH" and len(o.data.polygons) > 60000:
                    o.modifiers.new("preview", "DECIMATE").ratio = 60000 / len(o.data.polygons)
    sun = places.sun((-35, 15, -60), 1.6, (0.8, 0.86, 1.0), 4.0)
    places.area((-3, -4, 4), (60, 0, -40), 380, 4, (1.0, 0.86, 0.7))
    return sun, bg


# ------------------------------------------------------------------ Roy

def bounds(objs):
    dg = bpy.context.evaluated_depsgraph_get()
    pts = [ob.evaluated_get(dg).matrix_world @ Vector(c) for ob in objs if ob.type == "MESH"
           for c in ob.evaluated_get(dg).bound_box]
    return (Vector([min(p[i] for p in pts) for i in range(3)]), Vector([max(p[i] for p in pts) for i in range(3)]))


def flat(name, color, rough=0.55, sss=0.0):
    m = places.mat(name, color, rough)
    p = m.node_tree.nodes["Principled BSDF"]
    if sss:
        p.inputs["Subsurface Weight"].default_value = sss
        p.inputs["Subsurface Radius"].default_value = (0.9, 0.4, 0.25)
    return m


def build_roy():
    preset = "man_formal"
    path = os.path.join(JOB["people_cache"], f"{preset}.blend")
    if not os.path.isfile(path):
        before = set(bpy.data.objects)
        people.enable(JOB["assets"])
        people.build(preset, JOB["assets"], path, FPS)
        for o in [o for o in bpy.data.objects if o not in before]:  # only the build's: the set stays
            bpy.data.objects.remove(o, do_unlink=True)
    root, _ = people.append(preset, path)
    objs = list(root.children_recursive)
    bpy.context.view_layer.update()
    lo, hi = bounds(objs)
    s = 1.78 / (hi.z - lo.z)
    root.scale = (s, s, s)
    root.location.z = -lo.z * s  # his soles on the grass
    root.rotation_euler = (0, 0, math.radians(90))  # MPFB faces -Y; Roy faces the lake (+X)
    arm = next(o for o in objs if o.type == "ARMATURE")
    arm.animation_data_clear()
    # The whale sample's look: smooth flat colours, no photographic textures; a ranger's khaki
    looks = {"suit": flat("khaki", (0.36, 0.3, 0.15), 0.7), "shoe": flat("boots", (0.12, 0.07, 0.04), 0.5),
             "hair": flat("hair", (0.16, 0.11, 0.08), 0.6), "brow": flat("brows", (0.14, 0.09, 0.06), 0.7)}
    skin = flat("skin", (0.78, 0.48, 0.34), 0.5, 0.2)
    words = {"suit": ("suit",), "shoe": ("shoe",), "hair": ("hair", "short", "bob", "bun", "ponytail"),
             "brow": ("brow",)}
    for o in objs:
        if o.type != "MESH":
            continue
        n = o.name.lower()
        print(f"@@mesh {o.name}: {[m.name for m in o.data.materials if m]}", flush=True)
        kind = next((k for k, ws in words.items() if any(w in n for w in ws)), None)
        if not kind and any(w in n for w in ("eye", "lash", "teeth", "tongue")):
            continue
        if kind or o.parent and o.parent.type == "ARMATURE":
            o.data.materials.clear()
            o.data.materials.append(looks[kind] if kind else skin)
    bpy.context.view_layer.update()
    return root, arm, objs


def build_hat():
    """A ranger's campaign hat: a wide flat brim and a pinched crown, in a dark felt brown."""
    felt = flat("felt", (0.3, 0.22, 0.12), 0.8)
    band = flat("band", (0.08, 0.06, 0.04), 0.6)
    bpy.ops.mesh.primitive_cylinder_add(vertices=48, radius=0.21, depth=0.012, location=(0, 0, 0))
    brim = places.add(bpy.context.object, felt)
    bpy.ops.mesh.primitive_cone_add(vertices=4, radius1=0.12, radius2=0.03, depth=0.13, location=(0, 0, 0.07))
    crown = places.add(bpy.context.object, felt)
    crown.rotation_euler.z = math.radians(45)
    bpy.ops.mesh.primitive_cylinder_add(vertices=32, radius=0.118, depth=0.025, location=(0, 0, 0.018))
    ring = places.add(bpy.context.object, band)
    hat = bpy.data.objects.new("hat", None)
    bpy.context.scene.collection.objects.link(hat)
    for p in (brim, crown, ring):
        p.parent = hat
        bpy.ops.object.select_all(action="DESELECT")
        p.select_set(True)
        bpy.context.view_layer.objects.active = p
        bpy.ops.object.shade_smooth()
    return hat


def build_rod():
    """A fishing rod (cork handle, reel, a tapering blank) along its local +Z, butt at the origin; the line is a
    separate thin cylinder stretched from the tip to the bobber each frame."""
    cork = flat("cork", (0.55, 0.4, 0.25), 0.8)
    blank = flat("blank", (0.12, 0.13, 0.15), 0.3)
    rod = bpy.data.objects.new("rod", None)
    bpy.context.scene.collection.objects.link(rod)
    parts = []
    bpy.ops.mesh.primitive_cylinder_add(vertices=16, radius=0.016, depth=0.38, location=(0, 0, 0.19))
    parts.append(places.add(bpy.context.object, cork))
    bpy.ops.mesh.primitive_cone_add(vertices=12, radius1=0.009, radius2=0.002, depth=2.1, location=(0, 0, 0.38 + 1.05))
    parts.append(places.add(bpy.context.object, blank))
    bpy.ops.mesh.primitive_cylinder_add(vertices=16, radius=0.035, depth=0.04, location=(0.035, 0, 0.3),
                                        rotation=(0, math.radians(90), 0))
    parts.append(places.add(bpy.context.object, flat("reel", (0.5, 0.52, 0.55), 0.3)))
    for p in parts:
        p.parent = rod
    bpy.ops.mesh.primitive_cylinder_add(vertices=6, radius=0.0012, depth=1.0, location=(0, 0, 0.5))
    line = places.add(bpy.context.object, flat("line", (0.9, 0.9, 0.85), 0.4))
    line.name = "line"
    line.data.transform(Matrix.Translation((0, 0, 0.5)))  # its origin at one end, length 1 along +Z
    line.location = (0, 0, 0)
    bpy.ops.mesh.primitive_uv_sphere_add(radius=0.03, location=(0, 0, 0))
    bobber = places.add(bpy.context.object, flat("bobber", (0.9, 0.12, 0.08), 0.3))
    return rod, line, bobber


def build_fx():
    """The bolt (a jagged glowing tube with two branches), the flames for his hair, and the strike's light."""
    glow = places.mat("bolt", (0.8, 0.9, 1.0), 0.5, emit=(0.75, 0.85, 1.0), strength=60.0)
    # pure light, no lit base colour (it read as a pale paper crown); deep orange so AgX keeps the hue
    flame_mat = places.mat("flame", (0, 0, 0), 0.5, emit=(1.0, 0.22, 0.01), strength=9.0)
    core = places.mat("flame_core", (0, 0, 0), 0.5, emit=(1.0, 0.5, 0.06), strength=12.0)
    flames = []
    for k in range(9):
        bpy.ops.mesh.primitive_cone_add(vertices=10, radius1=0.024, radius2=0.0, depth=0.1, location=(0, 0, 0))
        f = places.add(bpy.context.object, flame_mat if k % 2 else core)
        places.displace(f, 0.01, 0.05)
        flames.append(f)
    bpy.ops.object.light_add(type="POINT", location=(0, 0, 0))
    fire_light = bpy.context.object
    fire_light.data.color, fire_light.data.shadow_soft_size = (1.0, 0.55, 0.2), 0.1
    bpy.ops.object.light_add(type="AREA", location=(0, 0, 9))
    flash = bpy.context.object
    flash.data.size, flash.data.color = 12, (0.72, 0.8, 1.0)
    return glow, flames, fire_light, flash


def bolt_mesh(top, bottom, glow, seed):
    """A jagged lightning bolt from ``top`` to ``bottom`` (world), a curve with a round bevel, two side branches."""
    r = random.Random(seed)
    cu = bpy.data.curves.new("bolt", "CURVE")
    cu.dimensions, cu.bevel_depth, cu.bevel_resolution = "3D", 0.035, 2
    pts = [top + (bottom - top) * (k / 14) + Vector((r.uniform(-0.45, 0.45), r.uniform(-0.3, 0.3), 0)) * (k not in (0, 14))
           for k in range(15)]
    for chain in [pts, [pts[5], pts[5] + Vector((0.9, 0.3, -1.2)), pts[5] + Vector((1.4, 0.2, -2.0))],
                  [pts[9], pts[9] + Vector((-0.7, -0.2, -0.9))]]:
        sp = cu.splines.new("POLY")
        sp.points.add(len(chain) - 1)
        for p, c in zip(sp.points, chain):
            p.co = (*c, 1)
    ob = bpy.data.objects.new("bolt", cu)
    ob.data.materials.append(glow)
    bpy.context.scene.collection.objects.link(ob)
    return ob


# ------------------------------------------------------------------ the two-bone solver and the body

class Body:
    """Roy's skeleton posed by hand each frame: armature-space pose matrices computed here, written as each bone's
    local rotation (no depsgraph round trips)."""

    def __init__(self, arm):
        self.arm = arm
        self.rest = {b.name: b.matrix_local.copy() for b in arm.data.bones}
        names = set(self.rest)
        need = ["Hips", "Head", "LeftArm", "LeftForeArm", "LeftHand", "RightArm", "RightForeArm", "RightHand",
                "LeftUpLeg", "LeftLeg", "LeftFoot", "RightUpLeg", "RightLeg", "RightFoot"]
        missing = [n for n in need if n not in names]
        if missing:
            raise RuntimeError(f"the rig lacks {missing}; it has {sorted(names)[:60]}")
        self.spine = self._path("Hips", "Head")[1:]  # every bone from above the hips up to the head
        for pb in arm.pose.bones:
            pb.rotation_mode = "QUATERNION"
        self.pose = {}
        self.length = {b.name: b.length for b in arm.data.bones}
        self.up = Vector((0, 0, 1))

    def _path(self, a, b):
        bone, chain = self.arm.data.bones[b], []
        while bone and bone.name != a:
            chain.append(bone.name)
            bone = bone.parent
        return [a] + chain[::-1]

    def base(self, name):
        b = self.arm.data.bones[name]
        if b.parent is None:
            return self.rest[name].copy()
        parent = self.pose.get(b.parent.name) or self.base(b.parent.name)
        return parent @ (self.rest[b.parent.name].inverted() @ self.rest[name])

    def set(self, name, q, frame):
        self.pose[name] = self.base(name) @ q.to_matrix().to_4x4()
        pb = self.arm.pose.bones[name]
        pb.rotation_quaternion = q
        pb.keyframe_insert("rotation_quaternion", frame=frame)

    def turn(self, name, axis, angle, frame, extra=None):
        """Rotate a bone by ``angle`` about the armature-space ``axis`` (relative to its rest)."""
        b = self.base(name)
        local = (b.to_3x3().inverted() @ axis).normalized()
        q = Quaternion(local, angle)
        self.set(name, q if extra is None else q @ extra, frame)

    def aim(self, name, direction, frame):
        """Point a bone along ``direction`` (armature space)."""
        b = self.base(name)
        local = (b.to_3x3().inverted() @ direction).normalized()
        self.set(name, Vector((0, 1, 0)).rotation_difference(local), frame)

    def head_of(self, name):
        return (self.pose.get(name) or self.base(name)).translation

    def tail_of(self, name):
        return (self.pose.get(name) or self.base(name)) @ Vector((0, self.length[name], 0))

    def two_bone(self, upper, lower, end, target, pole, frame):
        """Place ``upper`` and ``lower`` so ``end``'s head reaches ``target`` (armature space), the joint bending
        towards ``pole``; a target out of reach straightens the limb towards it."""
        s = self.head_of(upper)
        a, b = self.length[upper], self.length[lower]
        d = target - s
        dist = min(max(d.length, abs(a - b) + 1e-4), a + b - 1e-4)
        u = d.normalized()
        side = (pole - s)
        side = (side - u * side.dot(u)).normalized()
        cos_a = (a * a + dist * dist - b * b) / (2 * a * dist)
        joint = s + u * (a * cos_a) + side * (a * math.sqrt(max(0.0, 1 - cos_a * cos_a)))
        self.aim(upper, joint - s, frame)
        self.aim(lower, s + u * dist - joint, frame)


def main():
    for o in list(bpy.data.objects):  # the factory startup's cube, light and camera
        bpy.data.objects.remove(o, do_unlink=True)
    setup_render()
    sun, bg = build_set()
    root, arm, objs = build_roy()
    hat = build_hat()
    rod, line, bobber = build_rod()
    glow, flames, fire_light, flash = build_fx()
    body = Body(arm)
    aw = arm.matrix_world  # armature space -> world (Roy does not move)
    to_arm = aw.inverted()
    rest = body.rest
    feet = {s: rest[f"{s}Foot"].translation.copy() for s in ("Left", "Right")}
    hips0 = rest["Hips"].translation.copy()
    height = rest["Head"].translation.z - min(f.z for f in feet.values())
    fwd = Vector((0, -1, 0))  # armature space: Roy's front
    side = Vector((1, 0, 0))  # his left
    sx = Vector((1, 0, 0))
    print(f"@@rig {len(rest)} bones, height {height:.2f} rig units, spine {body.spine}", flush=True)

    tL, tHair = T["lightning"], T["hair"]
    head_track = {}
    bolt = bolt_mesh(aw @ (rest["Head"].translation + Vector((0, 0, height * 0.12))) + Vector((-4, 2, 14)),
                     aw @ (rest["Head"].translation + Vector((0, 0, height * 0.12))), glow, 5)
    for f in range(-2, N + 3):
        t = f / FPS
        body.pose.clear()
        hit = t - tL
        # ---- the body's big moves: a crouch to cast, the jolt, the dazed sway, the comic hop
        crouch = keyed(t, [(0, 0.0), (0.25, 0.04), (0.55, 0.0), (tL - 0.05, 0.0), (tL + 0.02, -0.05), (tL + 0.2, 0.06),
                           (tL + 0.45, 0.0)]) * height
        # a frantic knee bounce while he slaps (down, so the feet stay planted), eased in and out
        hop = -0.035 * height * abs(math.sin((t - tHair) * 9)) * smooth((t - tHair) / 0.3) * (1 - smooth((t - T["out"]) / 0.3))
        sway = wiggle(t, 1.3, 1) * 0.012 * height
        hip = hips0 + Vector((0, 0, -crouch + hop)) + side * sway
        pb = arm.pose.bones["Hips"]
        pb.location = (body.rest["Hips"].to_3x3().inverted() @ (hip - hips0))
        pb.keyframe_insert("location", frame=f)
        body.pose["Hips"] = Matrix.Translation(hip - hips0) @ rest["Hips"]
        # ---- spine: lean into the cast, arch back on the hit, a dazed wobble, a look up at the flames
        lean = keyed(t, [(0, 0.05), (0.3, -0.18), (0.6, 0.22), (1.0, 0.08), (tL, 0.08), (tL + 0.06, -0.35),
                         (tL + 0.3, 0.12), (tL + 0.7, 0.04), (tHair, 0.04), (tHair + 0.3, -0.12), (T["end"], -0.08)])
        lean += wiggle(t, 2.0, 2) * 0.03 + (0.06 * math.sin(hit * 55) * math.exp(-hit * 3) if 0 < hit < 1.2 else 0)
        twist = keyed(t, [(0, 0.0), (0.3, 0.25), (0.65, -0.12), (1.0, 0.0), (T["end"], 0.0)]) + wiggle(t, 0.9, 3) * 0.04
        per = len(body.spine) - 1
        for name in body.spine[:-1]:
            body.turn(name, sx, lean / per, f, Quaternion((0, 1, 0), twist / per))
        look = keyed(t, [(0, 0.0), (tL, 0.0), (tL + 0.08, -0.4), (tL + 0.4, 0.1), (tHair, 0.05), (tHair + 0.25, -0.45),
                         (T["fire_end"] + 0.4, -0.3), (T["out"], -0.3), (T["out"] + 0.35, 0.05), (T["end"], 0.02)])
        tilt = keyed(t, [(0, 0.0), (T["fire_end"], 0.0), (T["fire_end"] + 0.3, 0.25), (T["out"], -0.15),
                         (T["out"] + 0.35, 0.0)])
        body.turn("Head", sx, look + wiggle(t, 1.7, 4) * 0.04, f, Quaternion((0, 1, 0), tilt))
        # ---- the rod: held two-handed in front, swung back and whipped forward to cast, dropped on the hit
        grip = body.head_of("Hips") + fwd * height * 0.25 + Vector((0, 0, height * 0.12)) - side * height * 0.06
        pitch = keyed(t, [(0, 0.9), (0.2, 0.75), (0.5, -0.35), (0.72, 1.25), (0.95, 0.95), (tL, 0.95)])
        pitch += wiggle(t, 1.1, 5) * 0.04
        rod_dir = (fwd * math.sin(pitch) + Vector((0, 0, 1)) * math.cos(pitch)).normalized()
        if hit < 0:
            rod_w = aw @ grip
            dir_w = (aw.to_3x3() @ rod_dir).normalized()
        else:  # flung from his hands: it spins up and away, then lies on the grass
            u = min(hit / 0.9, 1.0)
            g = aw @ grip
            rod_w = g + Vector((0.4 * u, -0.6 * u, 1.0 * u - (g.z + 1.0 - 0.05) * u * u))
            spin = min(hit, 0.9) * 7
            spun = Vector((math.sin(spin) * 0.7, -0.5, math.cos(spin)))
            dir_w = spun.normalized().lerp(Vector((0.6, -0.8, 0.02)).normalized(), smooth(u) ** 2).normalized()
        rod.location = rod_w - dir_w * 0.25
        rod.rotation_mode = "QUATERNION"
        rod.rotation_quaternion = Vector((0, 0, 1)).rotation_difference(dir_w)
        rod.keyframe_insert("location", frame=f)
        rod.keyframe_insert("rotation_quaternion", frame=f)
        tip = rod.location + dir_w * 2.48
        land = Vector((4.2, 0.0, -0.24))
        cast = smooth((t - 0.7) / 0.45)
        bob = land + Vector((0, 0, 0.02 * math.sin(t * 5)))
        hook = tip.lerp(bob, cast) if t < 1.15 else bob
        if hit > 0:
            hook = hook.lerp(tip, min(hit / 0.5, 1.0))
        bobber.location = hook
        bobber.keyframe_insert("location", frame=f)
        span = hook - tip
        line.location = tip
        line.rotation_mode = "QUATERNION"
        line.rotation_quaternion = Vector((0, 0, 1)).rotation_difference(span.normalized() if span.length > 1e-4 else Vector((0, 0, -1)))
        line.scale = (1, 1, max(span.length, 0.01))
        for path in ("location", "rotation_quaternion", "scale"):
            line.keyframe_insert(path, frame=f)
        # ---- the hands: on the rod, then flung up on the hit, then slapping at the flames
        r_grip = to_arm @ (rod.location + dir_w * 0.28) if hit < 0 else None
        l_grip = to_arm @ (rod.location + dir_w * 0.05) if hit < 0 else None
        shoulder_r, shoulder_l = body.head_of("RightArm"), body.head_of("LeftArm")
        up_r = shoulder_r + Vector((0, 0, height * 0.22)) - side * height * 0.12 + fwd * height * 0.03
        up_l = shoulder_l + Vector((0, 0, height * 0.22)) + side * height * 0.12 + fwd * height * 0.03
        pat = body.head_of("Head") + Vector((0, 0, height * 0.08))
        flail = math.sin((t - tHair) * 14)
        if hit < 0:
            rt, lt = r_grip, l_grip
        else:  # flung up stiff and trembling, then slapping at the flames, then a deadpan drop of the arms
            k = smooth(hit / 0.12)
            buzz = Vector((0, 0, math.sin(hit * 60) * 0.025 * height * (0.4 + 0.6 * math.exp(-hit * 2))))
            g0 = to_arm @ (aw @ grip)
            rt, lt = g0.lerp(up_r, k) + buzz, g0.lerp(up_l, k) - buzz
            slap = smooth((t - tHair - 0.05) / 0.2)
            if slap > 0:  # out of phase, both hands
                pr = pat - side * height * (0.07 + 0.03 * flail) + fwd * height * 0.03 + Vector((0, 0, height * 0.05 * max(0, flail)))
                pl = pat + side * height * (0.07 - 0.03 * flail) + fwd * height * 0.03 + Vector((0, 0, height * 0.05 * max(0, -flail)))
                rt, lt = rt.lerp(pr, slap), lt.lerp(pl, slap)
            drop = smooth((t - T["out"]) / 0.35)
            if drop > 0:
                rt = rt.lerp(shoulder_r - Vector((0, 0, height * 0.3)) - side * height * 0.05 + fwd * height * 0.02, drop)
                lt = lt.lerp(shoulder_l - Vector((0, 0, height * 0.3)) + side * height * 0.05 + fwd * height * 0.02, drop)
        body.two_bone("RightArm", "RightForeArm", "RightHand", rt, shoulder_r - Vector((0, 0, height * 0.3)) - side * height * 0.3, f)
        body.two_bone("LeftArm", "LeftForeArm", "LeftHand", lt, shoulder_l - Vector((0, 0, height * 0.3)) + side * height * 0.3, f)
        # ---- legs: feet planted where they stand, knees forward
        for s in ("Left", "Right"):
            knee_hint = body.head_of(f"{s}UpLeg") + fwd * height * 0.4 - Vector((0, 0, height * 0.2))
            body.two_bone(f"{s}UpLeg", f"{s}Leg", f"{s}Foot", feet[s], knee_hint, f)
            foot = f"{s}Foot"  # the sole stays flat on the grass however the leg bends
            body.set(foot, (body.base(foot).to_3x3().inverted() @ rest[foot].to_3x3()).to_quaternion(), f)
        # ---- squash and stretch of the upper body on the hit (the lower back's scale)
        st = keyed(t, [(0, 1.0), (tL, 1.0), (tL + 0.08, 1.16), (tL + 0.2, 0.88), (tL + 0.32, 1.05), (tL + 0.5, 1.0)])
        lb = arm.pose.bones[body.spine[0]]
        lb.scale = (1 / math.sqrt(st), st, 1 / math.sqrt(st))
        lb.keyframe_insert("scale", frame=f)
        hb = arm.pose.bones["Head"]  # the cartoon head: a little big, and it pops on the hit
        pop = 1.15 + keyed(t, [(0, 0.0), (tL, 0.0), (tL + 0.08, 0.1), (tL + 0.25, -0.04), (tL + 0.4, 0.0)])
        hb.scale = (pop, pop, pop)
        hb.keyframe_insert("scale", frame=f)
    for fc in arm.animation_data.action.fcurves:
        for kp in fc.keyframe_points:
            kp.interpolation = "LINEAR"
    # ---- the face: calm, a jolt of shock on the hit, dazed, shock again at the flames, a blink
    blocks = people._keys(root)
    units = {u for e in people.EXPRESSIONS.values() for u in e}
    for t, name in ((0, "neutral"), (tL - 0.05, "neutral"), (tL + 0.05, "shock"), (tL + 0.8, "pain"), (tHair, "pain"),
                    (tHair + 0.2, "shock"), (T["out"], "fear"), (T["out"] + 0.3, "tired")):
        expr = people.EXPRESSIONS[name]
        for u in units:
            people._set(blocks, u, expr.get(u, 0.0), round(t * FPS))
    for f in (12, 30, round((T["out"] + 0.6) * FPS)):  # the last: a slow deadpan blink
        for e in ("eyeBlinkLeft", "eyeBlinkRight"):
            people._set(blocks, e, 0.0, f)
            people._set(blocks, e, 1.0, f + 2)
            people._set(blocks, e, 0.0, f + 4)
    hair = bpy.data.materials["hair"].node_tree.nodes["Principled BSDF"].inputs["Base Color"]  # it chars as it burns
    for t, c in ((tHair, (0.16, 0.11, 0.08, 1)), (T["out"], (0.03, 0.025, 0.02, 1))):
        hair.default_value = c
        hair.keyframe_insert("default_value", frame=round(t * FPS))
    sc = bpy.context.scene
    hb = arm.pose.bones["Head"]
    for f in range(-2, N + 3):  # the head as actually posed (squash, stretch and its pop included)
        sc.frame_set(f)
        head_track[f] = (aw @ hb.head, aw @ hb.tail)
    # ---- the hat: on his head, knocked spinning up and back on the hit, landing on the grass
    start = head_track[round((tL + 0.03) * FPS)][1]
    landed = next(k / 100 for k in range(1, 400) if start.z + 3.4 * k / 100 - 4.9 * (k / 100) ** 2 <= 0.03)
    spin_axis = Vector((0.3, 1, 0.2)).normalized()
    for f in range(-2, N + 3):
        t = f / FPS
        head, top = head_track[f]
        hat.rotation_mode = "QUATERNION"
        if t < tL + 0.03:
            hat.location = top + (top - head).normalized() * 0.02
            hat.rotation_quaternion = Vector((0, 0, 1)).rotation_difference((top - head).normalized())
        else:
            u = min(t - tL - 0.03, landed)
            hat.location = start + Vector((-0.5 * u, 0.35 * u, max(3.4 * u - 4.9 * u * u, 0.03 - start.z)))
            hat.rotation_quaternion = Quaternion(spin_axis, 4 * math.pi * u / landed)  # two whole turns: it lands flat
        hat.keyframe_insert("location", frame=f)
        hat.keyframe_insert("rotation_quaternion", frame=f)
        # flames on his hair from "hair": they grow, flicker and lick upwards
        r = random.Random(f)
        grow = smooth((t - tHair) / 0.25) * (1 - smooth((t - T["out"]) / 0.3))
        for k, fl in enumerate(flames):
            spot = random.Random(k)  # each flame keeps its own spot on the scalp; only its size and lean flicker
            a, rad = spot.uniform(0, 6.28), spot.uniform(0.0, 0.07)
            fl.location = top + Vector((math.cos(a) * rad, math.sin(a) * rad, 0.02 - rad * 0.4 + 0.01 * r.random()))
            s = max(grow * spot.uniform(0.5, 1.0) * (0.75 + 0.35 * r.random()), 0.001)
            fl.scale = (s * 0.9, s * 0.9, s * (1.0 + 0.8 * r.random()))
            lean = rad * 6  # outer flames lean outwards, all of them lick and sway
            fl.rotation_euler = (-math.sin(a) * lean + r.uniform(-0.2, 0.2), math.cos(a) * lean + r.uniform(-0.2, 0.2), 0)
            for path in ("location", "scale", "rotation_euler"):
                fl.keyframe_insert(path, frame=f)
        fire_light.location = top + Vector((0.15, -0.1, 0.15))
        fire_light.data.energy = 0 if t < tHair else grow * (35 + 20 * r.random())
        fire_light.keyframe_insert("location", frame=f)
        fire_light.data.keyframe_insert("energy", frame=f)
        # the strike: the bolt and a flicker of storm light, never a white frame
        lit = max(0.0, 1 - abs(t - tL - 0.04) / 0.18)
        flicker = lit * (0.6 + 0.4 * math.sin(f * 2.7))
        flash.data.energy = 6000 * flicker  # ~3x the storm light at its peak: lit, not blown out
        flash.location = Vector((-3, 2, 9))
        flash.data.keyframe_insert("energy", frame=f)
        bolt.hide_render = not (tL - 0.01 <= t <= tL + 0.22)
        bolt.keyframe_insert("hide_render", frame=f)
        bg.inputs["Strength"].default_value = 0.8 + 0.8 * flicker
        bg.inputs["Strength"].keyframe_insert("default_value", frame=f)
    # ---- the camera: wide, medium, close; always drifting; a shake on the hit
    bpy.ops.object.camera_add()
    cam = bpy.context.object
    bpy.context.scene.camera = cam
    cam.data.sensor_fit, cam.data.sensor_width = "AUTO", 36
    cam.data.dof.use_dof, cam.data.dof.aperture_fstop = True, 5.6
    frames, report = JOB["frames"], {"head": {}, "shots": []}
    os.makedirs(frames, exist_ok=True)
    sc = bpy.context.scene
    only = JOB.get("only_frames")
    for name, s, e in SHOTS:
        cam.animation_data_clear()
        cam.data.animation_data_clear()
        for f in range(s - 1, e + 2):
            t = f / FPS
            head, top = head_track[min(max(f, -2), N + 2)]
            u = (f - s) / max(e - s, 1)
            if name == "wide":
                lens, pos, aim = 30, Vector((-1.7, -4.7, 1.5)).lerp(Vector((-1.35, -4.15, 1.45)), smooth(u)), Vector((0.9, 0.6, 1.15))
            elif name == "medium":
                lens, pos, aim = 35, Vector((1.6, -3.0, 1.5)).lerp(Vector((1.4, -2.7, 1.45)), smooth(u)), head - Vector((0, 0, 0.5))
            else:  # the head sits in the upper third, room above it for the flames, the caption below it
                lens, pos, aim = 50, Vector((1.2, -1.5, 1.6)).lerp(Vector((1.0, -1.25, 1.62)), smooth(u)), head - Vector((0, 0, 0.2))
            hitk = t - tL
            if 0 <= hitk < 0.6:  # the strike shakes the camera, decaying
                pos += Vector((math.sin(f * 7.3), 0, math.cos(f * 5.1))) * 0.05 * math.exp(-hitk * 6)
            pos += Vector((wiggle(t, 0.7, 7), 0, wiggle(t, 0.6, 8))) * 0.015
            cam.location = pos
            cam.rotation_euler = (aim - pos).to_track_quat("-Z", "Y").to_euler()
            cam.data.lens = lens
            cam.data.dof.focus_distance = (head - pos).length
            cam.keyframe_insert("location", frame=f)
            cam.keyframe_insert("rotation_euler", frame=f)
            cam.data.keyframe_insert("lens", frame=f)
            cam.data.dof.keyframe_insert("focus_distance", frame=f)
        sc.frame_set(s)
        for f in range(s, e):
            sc.frame_set(f)
            hd, tp = head_track[f]
            a = world_to_camera_view(sc, cam, hd - (tp - hd))
            b = world_to_camera_view(sc, cam, tp + (tp - hd) * 0.6)
            report["head"][f] = [round(min(a.y, b.y), 3), round(max(a.y, b.y), 3)]
        sc.frame_start, sc.frame_end = s, e - 1
        if only:
            sc.frame_start, sc.frame_end = max(s, only[0]), min(e - 1, only[1])
            if sc.frame_start > sc.frame_end:
                continue
        sc.render.filepath = os.path.join(frames, "#####")
        bpy.ops.render.render(animation=True)
        report["shots"].append({"name": name, "start": s, "end": e})
        print(f"@@shot {name} {s}-{e}", flush=True)
    json.dump(report, open(os.path.join(frames, "scene.json"), "w"))


main()
