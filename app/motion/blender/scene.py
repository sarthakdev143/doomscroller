"""Blender side of the story3d film (docs/saas/motion-blender.md): ``blender -b -P scene.py -- film.json``.

film.json is app/motion/film3d.plan's output: the cast (a glTF model and a real size each), and per beat a place,
the actors (a clip, a path) and the shots (a camera move, a shot size, a focus). Each beat builds its actors' motion
once; each shot keys its own camera and renders its own frame range into <frames>/NNNNN.png, so a cut never blurs
into the next shot. Writes <frames>/render.json: seconds per frame per shot, the engine and the samples it used.
Runs inside Blender's Python only (bpy); nothing here is imported by the app.
"""
import json
import math
import os
import sys
import time

import bpy
from mathutils import Euler, Vector

FILM = json.load(open(sys.argv[sys.argv.index("--") + 1], encoding="utf-8"))
FPS = FILM["fps"]
# What an action plays, first clip the model has wins (Quaternius packs name them differently).
CLIPS = {"idle": ["Idle", "Idle_Neutral", "Man_Idle", "TRex_Idle", "Swim", "Eating"],
         "walk": ["Walk", "Walking", "Man_Walk", "TRex_Walk"],
         "run": ["Run", "Running", "Man_Run", "TRex_Run", "Gallop"],
         "swim": ["Swim", "Run", "Running", "Man_Run"],
         "wave": ["Wave", "Man_Clapping", "Yes"],
         "gesture": ["Interact", "Yes", "Wave", "Man_Clapping"],
         "shock": ["HitRecieve", "HitReact", "RecieveHit", "Man_Death", "Idle"],
         "fall": ["Death", "Man_Death", "TRex_Death"],
         "pickup": ["PickUp", "Interact"],
         "jump": ["Jump", "Man_Jump", "TRex_Jump"]}
ONCE = ("fall", "jump", "pickup")  # played once and held, never looped


def engine_setup(engine, samples, size):
    sc = bpy.context.scene
    sc.render.resolution_x, sc.render.resolution_y = size
    sc.render.resolution_percentage = 100
    sc.render.fps = FPS
    sc.render.image_settings.file_format = "PNG"
    sc.render.image_settings.color_mode = "RGB"
    sc.render.use_motion_blur = FILM.get("motion_blur", True)
    sc.render.motion_blur_shutter = 0.35
    sc.view_settings.view_transform = "AgX"
    sc.view_settings.look = "AgX - Punchy"
    sc.view_settings.exposure = 0.25
    if engine == "cycles":
        sc.render.engine = "CYCLES"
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
        sc.cycles.samples = samples
        sc.cycles.use_adaptive_sampling = True
        sc.cycles.use_denoising = True
        # OIDN on the GPU (CUDA): on a Colab VM's two CPU cores it took ~10 s of a 10.3 s 540p frame, and the OptiX
        # denoiser needs libnvoptix, which Colab's container lacks.
        sc.cycles.denoiser = "OPENIMAGEDENOISE"
        sc.cycles.denoising_use_gpu = True
        sc.cycles.denoising_prefilter = "FAST"
        sc.cycles.max_bounces = 4
        sc.cycles.volume_bounces = 1
        sc.cycles.volume_step_rate = 4.0
        sc.render.use_persistent_data = True
        return prefs.compute_device_type
    sc.render.engine = "BLENDER_EEVEE_NEXT" if "BLENDER_EEVEE_NEXT" in {
        e.identifier for e in bpy.types.RenderSettings.bl_rna.properties["engine"].enum_items} else "BLENDER_EEVEE"
    ee = sc.eevee
    ee.taa_render_samples = samples
    for attr, value in (("use_raytracing", True), ("use_shadows", True), ("use_volumetric_shadows", True),
                        ("volumetric_tile_size", "4"), ("volumetric_end", 120.0), ("volumetric_samples", 48),
                        ("shadow_ray_count", 2), ("use_gtao", True)):
        if hasattr(ee, attr):
            setattr(ee, attr, value)
    return "EEVEE"


def clear():
    bpy.ops.wm.read_factory_settings(use_empty=True)


# ------------------------------------------------------------------ materials and places

def mat(name, color, rough=0.6, metal=0.0, emit=None, strength=0.0, alpha=1.0):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    p = m.node_tree.nodes["Principled BSDF"]
    p.inputs["Base Color"].default_value = (*color, 1)
    p.inputs["Roughness"].default_value = rough
    p.inputs["Metallic"].default_value = metal
    if emit:
        p.inputs["Emission Color"].default_value = (*emit, 1)
        p.inputs["Emission Strength"].default_value = strength
    if alpha < 1:
        p.inputs["Alpha"].default_value = alpha
    return m


def noise_mat(name, a, b, scale=0.4, rough=0.85, bump=0.4):
    """Two colours mixed by noise, with matching bump: ground that reads as sand, grass or asphalt."""
    m = mat(name, a, rough)
    nt = m.node_tree
    n = nt.nodes.new("ShaderNodeTexNoise")
    n.inputs["Scale"].default_value = scale
    n.inputs["Detail"].default_value = 8
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].color = (*a, 1)
    ramp.color_ramp.elements[1].color = (*b, 1)
    bp = nt.nodes.new("ShaderNodeBump")
    bp.inputs["Strength"].default_value = bump
    p = nt.nodes["Principled BSDF"]
    nt.links.new(n.outputs["Fac"], ramp.inputs["Fac"])
    nt.links.new(ramp.outputs["Color"], p.inputs["Base Color"])
    nt.links.new(n.outputs["Fac"], bp.inputs["Height"])
    nt.links.new(bp.outputs["Normal"], p.inputs["Normal"])
    return m


def add(obj, material=None):
    if material:
        obj.data.materials.append(material)
    return obj


def plane(size, z=0.0, material=None, cuts=0, name="ground"):
    bpy.ops.mesh.primitive_plane_add(size=size, location=(0, 0, z))
    o = bpy.context.object
    o.name = name
    if cuts:
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.subdivide(number_cuts=cuts)
        bpy.ops.object.mode_set(mode="OBJECT")
    return add(o, material)


def displace(o, strength, scale):
    tex = bpy.data.textures.new(o.name + "_tex", "CLOUDS")
    tex.noise_scale = scale
    m = o.modifiers.new("disp", "DISPLACE")
    m.texture, m.strength = tex, strength
    bpy.ops.object.shade_smooth()


def box(loc, dims, material, name="box"):
    bpy.ops.mesh.primitive_cube_add(size=1, location=loc)
    o = bpy.context.object
    o.name, o.scale = name, dims
    return add(o, material)


def world(hdri=None, color=(0.05, 0.05, 0.06), strength=1.0, rotate=0.0):
    w = bpy.data.worlds.new("world")
    bpy.context.scene.world = w
    w.use_nodes = True
    nt = w.node_tree
    bg = nt.nodes["Background"]
    bg.inputs["Strength"].default_value = strength
    path = FILM["hdri"].get(hdri, "") if hdri else ""
    if path and os.path.isfile(path):
        env = nt.nodes.new("ShaderNodeTexEnvironment")
        env.image = bpy.data.images.load(path)
        mp = nt.nodes.new("ShaderNodeMapping")
        mp.inputs["Rotation"].default_value[2] = math.radians(rotate)
        tc = nt.nodes.new("ShaderNodeTexCoord")
        nt.links.new(tc.outputs["Generated"], mp.inputs["Vector"])
        nt.links.new(mp.outputs["Vector"], env.inputs["Vector"])
        nt.links.new(env.outputs["Color"], bg.inputs["Color"])
    else:
        bg.inputs["Color"].default_value = (*color, 1)
    return w


def sun(rot, strength, color=(1, 0.96, 0.9), angle=1.0):
    bpy.ops.object.light_add(type="SUN", rotation=[math.radians(r) for r in rot])
    s = bpy.context.object
    s.data.energy, s.data.color, s.data.angle = strength, color, math.radians(angle)
    return s


def area(loc, rot, power, size, color=(1, 0.95, 0.88)):
    bpy.ops.object.light_add(type="AREA", location=loc, rotation=[math.radians(r) for r in rot])
    a = bpy.context.object
    a.data.energy, a.data.size, a.data.color = power, size, color
    return a


def rng(seed):
    state = [seed * 2654435761 % 2**32 or 1]

    def r():
        state[0] = (1103515245 * state[0] + 12345) % 2**31
        return state[0] / 2**31
    return r


def place_ocean():
    """Under water: a sunlit surface above, haze that turns distance blue, god rays through the volume, a sandy
    floor with rocks. Scale: a 30 m whale fits with room."""
    world(color=(0.006, 0.05, 0.13), strength=1.0)
    floor = plane(400, -14, noise_mat("sand", (0.3, 0.32, 0.28), (0.18, 0.22, 0.22), 0.15), cuts=60, name="seabed")
    displace(floor, 1.2, 6.0)
    # The surface: a flat plane whose waves are only a bump (the Ocean modifier cost ~35 s a frame on a T4).
    water = noise_mat("surface", (0.15, 0.45, 0.65), (0.1, 0.35, 0.55), 0.08, 0.05, 1.0)
    p = water.node_tree.nodes["Principled BSDF"]
    p.inputs["Transmission Weight"].default_value = 1.0
    p.inputs["IOR"].default_value = 1.33
    surf = plane(400, 16, water, name="surface")
    surf.visible_shadow = False  # glass would block the sun (caustics): the light shafts need it to pass
    r = rng(7)
    for i in range(40):
        bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=2, radius=1, location=((r() - .5) * 160, (r() - .2) * 160,
                                                                                -14 + r()))
        rock = bpy.context.object
        rock.scale = (1 + 4 * r(), 1 + 3 * r(), 0.6 + 2 * r())
        rock.rotation_euler = (r() * 3, r() * 3, r() * 3)
        add(rock, bpy.data.materials.get("rock") or mat("rock", (0.18, 0.2, 0.2), 0.9))
    bpy.ops.mesh.primitive_cube_add(size=1, location=(0, 0, 1))
    vol = bpy.context.object
    vol.name, vol.scale = "water_volume", (400, 400, 30)
    vm = bpy.data.materials.new("water_volume")
    vm.use_nodes = True
    nt = vm.node_tree
    nt.nodes.remove(nt.nodes["Principled BSDF"])
    pv = nt.nodes.new("ShaderNodeVolumePrincipled")
    pv.inputs["Color"].default_value = (0.03, 0.25, 0.55, 1)
    pv.inputs["Density"].default_value = 0.03
    pv.inputs["Absorption Color"].default_value = (0.2, 0.55, 0.8, 1)
    pv.inputs["Anisotropy"].default_value = 0.65
    nt.links.new(pv.outputs["Volume"], nt.nodes["Material Output"].inputs["Volume"])
    vol.data.materials.append(vm)
    sun((-18, 8, 20), 12.0, (0.9, 0.97, 1.0), 2.0)
    area((0, 0, 14), (0, 0, 0), 4000, 120, (0.4, 0.75, 1.0))  # the bright surface as a soft fill from above


def place_street():
    """A city street in daylight: asphalt, kerbs, pavements, two rows of towers with window grids, parked cars."""
    world("street", strength=1.0, rotate=40)
    plane(600, 0, noise_mat("asphalt", (0.07, 0.07, 0.075), (0.13, 0.13, 0.14), 2.0, 0.8, 0.15))
    side = noise_mat("pavement", (0.45, 0.44, 0.42), (0.55, 0.54, 0.5), 3.0, 0.8, 0.1)
    for y in (-9, 9):
        box((0, y, 0.08), (600, 6, 0.16), side, "pavement")
    lines = mat("lines", (0.9, 0.85, 0.6), 0.5)
    for x in range(-150, 150, 8):
        box((x, 0, 0.01), (3.5, 0.18, 0.02), lines, "line")
    r = rng(11)
    glass = bpy.data.materials.new("tower")
    glass.use_nodes = True
    nt = glass.node_tree
    p = nt.nodes["Principled BSDF"]
    brick = nt.nodes.new("ShaderNodeTexBrick")
    brick.inputs["Scale"].default_value = 1.0
    brick.inputs["Mortar Size"].default_value = 0.025
    brick.offset = 0.0
    brick.inputs["Color1"].default_value = (0.12, 0.17, 0.22, 1)
    brick.inputs["Color2"].default_value = (0.2, 0.26, 0.3, 1)
    brick.inputs["Mortar"].default_value = (0.55, 0.47, 0.38, 1)
    tc = nt.nodes.new("ShaderNodeTexCoord")
    mp = nt.nodes.new("ShaderNodeMapping")
    mp.inputs["Scale"].default_value = (0.22, 0.22, 0.28)
    geo = nt.nodes.new("ShaderNodeNewGeometry")  # world position: windows keep their size on every tower
    nt.links.new(geo.outputs["Position"], mp.inputs["Vector"])
    nt.links.new(mp.outputs["Vector"], brick.inputs["Vector"])
    nt.links.new(brick.outputs["Color"], p.inputs["Base Color"])
    nt.links.new(brick.outputs["Fac"], p.inputs["Roughness"])
    p.inputs["Metallic"].default_value = 0.3
    for y in (-1, 1):
        x = -160
        while x < 160:
            w = 10 + 14 * r()
            h = 12 + 50 * r() ** 1.5
            box((x + w / 2, y * (22 + 6 * r()), h / 2), (w - 1.2, 12, h), glass, "tower")  # fronts 16+ m out
            x += w
    cars = [m for m in ("sedan", "suv", "car") if m in MODELS]
    for i in range(10):
        if cars:
            o = instance(cars[i % len(cars)], 4.5, "l")
            o.location = (-60 + i * 13 + 4 * r(), 4.6 if i % 2 else -4.6, 0)
            o.rotation_euler[2] = math.radians(90 if i % 2 else -90)
    sun((-42, 12, 128), 4.5, (1, 0.95, 0.85), 1.5)


def place_room():
    """A warm apartment: wooden floor, walls, a window with daylight pouring in, a desk with a laptop and a phone."""
    world("room", strength=0.6)  # daylight through the window
    plane(40, 0, noise_mat("wood", (0.36, 0.22, 0.12), (0.5, 0.33, 0.18), 1.5, 0.5, 0.05))
    wall = mat("wall", (0.75, 0.7, 0.62), 0.9)
    box((0, 8, 2), (24, 0.2, 4), wall, "wall")
    box((-8, 0, 2), (0.2, 24, 4), wall, "wall")
    box((0, 0, 4.05), (24, 24, 0.1), wall, "ceiling")
    box((8, 0, 0.5), (0.2, 24, 1.0), wall, "wall")
    box((8, 0, 3.6), (0.2, 24, 0.8), wall, "wall")
    box((8, 6, 2.2), (0.2, 12, 1.6), wall, "wall")  # a window opening between y=-6 and y=0 at 1-3.2 m
    box((8, -9, 2.2), (0.2, 6, 1.6), wall, "wall")
    desk = mat("desk", (0.2, 0.13, 0.08), 0.4)
    box((2.5, 4.5, 0.75), (1.8, 0.8, 0.06), desk, "desk")
    for dx in (-0.8, 0.8):
        box((2.5 + dx, 4.5, 0.37), (0.06, 0.7, 0.74), desk, "leg")
    box((-3, 5, 0.35), (2.4, 1.0, 0.7), mat("sofa", (0.25, 0.32, 0.45), 0.9), "sofa")
    for key, at, size in (("laptop", (2.4, 4.4, 0.78), 0.35), ("phone", (3.1, 4.3, 0.79), 0.16)):
        if key in MODELS:
            o = instance(key, size, "l")
            o.location = at
    area((9.5, -3, 2.2), (0, 90, 0), 900, 3.0, (1, 0.93, 0.8))
    bpy.ops.object.light_add(type="POINT", location=(-2, 2, 3.6))
    bpy.context.object.data.energy = 120
    bpy.context.object.data.color = (1, 0.8, 0.6)
    sun((-35, 0, 90), 3.0, (1, 0.9, 0.75))


def place_park():
    """A park: rolling grass, a path, low-poly trees, open sky."""
    world("park", strength=1.0)
    g = plane(600, 0, noise_mat("grass", (0.12, 0.32, 0.06), (0.25, 0.45, 0.1), 0.8, 0.9, 0.3), cuts=60)
    displace(g, 0.4, 25.0)
    box((0, 0, 0.0), (600, 3, 0.36), noise_mat("path", (0.42, 0.34, 0.24), (0.33, 0.27, 0.2), 2.0), "path")
    r = rng(5)
    leaf, bark = mat("leaf", (0.12, 0.35, 0.08), 0.8), mat("bark", (0.25, 0.16, 0.1), 0.9)
    for i in range(60):
        x, y = (r() - .5) * 200, (r() - .5) * 120
        if abs(y) < 5:
            continue
        h = 4 + 5 * r()
        bpy.ops.mesh.primitive_cylinder_add(radius=0.25, depth=h * .5, location=(x, y, h * .25))
        add(bpy.context.object, bark)
        bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=2, radius=h * .32, location=(x, y, h * .7))
        add(bpy.context.object, leaf)
        bpy.ops.object.shade_smooth()
    sun((-50, 10, 150), 4.0)


def place_prehistoric():
    """Late-Cretaceous plain at golden hour: dry ground, ferns, haze."""
    world("prehistoric", strength=0.8, rotate=120)
    g = plane(800, 0, noise_mat("dirt", (0.35, 0.28, 0.15), (0.22, 0.3, 0.1), 0.5, 0.9, 0.3), cuts=60)
    displace(g, 0.5, 30.0)
    r = rng(3)
    fern = mat("fern", (0.15, 0.3, 0.06), 0.8)
    for i in range(120):
        x, y = (r() - .5) * 300, (r() - .5) * 200
        if abs(y) < 30:  # keep the animal's lane and the camera's clear
            continue
        bpy.ops.mesh.primitive_cone_add(vertices=6, radius1=1 + 2 * r(), depth=2 + 3 * r(), location=(x, y, 1))
        add(bpy.context.object, fern)
    sun((-70, 0, 30), 5.0, (1, 0.75, 0.5))


PLACES = {"ocean": place_ocean, "street": place_street, "room": place_room, "park": place_park,
          "prehistoric": place_prehistoric}


# ------------------------------------------------------------------ models

MODELS = {}
for d in FILM["model_dirs"]:
    for f in sorted(os.listdir(d)) if os.path.isdir(d) else ():
        if f.endswith(".glb"):
            MODELS.setdefault(f[:-4], os.path.join(d, f))


def bounds(objs):
    dg = bpy.context.evaluated_depsgraph_get()
    pts = []
    for o in objs:
        if o.type == "MESH":
            ev = o.evaluated_get(dg)
            pts += [ev.matrix_world @ Vector(c) for c in ev.bound_box]
    lo = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    hi = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    return lo, hi


def instance(key, size, dim):
    """The model under one root empty, scaled so its height ("h") or length ("l") is ``size`` metres, standing on
    z=0 at the origin; facing -Y as glTF characters do. -> the root (its armature, if any, in root["arm"])."""
    before = set(bpy.data.objects)
    acts = set(bpy.data.actions)
    bpy.ops.import_scene.gltf(filepath=MODELS[key])
    new = [o for o in bpy.data.objects if o not in before]
    root = bpy.data.objects.new(f"{key}_root", None)
    bpy.context.scene.collection.objects.link(root)
    for o in new:
        if o.parent is None:
            o.parent = root
    bpy.context.view_layer.update()
    lo, hi = bounds(new)
    ext = hi - lo
    measured = ext.z if dim == "h" else max(ext.x, ext.y)
    s = size / max(measured, 1e-6)
    for o in new:
        if o.parent is root:
            o.location = (o.location - Vector(((lo.x + hi.x) / 2, (lo.y + hi.y) / 2, lo.z))) * 1.0
    root.scale = (s, s, s)
    for o in new:  # the packs' glossy plastic reads as toys; matte it towards skin and cloth
        for slot in o.material_slots if o.type == "MESH" else ():
            p = slot.material and slot.material.node_tree and slot.material.node_tree.nodes.get("Principled BSDF")
            if p:
                p.inputs["Roughness"].default_value = max(p.inputs["Roughness"].default_value, 0.6)
                p.inputs["Metallic"].default_value = 0.0
    arm = next((o for o in new if o.type == "ARMATURE"), None)
    root["arm"] = arm.name if arm else ""
    root["actions"] = "\n".join(a.name for a in bpy.data.actions if a not in acts)
    root["dim"] = dim
    root["height"] = ext.z * s
    root["length"] = max(ext.x, ext.y) * s
    if arm and arm.animation_data:
        arm.animation_data.action = None
    return root


def clip_action(root, action):
    names = [n for n in root["actions"].split("\n") if n]
    for want in CLIPS.get(action, [action]):
        shorts = {n: n.split("|")[-1].lower() for n in names}
        for n in names:
            if shorts[n] == want.lower():
                return bpy.data.actions[n]
        for n in names:  # the importer may also name it "Walk_Armature"
            if shorts[n].rsplit("_", 1)[0] == want.lower():
                return bpy.data.actions[n]
    return bpy.data.actions[names[0]] if names else None


def animate(root, actor, start, end):
    """Play the actor's clips over [start, end] (blended 6 frames into each other) and move the root along its
    path, facing the way it travels; swimmers without a swim clip lie flat and paddle a slowed run."""
    arm = bpy.data.objects.get(root["arm"]) if root["arm"] else None
    seq = actor["clips"]
    if arm:
        ad = arm.animation_data_create()
        ad.action = None
        for t in list(ad.nla_tracks):
            ad.nla_tracks.remove(t)
        cuts = [start + (end - start) * c[1] for c in seq] + [end + 2]
        for k, (action, _) in enumerate(seq):
            act = clip_action(root, action)
            if act is None:
                continue
            track = ad.nla_tracks.new()
            s0 = int(cuts[k]) - (6 if k else 0)
            strip = track.strips.new(f"{action}{k}", max(int(start) - 2, s0), act)
            speed = actor.get("clip_speed", 1.0)
            strip.scale = 1 / speed
            length = (act.frame_range[1] - act.frame_range[0]) / speed
            if action not in ONCE:
                strip.repeat = max(1.0, (cuts[k + 1] - strip.frame_start + 8) / max(length, 1))
            strip.extrapolation = "HOLD_FORWARD" if k else "HOLD"
            if k:
                strip.blend_in = 6
            strip.use_auto_blend = False
    a, b = Vector(actor["from"]), Vector(actor["to"])
    d = b - a
    yaw = math.atan2(d.x, -d.y) if d.length > 1e-3 else math.radians(actor.get("face", 0) + 90)
    pitch = math.radians(actor.get("pitch", 0))
    root.animation_data_clear()
    for f in (start - 2, start + (end - start) * actor.get("stop", 1.0), end + 2):
        root.location = where(actor, f, start, end)
        root.rotation_euler = Euler((pitch, 0, yaw))
        root.keyframe_insert("location", frame=f)
        root.keyframe_insert("rotation_euler", frame=f)
    for fc in root.animation_data.action.fcurves:
        for kp in fc.keyframe_points:
            kp.interpolation = "LINEAR"


def where(actor, f, start, end):
    """The root's place on frame f: along its path from the beat's start until ``stop`` of the beat, then held
    (a little before the start and after the end too, so motion blur at the edges is the path's)."""
    span = max((end - start) * actor.get("stop", 1.0), 1)
    u = min(1.0, (f - start) / span) if f >= start else (f - start) / span
    return Vector(actor["from"]).lerp(Vector(actor["to"]), u)


# ------------------------------------------------------------------ camera

SIZES = {  # frame height in subject heights, aim point as a share of the height, lens mm, f-stop
    "wide": (2.6, 0.5, 28, 8.0), "medium": (1.15, 0.62, 40, 2.8), "close": (0.45, 0.86, 70, 2.0),
    "ecu": (0.2, 0.9, 100, 1.6), "scale": (0.0, 0.45, 24, 11.0)}


def ease(u):
    return u * u * (3 - 2 * u)


def key_camera(cam, shot, beat, roots):
    """Key the camera on every frame of the shot (one frame past each end, for motion blur): its distance from the
    shot size, the move (shot-director vocabulary) along the shot, a little handheld drift so it never rests."""
    s, e = shot["start"], shot["end"]
    focus = shot["focus"]
    actor = next(a for a in beat["actors"] if a["who"] == focus)
    root = roots[focus]
    # A person is framed by height; a long creature by half its length; a swimmer lying flat by its body length.
    height = max(root["height"] if root["dim"] == "h" else root["length"] * 0.5, 0.3)
    frame_h, aim_k, lens, fstop = SIZES[shot["size"]]
    if shot["size"] == "scale":  # the whole of the biggest thing, side on, to show its length
        frame_h = max(root["length"], root["height"]) * 1.15 * 16 / 9
        aim_k = 0.0
    cam.data.lens = lens
    cam.data.dof.use_dof = FILM.get("dof", True)
    cam.data.dof.aperture_fstop = fstop
    vtan = 18.0 / lens
    dist0 = max(frame_h * height / 2 / vtan if shot["size"] != "scale" else frame_h / 2 / vtan, 0.6)
    travel = Vector(actor["to"]) - Vector(actor["from"])
    facing = math.atan2(travel.y, travel.x) if travel.length > 1e-3 else math.radians(actor.get("face", 0))
    az0 = facing + math.radians(shot.get("azimuth", 35))
    el0 = math.radians({"low": -12, "high": 28, "eye": 4, "top": 70}[shot.get("angle", "eye")])
    move = shot["move"]
    cam.animation_data_clear()
    cam.data.animation_data_clear()
    seed = rng(int(s) + 3)
    ph = [seed() * 6.28 for _ in range(6)]
    for f in range(int(s) - 1, int(e) + 2):
        u = ease(min(1.0, max(0.0, (f - s) / max(e - s - 1, 1))))
        dist, az, el = dist0, az0, el0
        if move == "dolly_in":
            dist = dist0 * (1.35 - 0.45 * u)
        elif move == "dolly_out":
            dist = dist0 * (0.85 + 0.6 * u)
        elif move == "push_close":
            dist = dist0 * (1.8 - 0.8 * ease(min(1.0, u / 0.45)))
        elif move == "orbit":
            az = az0 + math.radians(-30 + 60 * u)
        elif move == "crane_up":
            el = el0 + math.radians(-10 + 40 * u)
        elif move == "crane_down":
            el = el0 + math.radians(30 - 40 * u)
        elif move == "whip":
            az = az0 + math.radians(75) * (1 - ease(min(1.0, (f - s) / 7)))
        elif move == "truck":
            az = az0 + math.radians(-12 + 24 * u)
        if actor.get("pitch"):  # lying flat: the body runs forward from the root, the head at its far end
            fwd = Vector((math.cos(facing), math.sin(facing), 0))
            target = where(actor, f, beat["start"], beat["end"]) + fwd * height * (0.5 + 0.4 * (aim_k > 0.8))
        else:
            target = where(actor, f, beat["start"], beat["end"]) + Vector((0, 0, height * aim_k))
        offset = Vector((math.cos(az) * math.cos(el), math.sin(az) * math.cos(el), math.sin(el))) * dist
        t = f / FPS
        shake = 0.012 * dist * (2.5 if move == "handheld" else 1.0)
        jitter = Vector((math.sin(t * 1.3 + ph[0]) + .5 * math.sin(t * 3.1 + ph[1]),
                         math.sin(t * 1.1 + ph[2]) + .5 * math.sin(t * 2.7 + ph[3]),
                         math.sin(t * 1.7 + ph[4]) + .5 * math.sin(t * 3.7 + ph[5]))) * shake
        pos = target + offset + jitter
        if beat["place"] == "ocean":
            pos.z = min(max(pos.z, -12.0), 13.0)
        else:
            pos.z = max(pos.z, 0.5)
        cam.location = pos
        cam.rotation_euler = (target - pos).to_track_quat("-Z", "Y").to_euler()
        cam.data.dof.focus_distance = (target - pos).length
        cam.keyframe_insert("location", frame=f)
        cam.keyframe_insert("rotation_euler", frame=f)
        cam.data.dof.keyframe_insert("focus_distance", frame=f)


# ------------------------------------------------------------------ main

def render_beat(beat, frames, report):
    clear()
    mode = engine_setup(FILM["engine"], report["samples"], FILM["size"])
    PLACES[beat["place"]]()
    roots = {}
    for actor in beat["actors"]:
        cast = FILM["cast"][actor["cast"]]
        root = instance(cast["model"], cast["size"], cast["dim"])
        roots[actor["who"]] = root
        swim = clip_action(root, "swim")
        if actor["clips"][0][0] == "swim" and cast["dim"] == "h" and swim and "swim" not in swim.name.lower():
            actor.update(pitch=80, clip_speed=0.5)  # no swim clip: lie flat and paddle a slowed run
        animate(root, actor, beat["start"], beat["end"])
        for k in range(1, actor.get("count", 1)):  # a row of the same thing, bumper to bumper, along +x
            row = instance(cast["model"], cast["size"], cast["dim"])
            row.location = Vector(actor["from"]) + Vector((root["length"] * 1.04 * k, 0, 0))
            row.rotation_euler = root.rotation_euler
    bpy.ops.object.camera_add()
    cam = bpy.context.object
    bpy.context.scene.camera = cam
    cam.data.sensor_fit = "AUTO"
    cam.data.sensor_width = 36
    cam.data.clip_start, cam.data.clip_end = 0.05, 900
    sc = bpy.context.scene
    for shot in beat["shots"]:
        key_camera(cam, shot, beat, roots)
        sc.frame_start, sc.frame_end = int(shot["start"]), int(shot["end"]) - 1
        sc.render.filepath = os.path.join(frames, "#####")
        t = time.time()
        bpy.ops.render.render(animation=True)
        n = sc.frame_end - sc.frame_start + 1
        spf = (time.time() - t) / max(n, 1)
        report["shots"].append({"start": sc.frame_start, "frames": n, "sec_per_frame": round(spf, 3),
                                "samples": report["samples"], "place": beat["place"], "move": shot["move"],
                                "size": shot["size"]})
        print(f"@@shot {sc.frame_start}-{sc.frame_end} {beat['place']} {shot['move']} {spf:.2f}s/frame", flush=True)
        if spf > FILM["budget_sec_per_frame"] and report["samples"] > 8:  # the shot budget: fewer samples next shot
            report["samples"] = max(8, report["samples"] // 2)
    report["device"] = mode


def main():
    frames = FILM["frames"]
    os.makedirs(frames, exist_ok=True)
    report = {"engine": FILM["engine"], "size": FILM["size"], "samples": FILM["samples"], "shots": []}
    t = time.time()
    for beat in FILM["beats"]:
        render_beat(beat, frames, report)
    report["seconds"] = round(time.time() - t, 1)
    json.dump(report, open(os.path.join(frames, "render.json"), "w"), indent=1)


main()
