"""Blender side of the story3d film (docs/saas/motion-blender.md): ``blender -b -P scene.py -- film.json``.

film.json is app/motion/film3d.plan's output plus render settings and the fetched assets: the cast (an MPFB person
"mpfb:<preset>" or a glTF model, with a real size each), and per beat a place, the actors (clips, a path) and the shots
(a camera move, a shot size, a focus). People are built once (people.py); each beat clears the scene, builds and
dresses its place (places.py), brings in its actors, plays their clips and faces; each shot keys its own camera and
renders its own frame range into <frames>/NNNNN.png, so a cut never blurs into the next shot. Writes
<frames>/render.json: seconds per frame per shot and the samples used. Runs inside Blender's Python only (bpy).
"""
import json
import math
import os
import sys
import time

import bmesh
import bpy
from mathutils import Euler, Vector

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import people  # noqa: E402
import places  # noqa: E402

FILM = json.load(open(sys.argv[sys.argv.index("--") + 1], encoding="utf-8"))
FPS = FILM["fps"]
ASSETS = FILM.get("assets", {})
# What an action plays: the action's own clip (motion capture on people) first, then the names Quaternius packs use.
CLIPS = {"idle": ["Idle", "Idle_Neutral", "Man_Idle", "TRex_Idle", "Swim", "Eating"],
         "walk": ["Walk", "Walking", "Man_Walk", "TRex_Walk"],
         "run": ["Run", "Running", "Man_Run", "TRex_Run", "Gallop"],
         "swim": ["Swim", "Run", "Running", "Man_Run"],
         "talk": ["Interact", "Yes", "Wave"],
         "wave": ["Wave", "Man_Clapping", "Yes"],
         "gesture": ["Interact", "Yes", "Wave", "Man_Clapping"],
         "shock": ["HitRecieve", "HitReact", "RecieveHit", "Man_Death", "Idle"],
         "fall": ["Death", "Man_Death", "TRex_Death"],
         "pickup": ["PickUp", "Interact"],
         "lie": ["idle", "Idle"]}  # lying down is the idle clip with the body laid flat (render_beat)
ONCE = {"fall", "pickup", *(a for a, c in ASSETS.get("mocap", {}).items() if c.get("once"))}
# Animals whose low-poly packs get a smoothed body and a mottled skin: (dark back, light belly).
SKINS = {"whale": ((0.06, 0.09, 0.14), (0.25, 0.3, 0.36)), "shark": ((0.2, 0.24, 0.28), (0.75, 0.78, 0.8)),
         "trex": ((0.22, 0.2, 0.13), (0.45, 0.38, 0.25))}
MODELS = {}
for d in FILM["model_dirs"]:
    for f in sorted(os.listdir(d)) if os.path.isdir(d) else ():
        if f.endswith(".glb"):
            MODELS.setdefault(f[:-4], os.path.join(d, f))


def engine_setup(samples, size):
    """Cycles on the GPU (OptiX, else CUDA), denoised by OIDN on the GPU: Eevee has no GPU display on Colab's
    containers (~290 s a frame in software) and the OptiX denoiser needs libnvoptix, which they lack too."""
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
    sc.cycles.denoiser = "OPENIMAGEDENOISE"
    sc.cycles.denoising_use_gpu = True
    sc.cycles.denoising_prefilter = "FAST"
    sc.cycles.max_bounces = 4
    sc.cycles.transparent_max_bounces = 8  # hair cards
    sc.cycles.volume_bounces = 1
    sc.cycles.volume_step_rate = 4.0
    sc.render.use_persistent_data = True
    return prefs.compute_device_type


def clear():
    """An empty scene, keeping the add-ons (MPFB) that a factory reset would switch off."""
    for coll in (bpy.data.objects, bpy.data.meshes, bpy.data.materials, bpy.data.textures, bpy.data.images,
                 bpy.data.lights, bpy.data.cameras, bpy.data.worlds, bpy.data.actions, bpy.data.armatures,
                 bpy.data.node_groups, bpy.data.collections, bpy.data.curves):
        bpy.data.batch_remove(list(coll))
    bpy.data.orphans_purge(do_recursive=True)


# ------------------------------------------------------------------ cast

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
    z=0 at the origin, facing -Y. "mpfb:<preset>" is a person (people.py), anything else a glTF pack model.
    -> the root (its armature in root["arm"], its clips in root["actions"])."""
    if key.startswith("mpfb:"):
        preset = key[5:]
        root, actions = people.append(preset, os.path.join(FILM["people_cache"], f"{preset}.blend"))
        new = list(root.children_recursive)
        bpy.context.view_layer.update()
        lo, hi = bounds(new)
        ext = hi - lo
        s = size / max(ext.z, 1e-6)
        root.scale = (s, s, s)
        arm = next((o for o in new if o.type == "ARMATURE"), None)
        for k, v in {"arm": arm.name if arm else "", "actions": "\n".join(actions), "dim": dim, "mpfb": 1,
                     "height": ext.z * s, "length": max(ext.x, ext.y) * s}.items():
            root[k] = v
        return root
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
            o.location = o.location - Vector(((lo.x + hi.x) / 2, (lo.y + hi.y) / 2, lo.z))
    root.scale = (s, s, s)
    skin = SKINS.get(key)
    for o in new:
        if o.type != "MESH":
            continue
        if skin:  # smooth the facets after the armature bends them, and a mottled two-tone skin
            bm = bmesh.new()  # flat-shaded packs split every face apart; joined, they subdivide as one body
            bm.from_mesh(o.data)
            bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-4)
            bm.to_mesh(o.data)
            bm.free()
            sub = o.modifiers.new("smooth", "SUBSURF")
            sub.levels, sub.render_levels = 0, 1
            o.data.materials.clear()
            o.data.materials.append(places.animal_skin(f"{key}_skin", *skin))
            for poly in o.data.polygons:
                poly.use_smooth = True
            bpy.context.view_layer.objects.active = o  # the packs' custom (faceted) normals would ring every face
            if o.data.has_custom_normals:
                bpy.ops.mesh.customdata_custom_splitnormals_clear()
            continue
        for slot in o.material_slots:  # the packs' glossy plastic reads as toys; matte it
            p = slot.material and slot.material.node_tree and slot.material.node_tree.nodes.get("Principled BSDF")
            if p:
                p.inputs["Roughness"].default_value = max(p.inputs["Roughness"].default_value, 0.5)
    arm = next((o for o in new if o.type == "ARMATURE"), None)
    for k, v in {"arm": arm.name if arm else "", "actions": "\n".join(a.name for a in bpy.data.actions if a not in acts),
                 "dim": dim, "height": ext.z * s, "length": max(ext.x, ext.y) * s}.items():
        root[k] = v
    if arm and arm.animation_data:
        arm.animation_data.action = None
    return root


def clip_action(root, action):
    names = [n for n in root["actions"].split("\n") if n]
    shorts = {n: n.split("|")[-1].split(".")[0].lower() for n in names}  # a second copy is "walk.001"
    for want in [action, *CLIPS.get(action, [])]:
        for n in names:
            if shorts[n] == want.lower():
                return bpy.data.actions[n]
        for n in names:  # the importer may also name it "Walk_Armature"
            if shorts[n].rsplit("_", 1)[0] == want.lower():
                return bpy.data.actions[n]
    return bpy.data.actions[names[0]] if names else None


def animate(root, actor, start, end):
    """Play the actor's clips over [start, end] (blended 6 frames into each other) and move the root along its
    path, facing the way it travels."""
    arm = bpy.data.objects.get(root["arm"]) if root["arm"] else None
    seq = actor["clips"]
    if arm:
        ad = arm.animation_data_create()
        ad.action = None
        for t in list(ad.nla_tracks):
            ad.nla_tracks.remove(t)
        cuts = [start + (end - start) * c[1] for c in seq] + [end + 2]
        blend = actor.get("blend", 12)  # half a second: a clip change never snaps the pose
        for k, (action, _) in enumerate(seq):
            act = clip_action(root, action)
            if act is None:
                continue
            track = ad.nla_tracks.new()
            s0 = int(cuts[k]) - (blend if k else 0)
            strip = track.strips.new(f"{action}{k}", max(int(start) - 2, s0), act)
            speed = actor.get("clip_speed", 1.0)
            path = (Vector(actor["to"]) - Vector(actor["from"])).length
            if action in ("walk", "run") and act.get("speed", 0) > 0.2 and path > 0.1:  # feet keep pace with the path
                secs = max((end - start) * actor.get("stop", 1.0) / FPS, 0.1)
                speed = min(1.6, max(0.6, path / secs / (act["speed"] * root.scale[0])))
            strip.scale = 1 / speed
            length = (act.frame_range[1] - act.frame_range[0]) / speed
            if action not in ONCE:
                strip.repeat = max(1.0, (cuts[k + 1] - strip.frame_start + 8) / max(length, 1))
            strip.extrapolation = "HOLD_FORWARD" if k else "HOLD"
            if k:
                strip.blend_in = blend
            strip.use_auto_blend = False
    a, b = Vector(actor["from"]), Vector(actor["to"])
    d = b - a
    d.z = 0  # falling through the sky keeps the way the body faces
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

SIZES = {  # frame height in subject heights, aim point as a share of the height, lens mm, f-stop (gentle focus fall-off)
    "wide": (2.6, 0.5, 28, 11.0), "medium": (1.15, 0.62, 40, 5.6), "close": (0.45, 0.86, 60, 4.0),
    "ecu": (0.2, 0.9, 85, 2.8), "scale": (0.0, 0.45, 24, 11.0)}


def ease(u):
    return u * u * (3 - 2 * u)


def _facing(actor):
    travel = Vector(actor["to"]) - Vector(actor["from"])
    travel.z = 0
    return math.atan2(travel.y, travel.x) if travel.length > 1e-3 else math.radians(actor.get("face", 0))


def _subject(root):
    """A person is framed by height; a long creature by half its length."""
    return max(root["height"] if root["dim"] == "h" else root["length"] * 0.5, 0.3)


def _clear_line(target, pos):
    """``pos`` pulled in towards ``target`` until nothing of the set stands between them (walls, props, an animal's
    body): a ray from the subject out to the camera, skipping surfaces it leaves from inside. The actors are hidden
    while the shots are keyed (render_beat), so they never block their own camera."""
    dg = bpy.context.evaluated_depsgraph_get()
    out = pos - target
    dist = out.length
    if dist < 1e-3:
        return pos
    d = out / dist
    start = 0.3
    for _ in range(6):
        hit, loc, normal, *_ = bpy.context.scene.ray_cast(dg, target + d * start, d, distance=dist - start)
        if not hit:
            return pos
        along = (loc - target).length
        if normal.dot(d) > 0:  # leaving a body we started inside: look past it
            start = along + 0.05
            continue
        return target + d * max(0.4, along - 0.3)
    return pos


def _key(cam, f, pos, target, place):
    if place == "ocean":
        pos.z = min(max(pos.z, -12.0), 13.0)
    elif place != "sky":
        pos.z = max(pos.z, 0.5)
    pos = _clear_line(target, pos)
    CAM_LOG[f] = (pos.copy(), target.copy(), cam.data.lens)
    cam.location = pos
    cam.rotation_euler = (target - pos).to_track_quat("-Z", "Y").to_euler()
    cam.data.dof.focus_distance = (target - pos).length
    cam.keyframe_insert("location", frame=f)
    cam.keyframe_insert("rotation_euler", frame=f)
    cam.data.dof.keyframe_insert("focus_distance", frame=f)


def key_reveal(cam, shot, beat, roots):
    """The scale reveal: an extreme close-up of the small subject's face, held, then the camera pulls straight back
    along the line from the big actor's eye through that face, re-aiming and re-focusing from the face to the eye,
    until the eye and head fill the frame behind the small figure."""
    near = next(a for a in beat["actors"] if a["who"] == shot["focus"])
    big = next(a for a in beat["actors"] if a["who"] == shot["behind"])
    rn, rb = roots[near["who"]], roots[big["who"]]
    s, e = shot["start"], shot["end"]
    fwd = Vector((math.cos(_facing(big)), math.sin(_facing(big)), 0))
    cam.data.lens, cam.data.dof.use_dof, cam.data.dof.aperture_fstop = 35, True, 2.8
    vtan = 18.0 / 35
    for f in range(int(s) - 1, int(e) + 2):
        u = ease(min(1.0, max(0.0, ((f - s) / max(e - s - 1, 1) - 0.15) / 0.85)))
        eye = where(big, f, beat["start"], beat["end"]) + fwd * rb["length"] * 0.36 + Vector((0, 0, rb["height"] * 0.45))
        face = where(near, f, beat["start"], beat["end"]) + Vector((0, 0, rn["height"] * 0.92))
        out = face - eye
        out.z = 0
        out = out.normalized()
        far = (face - eye).length + rb["height"] * 0.9 / 2 / vtan
        pos = eye + out * ((face - eye).length + 0.55 + (far - (face - eye).length) * u) + Vector((0, 0, 0.1))
        _key(cam, f, pos, face.lerp(eye, u), beat["place"])


def _aim(actor, root, f, beat, size, aim_k, height):
    """The point the camera looks at on frame f: a person's chest or face by shot size, a lying or flying person
    along the body, inside a long animal's body (at its head for the closer sizes)."""
    here = where(actor, f, beat["start"], beat["end"])
    fwd = Vector((math.cos(_facing(actor)), math.sin(_facing(actor)), 0))
    if actor["who"] == "@setup":
        return here + Vector((0, 0, root["aim"] * (1.0 if size in ("medium", "wide") else 1.3)))
    if actor.get("pitch"):
        return here + fwd * height * (0.5 if actor["pitch"] > 0 else -0.5) * (1.6 if aim_k > 0.8 else 1.0) + Vector(
            (0, 0, 0.35 if actor["pitch"] < 0 else 0))
    if root["dim"] == "l":
        return here + Vector((0, 0, root["height"] * 0.5)) + fwd * root["length"] * (0.32 if size in ("close", "ecu") else 0)
    return here + Vector((0, 0, height * aim_k * actor.get("aim_scale", 1.0)))


def key_camera(cam, shot, beat, roots):
    """Key the camera on every frame of the shot (one frame past each end, for motion blur): its distance from the
    shot size and one slow, smooth move along the shot (push in, pull out, a gentle orbit or crane, a follow that
    travels with the subject, or a static camera that only turns to keep it framed)."""
    if shot["move"] == "reveal":
        return key_reveal(cam, shot, beat, roots)
    s, e = shot["start"], shot["end"]
    actor = next(a for a in beat["actors"] if a["who"] == shot["focus"])
    root = roots[shot["focus"]]
    height = _subject(root)
    frame_h, aim_k, lens, fstop = SIZES[shot["size"]]
    if shot["focus"] == "@setup":  # the whole setup stays readable: never closer than most of it, deep focus
        frame_h, fstop = max(frame_h, 0.75 if root["height"] >= 1 else 0.45), max(fstop, 8.0)
    cam.data.lens = lens
    cam.data.dof.use_dof = FILM.get("dof", True)
    cam.data.dof.aperture_fstop = fstop
    vtan = 18.0 / lens
    dist0 = max(frame_h * height / 2 / vtan, 0.6)
    az0 = _facing(actor) + math.radians(shot.get("azimuth", 28))
    el0 = math.radians({"low": -10, "high": 25, "eye": 3}[shot.get("angle", "eye")])
    if shot["focus"] == "@setup":  # a table-top setup is seen from above the table, never from under its edge
        el0 = math.radians({"low": 14, "high": 38, "eye": 24}[shot.get("angle", "eye")])
    move, fixed = shot["move"], None
    for f in range(int(s) - 1, int(e) + 2):
        u = ease(min(1.0, max(0.0, (f - s) / max(e - s - 1, 1))))
        dist, az, el = dist0, az0, el0
        if move == "push_in":
            dist = dist0 * (1.18 - 0.26 * u)
        elif move == "pull_out":
            dist = dist0 * (0.9 + 0.32 * u)
        elif move == "orbit":
            az = az0 + math.radians(-14 + 28 * u)
        elif move == "crane_up":
            el = el0 + math.radians(-6 + 20 * u)
        elif move == "crane_down":
            el = el0 + math.radians(16 - 20 * u)
        target = _aim(actor, root, f, beat, shot["size"], aim_k, height)
        pos = target + Vector((math.cos(az) * math.cos(el), math.sin(az) * math.cos(el), math.sin(el))) * dist
        if move == "static":  # the camera stays where the shot began and only turns
            fixed = fixed or pos
            pos = fixed.copy()
        _key(cam, f, pos, target, beat["place"])


# ------------------------------------------------------------------ props

def _prop(name, root, actor, anchors, beat_i, place):
    """The shot's prop, really there: in the subject's right hand, on the nearest table, or on the ground beside
    them. Raises (fails the render) when its asset is missing, so a beat never shows less than its words say."""
    spec = ASSETS["props"][name]
    kind, key = spec["src"].split(":", 1)
    if kind == "ph":
        obj = places.prop(key, (0, 0, 0))
    elif kind == "glb":
        obj = instance(key, spec["size"], "l") if key in MODELS else None
    else:
        obj = places.make(key, spec["size"])
    if obj is None:
        raise RuntimeError(f"beat {beat_i}: prop {name!r} ({spec['src']}) has no asset on this machine")
    arm = bpy.data.objects.get(root["arm"]) if root["arm"] else None
    hand = arm and arm.data.bones.get("RightHand")
    if spec["hold"] == "hand" and hand:
        obj.parent, obj.parent_type, obj.parent_bone = arm, "BONE", "RightHand"
        obj.location = (0, -hand.length * 0.6, 0.02)  # from the bone's tail back into the palm
        obj.scale = [v / max(arm.matrix_world.to_scale()[0], 1e-6) for v in obj.scale]
        return f"{name} in hand"
    if place == "sky":  # falling with its owner
        obj.parent, obj.location = root, (7.0, 4.0, -1.5)  # clear of the camera, which frames the person
        return f"{name} falling beside {actor['who']}"
    base = Vector(actor["from"])
    if spec["hold"] == "table" and anchors.get("table"):
        obj.location = Vector(anchors["table"])
        return f"{name} on the table"
    obj.location = base + Vector((0.7 + spec.get("size", 0.5) * 0.7, -0.4, 0))  # a big prop stands clear of them
    return f"{name} beside {actor['who']}"


# ------------------------------------------------------------------ the setup ("setup" story style)

# Where each setup item sits, relative to the setup's base on the table (the container's floor centre).
SLOTS = {"fish_bowl": (0, 0, 0), "aquarium": (0, 0, 0), "gravel": (0, 0, 0.006), "water_plant": (-0.18, 0.06, 0.03),
         "filter": (0.2, 0.18, 0.22)}


def _key_ease(obj, frame):
    obj.keyframe_insert("location", frame=frame)
    obj.keyframe_insert("scale", frame=frame)


def setup(beat, anchors, roots, beat_i):
    """The beat's setup on the place's table: each item at its slot; an item a build shot adds drops in from 25 cm
    above while it scales up, eased in and out over half a second (auto-clamped curves: no overshoot, no pop). A
    goldfish swims a slow loop in whichever container stands there (near the surface of a bowl: gasping). Adds the
    camera's "@setup" subject (an empty the size of the setup). -> notes for the fulfilment report."""
    base = Vector(anchors.get("table") or (0.0, 1.2, 0.0))
    notes = [] if anchors.get("table") else ["no table here: the setup stands on the floor"]
    items = dict(beat["setup"])
    s, e = beat["start"], beat["end"]
    for name, when in beat["setup"]:
        spec = ASSETS["props"][name]
        kind, key = spec["src"].split(":", 1)
        obj = places.make(key, spec["size"]) if kind == "make" else places.prop(key, (0, 0, 0)) if kind == "ph" else None
        if obj is None:
            raise RuntimeError(f"beat {beat_i}: setup item {name!r} ({spec['src']}) has no asset on this machine")
        rest = base + Vector(SLOTS.get(name, (0.1, -0.05, 0)))
        if name == "goldfish":
            bowl = "aquarium" not in items
            centre, rx, ry = base + Vector((0, 0, 0.17)), (0.04 if bowl else 0.17), (0.03 if bowl else 0.06)
            for f in range(int(s) - 2, int(e) + 3, 4):
                a = (f - s) / FPS * (1.2 if bowl else 0.5)
                obj.location = centre + Vector((math.cos(a) * rx, math.sin(a) * ry, 0.01 * math.sin(a * 3)))
                obj.rotation_euler = (0, 0, a + math.pi / 2)
                obj.keyframe_insert("location", frame=f)
                obj.keyframe_insert("rotation_euler", frame=f)
            rest = None
        if rest is not None:
            obj.location = rest
        if when > 0 and rest is None:  # the fish swims in: it only grows from nothing
            f = int(s + (e - s) * when)
            obj.scale = (0.001, 0.001, 0.001)
            obj.keyframe_insert("scale", frame=f)
            obj.scale = (1, 1, 1)
            obj.keyframe_insert("scale", frame=f + 12)
        elif when > 0:  # built on screen
            f = int(s + (e - s) * when)
            obj.scale = (0.001, 0.001, 0.001)
            obj.location = rest + Vector((0, 0, 0.25))
            _key_ease(obj, s - 2)
            _key_ease(obj, f)
            obj.scale = (1, 1, 1)
            obj.location = rest
            _key_ease(obj, f + 12)
        notes.append(f"{name} {'built at %.1f s' % ((s + (e - s) * when) / FPS) if when else 'in the setup'}")
    if beat["setup"]:
        holder = bpy.data.objects.new("@setup", None)
        bpy.context.scene.collection.objects.link(holder)
        holder.location = base
        # The camera frames the container by its width (a tall frame is narrow) and aims at its middle.
        tall, aim = (1.0, 0.18) if "aquarium" in items else (0.45, 0.11)
        for k, v in {"arm": "", "actions": "", "dim": "h", "height": tall, "length": 0.6, "aim": aim}.items():
            holder[k] = v
        roots["@setup"] = holder
        beat["actors"].append({"who": "@setup", "from": list(base), "to": list(base), "face": -90, "clips": [["idle", 0]]})
    return notes


# ------------------------------------------------------------------ critic (docs/saas/motion-blender.md, "The critic")

BONES = ("Hips", "Head", "LeftHand", "RightHand", "LeftFoot", "RightFoot", "LeftUpLeg", "RightUpLeg")
CAM_LOG = {}  # frame -> (camera position, aim point, lens) of the shot keyed last


def track(beat, roots):
    """Per person, per frame of the beat, the world position of the critic's bones (and the crown of the head). Only
    the roots and armatures are evaluated: the meshes stay hidden, so this costs little."""
    rigs = {w: r for w, r in roots.items() if r.get("mpfb") and r["arm"]}
    shown = [o for r in rigs.values() for o in (r, bpy.data.objects[r["arm"]])]
    for o in shown:
        o.hide_viewport = False
    out, sc = {w: {} for w in rigs}, bpy.context.scene
    for f in range(int(beat["start"]), int(beat["end"])):
        sc.frame_set(f)
        dg = bpy.context.evaluated_depsgraph_get()
        for w, r in rigs.items():
            a = bpy.data.objects[r["arm"]].evaluated_get(dg)
            pts = {b: a.matrix_world @ a.pose.bones[b].head for b in BONES if b in a.pose.bones}
            if "Head" in a.pose.bones:
                pts["Crown"] = a.matrix_world @ a.pose.bones["Head"].tail
            out[w][f] = pts
    for o in shown:
        o.hide_viewport = True
    return out


def project(f, p):
    """``p`` on frame f of the keyed shot as (x, y) in the picture (0-1, y up), or None when behind the camera."""
    pos, target, lens = CAM_LOG[f]
    local = (target - pos).to_track_quat("-Z", "Y").inverted() @ (p - pos)
    if local.z > -1e-3:
        return None
    tv = 18.0 / lens  # the sensor fits the frame's height (sensor_fit AUTO on a tall frame)
    th = tv * FILM["size"][0] / FILM["size"][1]
    return 0.5 + local.x / -local.z / (2 * th), 0.5 + local.y / -local.z / (2 * tv)


def _blocked(face, cam_pos):
    dg = bpy.context.evaluated_depsgraph_get()
    d = cam_pos - face
    dist = d.length
    hit, *_ = bpy.context.scene.ray_cast(dg, face + d.normalized() * 0.15, d.normalized(), distance=max(dist - 0.3, 0.01))
    return hit


def framing(shot, beat, tracks):
    """(share of sampled frames with the subject's face badly framed, the reasons): outside the picture, the top of
    the head cut off, the back turned to a close camera, the set standing between face and lens."""
    who = shot["focus"]
    t = tracks.get(who)
    actor = next(a for a in beat["actors"] if a["who"] == who)
    if not t or shot["size"] not in ("medium", "close", "ecu") or shot["move"] == "reveal":
        return 0.0, []
    frames = [f for f in range(int(shot["start"]), int(shot["end"]), 3) if f in t and "Crown" in t[f] and f in CAM_LOG]
    bad, why = 0, set()
    for f in frames:
        pts = t[f]
        face = (pts["Head"] + pts["Crown"]) / 2
        uv, top = project(f, face), project(f, pts["Crown"])
        problems = []
        if uv is None or not (0.06 < uv[0] < 0.94 and 0.08 < uv[1] < 0.94):
            problems.append("face out of frame")
        elif top and top[1] > 0.99 and shot["size"] != "ecu":
            problems.append("top of the head cut off")
        fwd = (pts["LeftUpLeg"] - pts["RightUpLeg"]).cross(Vector((0, 0, 1)))
        to = CAM_LOG[f][0] - face
        fwd.z = to.z = 0
        if (shot["size"] in ("close", "ecu") and not actor.get("pitch") and fwd.length > 0.05 and to.length > 1e-3
                and fwd.normalized().dot(to.normalized()) < -0.15):
            problems.append("back to the camera")
        if _blocked(face, CAM_LOG[f][0]):
            problems.append("face blocked by the set")
        bad += bool(problems)
        why.update(problems)
    return (bad / len(frames) if frames else 0.0), sorted(why)


def best_framing(cam, shot, beat, roots, tracks):
    """Key the shot's camera, trying other angles when the face is badly framed (other side, more frontal, one size
    wider): the first that frames it well, else the least bad. -> (shot as keyed, its framing report)."""
    az = shot.get("azimuth", 28)
    wider = {"ecu": "close", "close": "medium", "medium": "wide", "wide": "wide"}[shot["size"]]
    tried = []
    for name, change in (("as planned", {}), ("other side", {"azimuth": -az}), ("more frontal", {"azimuth": az * 0.35}),
                         ("one size wider", {"size": wider}), ("other side, wider", {"azimuth": -az, "size": wider})):
        cand = {**shot, **change}
        CAM_LOG.clear()
        cam.animation_data_clear()
        cam.data.animation_data_clear()
        key_camera(cam, cand, beat, roots)
        share, why = framing(cand, beat, tracks)
        tried.append((share, name, cand, why))
        if share <= 0.15:
            break
    share, name, cand, why = min(tried, key=lambda x: x[0])
    first = tried[0]
    if cand is not tried[-1][2]:  # the camera holds the last try: key the chosen one again
        CAM_LOG.clear()
        cam.animation_data_clear()
        cam.data.animation_data_clear()
        key_camera(cam, cand, beat, roots)
    return cand, {"bad": round(first[0], 2), "why": first[3], "fix": name if name != "as planned" else "",
                  "bad_after": round(share, 2), "why_after": why}


def _median(xs):
    s = sorted(xs)
    return s[len(s) // 2] if s else 0.0


def motion(shot, beat, tracks):
    """Per person in the shot: pose pops (the whole body jumping between two frames far more than around them),
    root jumps (teleports) and foot sliding (a planted foot moving along the ground)."""
    out, frames = [], range(int(shot["start"]), int(shot["end"]))
    for actor in beat["actors"]:
        t = tracks.get(actor["who"])
        if not t:
            continue
        pose, hips = [], []
        for f in frames[1:]:
            a, b = t.get(f - 1), t.get(f)
            if not a or not b:
                continue
            rel = [((b[n] - b["Hips"]) - (a[n] - a["Hips"])).length for n in ("Head", "LeftHand", "RightHand",
                                                                               "LeftFoot", "RightFoot") if n in a]
            pose.append((f, sum(rel) / max(len(rel), 1)))
            hips.append((f, (b["Hips"] - a["Hips"]).length))
        ds = [d for _, d in pose]
        pops = [f for i, (f, d) in enumerate(pose) if d > 0.05 and d > 3.5 * _median(ds[max(0, i - 6):i + 7])]
        hs = [d for _, d in hips]
        jumps = [f for f, d in hips if d > 0.2 and d > 3 * _median(hs)]
        slide = 0.0
        if not actor.get("pitch"):
            planted = moving = 0
            for foot in ("LeftFoot", "RightFoot"):
                zs = [t[f][foot].z for f in frames if f in t and foot in t[f]]
                floor = min(zs) if zs else 0
                for f in frames[1:]:
                    a, b = t.get(f - 1, {}).get(foot), t.get(f, {}).get(foot)
                    if a and b and a.z < floor + 0.04 and b.z < floor + 0.04:
                        planted += 1
                        moving += Vector((b.x - a.x, b.y - a.y)).length * FPS > 0.45
            slide = moving / planted if planted else 0.0
        out.append({"who": actor["who"], "pops": pops, "jumps": jumps, "slide": round(slide, 2)})
    return out


def footsteps(shot, beat, tracks):
    """Each foot's landing in the shot as (seconds, pan -1..1, gain): the sound designer's footsteps."""
    out = []
    for actor in beat["actors"]:
        t = tracks.get(actor["who"])
        if not t or actor.get("pitch"):
            continue
        for foot in ("LeftFoot", "RightFoot"):
            zs = [p[foot].z for p in t.values() if foot in p]
            floor, up = (min(zs) if zs else 0), False
            for f in range(int(shot["start"]), int(shot["end"])):
                p = t.get(f, {}).get(foot)
                if p is None or f not in CAM_LOG:
                    continue
                if p.z > floor + 0.05:
                    up = True
                elif up and p.z < floor + 0.03:
                    up = False
                    uv = project(f, p)
                    dist = (CAM_LOG[f][0] - p).length
                    out.append((round(f / FPS, 3), round(max(-1, min(1, (uv[0] - 0.5) * 2)) if uv else 0, 2),
                                round(max(0.2, min(1.0, 4.0 / max(dist, 0.1))), 2)))
    return out


def exposure(frames, f0, f1):
    """Per rendered frame (every second one) its mean brightness and shares of clipped white and crushed black;
    -> (problem or "", mean brightness, frame of a flash or None)."""
    import numpy as np
    rows = []
    for f in range(f0, f1 + 1, 2):
        img = bpy.data.images.load(os.path.join(frames, f"{f:05d}.png"), check_existing=False)
        px = np.empty(len(img.pixels), dtype=np.float32)
        img.pixels.foreach_get(px)
        bpy.data.images.remove(img)
        y = px.reshape(-1, 4)[::16, :3] @ np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
        rows.append((f, float(y.mean()), float((y > 0.97).mean()), float((y < 0.03).mean())))
    mean = sum(r[1] for r in rows) / len(rows)
    white, black = max(r[2] for r in rows), max(r[3] for r in rows)
    flash = next((b[0] for a, b in zip(rows, rows[1:]) if abs(b[1] - a[1]) > 0.18), None)
    problem = "blown out" if mean > 0.75 or white > 0.25 else "too dark" if mean < 0.09 or black > 0.5 else ""
    return problem, round(mean, 3), flash


# ------------------------------------------------------------------ main

def render_beat(beat_i, beat, frames, report):
    clear()
    mode = engine_setup(report["samples"], FILM["size"])
    anchors = places.build(beat["place"], {**ASSETS, "models": list(MODELS)}, instance)
    roots, done = {}, []
    for actor in beat["actors"]:
        cast = FILM["cast"][actor["cast"]]
        root = instance(cast["model"], cast["size"], cast["dim"])
        roots[actor["who"]] = root
        first, notes = actor["clips"][0][0], []
        if cast["dim"] == "h" and first in ("sit", "lie"):
            spot = (anchors.get(first) or [None]).pop(0) if anchors.get(first) else None
            if spot:  # the chair or bed of this place
                actor.update({"from": list(spot[:3]), "to": list(spot[:3]), "face": spot[3]})
            else:
                notes.append(f"no {'seat' if first == 'sit' else 'bed'} here: on the floor")
            if first == "lie":
                actor.update(pitch=-90, aim_scale=0.0)
        if cast["dim"] == "h" and (first == "swim" or beat["place"] == "sky"):  # people swim and fall lying flat
            actor["pitch"] = 80 if first == "swim" else 60
        for action, _ in actor["clips"]:
            clip = clip_action(root, action)
            if root.get("mpfb") and (clip is None or clip.name.split("|")[-1].split(".")[0].lower() not in
                                     {c.lower() for c in (action, *CLIPS.get(action, []))}):
                raise RuntimeError(f"beat {beat_i}: {actor['who']} has no clip for {action!r}")
        smooth = [c.get("blend") for c in FILM.get("only", {}).get(str(beat_i), {}).values() if c.get("blend")]
        if smooth:  # the critic saw a pose pop in this beat: longer blends on the re-render
            actor["blend"] = max(smooth)
        animate(root, actor, beat["start"], beat["end"])
        if root.get("mpfb"):
            people.face(root, actor["clips"], actor.get("expressions", []), beat["start"], beat["end"], FPS,
                        FILM.get("words", []))
        notes += [_prop(p, root, actor, anchors, beat_i, beat["place"]) for p in actor.get("props", [])]
        done.append({"who": actor["who"], "clips": [c for c, _ in actor["clips"]],
                     "expressions": [x for x, _ in actor.get("expressions", [])], "notes": notes})
    built = setup(beat, anchors, roots, beat_i) if beat.get("setup") else []
    report["fulfilled"].append({"beat": beat_i, "place": beat["place"], "actors": done, "setup": built})
    for root in roots.values():  # people out of the camera's line-of-sight test (render visibility is separate)
        if root["dim"] == "h":
            for o in [root, *root.children_recursive]:
                o.hide_viewport = True
    bpy.ops.object.camera_add()
    cam = bpy.context.object
    bpy.context.scene.camera = cam
    cam.data.sensor_fit = "AUTO"
    cam.data.sensor_width = 36
    cam.data.clip_start, cam.data.clip_end = 0.05, 2000
    sc = bpy.context.scene
    tracks = track(beat, roots)
    only = FILM.get("only", {}).get(str(beat_i))  # a re-render: just these shots, with the critic's changes
    base = sc.view_settings.exposure
    for k, planned in enumerate(beat["shots"]):
        if only is not None and str(k) not in only:
            continue
        change = (only or {}).get(str(k), {})
        shot, framed = best_framing(cam, {**planned, **{x: v for x, v in change.items() if x != "exposure"}}, beat,
                                    roots, tracks)
        sc.frame_start, sc.frame_end = int(shot["start"]), int(shot["end"]) - 1
        sc.render.filepath = os.path.join(frames, "#####")
        lift, samples, light = change.get("exposure", 0.0), report["samples"], None
        for attempt in range(3):  # the critic's exposure check: a blown or murky shot renders again, corrected
            sc.view_settings.exposure = base + lift
            sc.cycles.samples = samples
            t = time.time()
            bpy.ops.render.render(animation=True)
            n = sc.frame_end - sc.frame_start + 1
            spf = (time.time() - t) / max(n, 1)
            problem, mean, flash = exposure(frames, sc.frame_start, sc.frame_end)
            light = {"problem": problem, "mean": mean, "flash": flash, "lift": round(lift, 2), "renders": attempt + 1}
            if attempt == 2 or not (problem or flash):
                break
            if problem:
                lift += max(-2.0, min(2.0, math.log2(0.42 / max(mean, 0.02))))
            else:
                samples *= 2  # a one-frame flash is the denoiser's: more samples settle it
        sc.view_settings.exposure = base
        report["shots"].append({"start": sc.frame_start, "frames": n, "sec_per_frame": round(spf, 3),
                                "samples": report["samples"], "place": beat["place"], "move": shot["move"],
                                "size": shot["size"], "shows": shot.get("shows", "")})
        report["critic"].append({"beat": beat_i, "shot": k, "start": sc.frame_start, "end": sc.frame_end,
                                 "size": shot["size"], "azimuth": shot.get("azimuth"), "framing": framed,
                                 "motion": motion(shot, beat, tracks), "exposure": light})
        report["steps"] += [[t_, pan, gain, beat["place"]] for t_, pan, gain in footsteps(shot, beat, tracks)]
        print(f"@@shot {sc.frame_start}-{sc.frame_end} {beat['place']} {shot['move']} {spf:.2f}s/frame "
              f"framing {framed['bad']}->{framed['bad_after']} {framed['fix']} light {light}", flush=True)
        if spf > FILM["budget_sec_per_frame"] and report["samples"] > 8:  # the shot budget: fewer samples next shot
            report["samples"] = max(8, report["samples"] // 2)
    report["device"] = mode


def main():
    frames = FILM["frames"]
    os.makedirs(frames, exist_ok=True)
    report = {"size": FILM["size"], "samples": FILM["samples"], "shots": [], "fulfilled": [], "people_seconds": 0.0,
              "critic": [], "steps": []}
    t = time.time()
    presets = sorted({c["model"][5:] for c in FILM["cast"].values() if c["model"].startswith("mpfb:")})
    if presets:
        people.enable(ASSETS)
        for preset in presets:
            path = os.path.join(FILM["people_cache"], f"{preset}.blend")
            if not os.path.isfile(path):
                clear()
                bpy.context.scene.render.fps = FPS
                people.build(preset, ASSETS, path, FPS)
                print(f"@@person {preset} built in {time.time() - t:.0f} s", flush=True)
    report["people_seconds"] = round(time.time() - t, 1)
    for i, beat in enumerate(FILM["beats"]):
        if "only" not in FILM or str(i) in FILM["only"]:
            render_beat(i, beat, frames, report)
    report["seconds"] = round(time.time() - t, 1)
    json.dump(report, open(os.path.join(frames, FILM.get("report", "render.json")), "w"), indent=1)


main()
