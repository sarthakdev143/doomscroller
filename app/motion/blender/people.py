"""Semi-realistic people for the story3d film (Blender only): MPFB (MakeHuman for Blender) builds the body, skin,
eyes, hair and clothes, the CMU motion-capture rig ("cmu_mb") and the face's shape keys (ARKit face units for
expressions, Microsoft visemes for speech); CMU takes (BVH) are retargeted onto the rig by bone direction.

A person is built once per job and kept in <people_cache>/<preset>.blend; each beat appends it.
"""
import importlib
import math
import os
import sys

import bpy
from mathutils import Matrix, Vector

MODULE = "bl_ext.user_default.mpfb"
# name: (macro values, skin, hair names in order of preference, clothes names per slot, clothes colour or None)
PRESETS = {  # the cast kinds story.py offers the writer
    "woman": ({"gender": 0.0, "age": 0.45, "muscle": 0.5, "weight": 0.45, "height": 0.45, "caucasian": 0.6,
               "asian": 0.3, "african": 0.1}, "young_caucasian_female", ["toigo_blunt_bob", "bob02", "bob"],
              [["female_casualsuit01", "casualsuit"], ["toigo_ballet_flats", "shoes01"]], None),
    "woman_formal": ({"gender": 0.0, "age": 0.4, "muscle": 0.45, "weight": 0.4, "height": 0.55, "caucasian": 0.9,
                      "asian": 0.05, "african": 0.05}, "young_caucasian_female",
                     ["rehmanpolanski_hair_bun_brown", "bun", "ponytail01"],
                     [["female_elegantsuit01", "elegantsuit"], ["toigo_ballet_flats", "shoes01"]], None),
    "woman_athletic": ({"gender": 0.0, "age": 0.5, "muscle": 0.6, "weight": 0.4, "height": 0.55, "caucasian": 0.5,
                        "asian": 0.2, "african": 0.3}, "young_african_female", ["ponytail01", "bun", "braid"],
                       [["female_sportsuit01", "sportsuit"]], (0.02, 0.03, 0.05)),
    "man": ({"gender": 1.0, "age": 0.5, "muscle": 0.6, "weight": 0.5, "height": 0.6, "caucasian": 0.4, "asian": 0.2,
             "african": 0.4}, "young_african_male", ["short02", "short"],
            [["male_casualsuit02", "casualsuit"], ["shoes02", "shoes"]], None),
    "man_formal": ({"gender": 1.0, "age": 0.6, "muscle": 0.5, "weight": 0.55, "height": 0.6, "caucasian": 0.8,
                    "asian": 0.1, "african": 0.1}, "young_caucasian_male", ["short04", "short01"],
                   [["male_elegantsuit01", "elegantsuit"], ["shoes01", "shoes"]], None),
    "man_worker": ({"gender": 1.0, "age": 0.55, "muscle": 0.65, "weight": 0.55, "height": 0.6, "caucasian": 0.5,
                    "asian": 0.3, "african": 0.2}, "young_asian_male", ["short01", "short"],
                   [["male_worksuit01", "worksuit"], ["shoes03", "shoes"]], None),
}
GENDERED_SKIN = {0.0: "young_caucasian_female", 1.0: "young_caucasian_male"}
EXPRESSIONS = {  # ARKit face units per expression the shot plan may ask for (story.EXPRESSIONS)
    "neutral": {"mouthSmileLeft": 0.1, "mouthSmileRight": 0.1},
    "smile": {"mouthSmileLeft": 0.75, "mouthSmileRight": 0.75, "cheekSquintLeft": 0.35, "cheekSquintRight": 0.35,
              "eyeSquintLeft": 0.2, "eyeSquintRight": 0.2},
    "shock": {"jawOpen": 0.45, "eyeWideLeft": 0.9, "eyeWideRight": 0.9, "browInnerUp": 0.9, "browOuterUpLeft": 0.7,
              "browOuterUpRight": 0.7, "mouthFunnel": 0.25},
    "fear": {"jawOpen": 0.3, "eyeWideLeft": 0.8, "eyeWideRight": 0.8, "browInnerUp": 1.0, "mouthStretchLeft": 0.5,
             "mouthStretchRight": 0.5},
    "sad": {"mouthFrownLeft": 0.7, "mouthFrownRight": 0.7, "browInnerUp": 0.7, "mouthPressLeft": 0.3,
            "mouthPressRight": 0.3},
    "tired": {"eyeBlinkLeft": 0.45, "eyeBlinkRight": 0.45, "browInnerUp": 0.3, "mouthFrownLeft": 0.2,
              "mouthFrownRight": 0.2, "jawOpen": 0.05},
    "asleep": {"eyeBlinkLeft": 1.0, "eyeBlinkRight": 1.0, "jawOpen": 0.05},
    "pain": {"eyeSquintLeft": 0.7, "eyeSquintRight": 0.7, "browDownLeft": 0.8, "browDownRight": 0.8,
             "mouthStretchLeft": 0.5, "mouthStretchRight": 0.5, "noseSneerLeft": 0.4, "noseSneerRight": 0.4,
             "jawOpen": 0.15},
}
# Letters to Microsoft visemes, the first group that matches wins.
VISEMES = [("ch|sh", "sh_ch_jh_zh_16"), ("th", "th_dh_17"), ("oo|u|w", "w_uw_07"), ("o", "ow_08"), ("a", "aa_02"),
           ("e", "ey_eh_uh_04"), ("i|y", "y_iy_ih_ix_06"), ("m|b|p", "p_b_m_21"), ("f|v", "f_v_18"),
           ("t|d|n", "d_t_n_19"), ("k|g|c|q", "k_g_ng_20"), ("s|z|x", "s_z_15"), ("l", "l_14"), ("r", "r_13")]


def _mpfb(path, name):
    for mod in list(sys.modules):
        if mod.endswith(path):
            return getattr(importlib.import_module(mod), name)
    raise ImportError(path)


def enable(assets):
    """MPFB on, installed from the cached zip and its asset packs the first time on this machine."""
    try:
        bpy.ops.preferences.addon_enable(module=MODULE)
        _mpfb("mpfb.services.humanservice", "HumanService")
    except Exception:  # noqa: BLE001 - not installed yet
        bpy.ops.extensions.package_install_files(filepath=assets["mpfb"], repo="user_default", enable_on_install=True)
        bpy.ops.preferences.addon_enable(module=MODULE)
    loc = _mpfb("mpfb.services.locationservice", "LocationService")
    marker = os.path.join(loc.get_user_data(), "story3d_packs.txt")
    have = open(marker).read().split() if os.path.isfile(marker) else []
    for pack in assets["mpfb_packs"]:
        if os.path.basename(pack) not in have:
            bpy.ops.mpfb.load_pack(filepath=pack)
            have.append(os.path.basename(pack))
    open(marker, "w").write("\n".join(have))


def _pick(asset_service, subdir, words):
    """The first installed asset (.mhclo) whose name contains one of ``words`` (in order), else any."""
    names = sorted(str(p) for p in asset_service.list_mhclo_assets(asset_subdir=subdir))
    for w in words:  # an exact name first: "male_casualsuit02" is also inside "female_casualsuit02"
        hit = [n for n in names if os.path.basename(n).lower() == f"{w}.mhclo"]
        hit = hit or [n for n in names if w in os.path.basename(n).lower()]
        if hit:
            return hit[0]
    return names[0] if names else None


def build(preset, assets, path, fps):
    """One person: MPFB body, skin, eyes, brows, lashes, teeth, hair, clothes, the cmu_mb rig, face shape keys, and
    every motion-capture clip as an action "<preset>|<action>". Saved to ``path`` with a root empty."""
    hs = _mpfb("mpfb.services.humanservice", "HumanService")
    ts = _mpfb("mpfb.services.targetservice", "TargetService")
    asv = _mpfb("mpfb.services.assetservice", "AssetService")
    face = _mpfb("mpfb.services.faceservice", "FaceService")
    props = _mpfb("mpfb.entities.objectproperties", "HumanObjectProperties")
    macros, skin, hair_words, clothes, colour = PRESETS[preset]
    before = set(bpy.data.objects)
    body = hs.create_human()
    for k, v in macros.items():
        props.set_value(k, v, entity_reference=body)
    ts.reapply_macro_details(body)
    rig = hs.add_builtin_rig(body, "cmu_mb")
    skin_path = asv.find_asset_absolute_path(f"{skin}.mhmat", asset_subdir="skins") or asv.find_asset_absolute_path(
        f"{GENDERED_SKIN[round(macros['gender'])]}.mhmat", asset_subdir="skins")
    hs.set_character_skin(skin_path, body, skin_type="ENHANCED")
    for subdir, fname, kind in (("eyes", "high-poly.mhclo", "Eyes"), ("eyebrows", "eyebrow001.mhclo", "Eyebrows"),
                                ("eyelashes", "eyelashes01.mhclo", "Eyelashes"), ("teeth", "teeth_base.mhclo", "Teeth"),
                                ("tongue", "tongue01.mhclo", "Tongue")):
        p = asv.find_asset_absolute_path(fname, asset_subdir=subdir) or _pick(asv, subdir, [""])
        if p:
            hs.add_mhclo_asset(p, body, asset_type=kind)
    hair = _pick(asv, "hair", hair_words)
    if hair:
        hs.add_mhclo_asset(hair, body, asset_type="Hair")
    worn = set(bpy.data.objects)
    for words in clothes:
        p = _pick(asv, "clothes", words)
        if p:
            hs.add_mhclo_asset(p, body, asset_type="Clothes")
    worn = [o for o in bpy.data.objects if o not in worn and o.type == "MESH"]
    try:
        face.load_targets(body, load_microsoft_visemes=True, load_arkit_faceunits=True)
        face.interpolate_targets(body)
    except Exception as exc:  # noqa: BLE001 - a face that cannot move is better than no person
        print(f"@@face targets failed for {preset}: {exc}", flush=True)
    for o in worn if colour else ():  # the diver's clothes go near black and a little glossy: a wetsuit
        for slot in o.material_slots:
            p = slot.material and slot.material.node_tree and slot.material.node_tree.nodes.get("Principled BSDF")
            if p:
                p.inputs["Base Color"].default_value = (*colour, 1)
                p.inputs["Roughness"].default_value = 0.35
                for link in list(p.inputs["Base Color"].links):
                    slot.material.node_tree.links.remove(link)
    root = bpy.data.objects.new(f"{preset}_root", None)
    bpy.context.scene.collection.objects.link(root)
    rig.parent = root
    bpy.context.scene.render.fps = fps
    for action, clip in assets["mocap"].items():
        # only a fall keeps its forward travel: a startle or a pick-up that wandered off would leave the frame
        retarget(rig, clip["bvh"], clip["from"], clip["to"], f"{preset}|{action}", fps, action == "fall",
                 loop=not clip.get("once") and action != "fall")
    for act in bpy.data.actions:
        act.use_fake_user = True
    objs = {root, *[o for o in bpy.data.objects if o not in before]}
    os.makedirs(os.path.dirname(path), exist_ok=True)
    bpy.data.libraries.write(path, objs | set(bpy.data.actions), fake_user=True)


def _hierarchy(arm):
    out, todo = [], [b for b in arm.data.bones if b.parent is None]
    while todo:
        b = todo.pop(0)
        out.append(b)
        todo.extend(b.children)
    return out


def _facing(heads):
    """The horizontal way a skeleton faces, from its hip joints (left minus right, crossed with up)."""
    left = heads["LeftUpLeg"] - heads["RightUpLeg"]
    f = left.cross(Vector((0, 0, 1)))
    f.z = 0
    return f.normalized()


def retarget(dst, bvh, t0, t1, name, fps, travel, loop=False):
    """The BVH take's seconds [t0, t1] onto ``dst`` as action ``name``. Each bone keeps its source's world direction
    relative to a T-pose reference (the destination's bones turned to the source's rest directions); the clip is
    turned to face the destination's front; hips keep their height (scaled to the destination), and their forward
    travel only when ``travel`` (a fall), so a looped walk stays on the path the scene gives it. A ``loop`` clip's
    last half second is cross-faded into its first, so repeating it never snaps the pose; the action's "speed" is
    the take's forward travel in metres a second (unscaled rig), so a walk can be played at its path's pace."""
    before = set(bpy.data.objects)
    bpy.ops.import_anim.bvh(filepath=bvh, use_fps_scale=True, update_scene_fps=False, update_scene_duration=False,
                            rotate_mode="NATIVE")
    src = next(o for o in bpy.data.objects if o not in before and o.type == "ARMATURE")
    sc = bpy.context.scene
    f0, f1 = 1 + round(t0 * fps), 1 + round(t1 * fps)
    names = [b.name for b in _hierarchy(dst)]
    # The source in world space (the importer turns its Y-up armature object); the destination rig sits at the origin.
    sw, sm = src.matrix_world.to_quaternion().to_matrix(), src.matrix_world.copy()
    srest = {b.name: sw @ b.matrix_local.to_3x3() for b in src.data.bones}
    drest = {b.name: b.matrix_local for b in dst.data.bones}
    common = [n for n in names if n in srest]
    pose_heads = []
    for f in range(f0, f1 + 1, max(1, (f1 - f0) // 8)):
        sc.frame_set(f)
        pose_heads.append(_facing({n: sm @ src.pose.bones[n].head for n in ("LeftUpLeg", "RightUpLeg")}))
    f_clip = sum(pose_heads, Vector()).normalized()
    f_rest = _facing({n: sm @ src.data.bones[n].head_local for n in ("LeftUpLeg", "RightUpLeg")})
    f_dst = _facing({n: drest[n].translation for n in ("LeftUpLeg", "RightUpLeg")})

    def turn(a, b):  # the rotation about Z taking direction a to direction b
        return Matrix.Rotation(math.atan2(b.y, b.x) - math.atan2(a.y, a.x), 3, "Z")
    w = turn(f_rest, f_dst)  # the source rest skeleton turned to face as the destination does
    w_clip = turn(w @ f_clip, f_dst)  # then the clip turned so the body faces front (takes face either way)
    # The destination in the source's rest pose: each bone turned so its direction matches the source bone's.
    dref = {}
    for n in common:
        d_dir = drest[n].to_3x3().col[1].normalized()
        s_dir = (w @ srest[n].col[1]).normalized()
        dref[n] = d_dir.rotation_difference(s_dir).to_matrix() @ drest[n].to_3x3()
    hips = "Hips"
    sc.frame_set(1)  # the T-pose the converter put on frame one: the source's standing hip height
    hz = (sm @ src.pose.bones[hips].head).z
    k = drest[hips].translation.z / max(hz, 1e-6)
    sc.frame_set(f0)
    h0 = sm @ src.pose.bones[hips].head
    for pb in dst.pose.bones:
        pb.rotation_mode = "QUATERNION"
    keys = {n: [] for n in names}
    locs = []
    for f in range(f0, f1 + 1):
        sc.frame_set(f)
        m = {}
        for b in _hierarchy(dst):
            n, p = b.name, b.parent.name if b.parent else None
            r = drest[n].to_3x3()
            if n in dref:
                s = sw @ src.pose.bones[n].matrix.to_3x3()
                m[n] = w_clip @ w @ s @ srest[n].inverted() @ w.inverted() @ dref[n]
            else:
                m[n] = (m[p] @ drest[p].to_3x3().inverted() @ r) if p else r
            local = (r.inverted() @ drest[p].to_3x3() @ m[p].inverted() @ m[n]) if p else r.inverted() @ m[n]
            q = local.to_quaternion()
            if keys[n] and keys[n][-1].dot(q) < 0:
                q.negate()
            keys[n].append(q)
        head = sm @ src.pose.bones[hips].head
        delta = Vector((0, 0, (head.z - hz) * k))
        if travel:
            delta += w_clip @ w @ Vector(((head.x - h0.x) * k, (head.y - h0.y) * k, 0))
        locs.append(drest[hips].to_3x3().inverted() @ delta)
    travelled = Vector(((head.x - h0.x) * k, (head.y - h0.y) * k, 0)).length
    n_frames = f1 - f0 + 1
    blend = min(round(fps * 0.5), n_frames // 3) if loop else 0
    if blend:  # frame i of the first `blend` becomes tail i faded into head i; the tail itself is dropped
        for qs in keys.values():
            for i in range(blend):
                tail = qs[n_frames - blend + i].copy()
                if tail.dot(qs[i]) < 0:
                    tail.negate()
                qs[i] = tail.slerp(qs[i], (i + 1) / blend)
            del qs[n_frames - blend:]
        for i in range(blend):
            locs[i] = locs[n_frames - blend + i].lerp(locs[i], (i + 1) / blend)
        del locs[n_frames - blend:]
        n_frames -= blend
    act = bpy.data.actions.new(name)
    act["speed"] = travelled / max((f1 - f0) / fps, 1e-3)
    for n, qs in keys.items():
        for i in range(4):
            fc = act.fcurves.new(f'pose.bones["{n}"].rotation_quaternion', index=i, action_group=n)
            fc.keyframe_points.add(n_frames)
            fc.keyframe_points.foreach_set("co", [c for j, q in enumerate(qs) for c in (j + 1, q[i])])
    for i in range(3):
        fc = act.fcurves.new(f'pose.bones["{hips}"].location', index=i, action_group=hips)
        fc.keyframe_points.add(n_frames)
        fc.keyframe_points.foreach_set("co", [c for j, v in enumerate(locs) for c in (j + 1, v[i])])
    for fc in act.fcurves:
        fc.update()
    act.use_fake_user = True
    src_act = src.animation_data.action if src.animation_data else None
    bpy.data.objects.remove(src, do_unlink=True)
    if src_act:
        bpy.data.actions.remove(src_act)


def append(preset, path):
    """The saved person into this scene; -> its root empty (custom props as scene.instance sets them)."""
    with bpy.data.libraries.load(path) as (src, dst):
        dst.objects = list(src.objects)
        dst.actions = [a for a in src.actions if a.startswith(f"{preset}|")]
    root = None
    for o in dst.objects:
        bpy.context.scene.collection.objects.link(o)
        if o.name.startswith(f"{preset}_root"):
            root = o
    return root, [a.name for a in dst.actions]


def _keys(root):
    """Every shape key block of the person's meshes, by name (lists: the body and the meshes fitted to it)."""
    out = {}
    for o in root.children_recursive:
        if o.type == "MESH" and o.data.shape_keys:
            for kb in o.data.shape_keys.key_blocks:
                out.setdefault(kb.name, []).append(kb)
    return out


def _set(blocks, name, value, frame):
    for kb in blocks.get(name, []):
        kb.value = value
        kb.keyframe_insert("value", frame=frame)


def face(root, actions, expressions, start, end, fps, words):
    """The face over a beat: the shot plan's expressions, each eased in over 6 frames from the one before, a blink
    every ~3 s unless the eyes are already set (tired, asleep), and while the "talk" clip plays the mouth shaped per
    letter group of each narrated word."""
    blocks = _keys(root)
    if not blocks:
        return
    units = {u for e in EXPRESSIONS.values() for u in e}
    span, prev = end - start, None
    for name, at in expressions or [["neutral", 0.0]]:
        f = int(start + span * at)
        expr = EXPRESSIONS.get(name, EXPRESSIONS["neutral"])
        for u in units:
            if prev is not None:
                _set(blocks, u, prev.get(u, 0.0), f)
            _set(blocks, u, expr.get(u, 0.0), f + (6 if prev is not None else 0))
        prev = expr
    if not any("eyeBlinkLeft" in EXPRESSIONS.get(n, {}) for n, _ in expressions or []):
        for f in range(int(start) + 20, int(end), int(fps * 3.1)):
            for side in ("eyeBlinkLeft", "eyeBlinkRight"):
                _set(blocks, side, 0.0, f)
                _set(blocks, side, 1.0, f + 2)
                _set(blocks, side, 0.0, f + 5)
    talking = [(start + span * at, start + span * (actions[k + 1][1] if k + 1 < len(actions) else 1.0))
               for k, (a, at) in enumerate(actions) if a == "talk"]
    if not talking:
        return
    words = [w for w in words if any(t0 <= w["start"] * fps < t1 for t0, t1 in talking)]
    vis = [v for _, v in VISEMES]
    for w in words:
        a, b = w["start"] * fps, w["end"] * fps
        letters = [c for c in w["text"].lower() if c.isalpha()]
        groups = [letters[i:i + 2] for i in range(0, len(letters), 2)][:4] or [["a"]]
        step = (b - a) / len(groups)
        for i, g in enumerate(groups):
            s = "".join(g)
            v = next((name for pat, name in VISEMES if any(p in s for p in pat.split("|"))), "aa_02")
            mid = a + step * (i + 0.5)
            for other in vis:
                _set(blocks, other, 0.0, int(a + step * i))
            _set(blocks, v, 0.85, int(mid))
            _set(blocks, "jawOpen", 0.25 if v in ("aa_02", "ow_08", "ey_eh_uh_04") else 0.08, int(mid))
        for other in vis:
            _set(blocks, other, 0.0, int(b) + 1)
        _set(blocks, "jawOpen", 0.0, int(b) + 1)

