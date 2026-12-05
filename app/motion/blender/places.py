"""The story3d film's places (Blender only): procedural ground and shells dressed with Poly Haven props and
ambientCG PBR materials by a kit-bash layout per place, the light (HDRI, sun, fills), the underwater effects
(deep-blue volume with sun shafts, projected caustics, marine snow) and a colour grade per place (compositor).
``build(place, assets, models, instance)`` is the entry point; ``instance`` imports a cast model (scene.py's).
"""
import math
import os

import bpy

A = {}  # the film's fetched assets (film3d.fetch_assets), set by build()


def rng(seed):
    state = [seed * 2654435761 % 2**32 or 1]

    def r():
        state[0] = (1103515245 * state[0] + 12345) % 2**31
        return state[0] / 2**31
    return r


# ------------------------------------------------------------------ materials

def mat(name, color, rough=0.6, metal=0.0, emit=None, strength=0.0):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    p = m.node_tree.nodes["Principled BSDF"]
    p.inputs["Base Color"].default_value = (*color, 1)
    p.inputs["Roughness"].default_value = rough
    p.inputs["Metallic"].default_value = metal
    if emit:
        p.inputs["Emission Color"].default_value = (*emit, 1)
        p.inputs["Emission Strength"].default_value = strength
    return m


def pbr(key, tile=2.0, fallback=(0.5, 0.5, 0.5), tint=None):
    """An ambientCG material (colour, roughness, GL normal) mapped in world metres, ``tile`` metres a repeat, box
    projected so walls and floors both read; a flat ``fallback`` colour when the maps are missing."""
    folder = A.get("ambientcg", {}).get(key)
    m = mat(key, fallback, 0.8)
    if not folder or not os.path.isdir(folder):
        return m
    nt = m.node_tree
    p = nt.nodes["Principled BSDF"]
    geo = nt.nodes.new("ShaderNodeNewGeometry")
    mp = nt.nodes.new("ShaderNodeMapping")
    mp.inputs["Scale"].default_value = (1 / tile,) * 3
    nt.links.new(geo.outputs["Position"], mp.inputs["Vector"])
    files = {f.split("_")[-1].split(".")[0]: os.path.join(folder, f) for f in os.listdir(folder) if f.endswith(".jpg")}

    def tex(kind, data):
        if kind not in files:
            return None
        t = nt.nodes.new("ShaderNodeTexImage")
        t.image = bpy.data.images.load(files[kind], check_existing=True)
        t.image.colorspace_settings.name = "Non-Color" if data else "sRGB"
        t.projection, t.projection_blend = "BOX", 0.3
        nt.links.new(mp.outputs["Vector"], t.inputs["Vector"])
        return t
    col = tex("Color", False)
    if col:
        if tint:
            mix = nt.nodes.new("ShaderNodeMix")
            mix.data_type, mix.blend_type = "RGBA", "MULTIPLY"
            mix.inputs["Factor"].default_value = 1.0
            mix.inputs[7].default_value = (*tint, 1)
            nt.links.new(col.outputs["Color"], mix.inputs[6])
            nt.links.new(mix.outputs[2], p.inputs["Base Color"])
        else:
            nt.links.new(col.outputs["Color"], p.inputs["Base Color"])
    rough = tex("Roughness", True)
    if rough:
        nt.links.new(rough.outputs["Color"], p.inputs["Roughness"])
    nor = tex("NormalGL", True)
    if nor:
        nm = nt.nodes.new("ShaderNodeNormalMap")
        nt.links.new(nor.outputs["Color"], nm.inputs["Color"])
        nt.links.new(nm.outputs["Normal"], p.inputs["Normal"])
    return m


def noise_mat(name, a, b, scale=0.4, rough=0.85, bump=0.4):
    """Two colours mixed by noise, with matching bump (skin of animals, water surface)."""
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


def animal_skin(name, back, belly):
    """Countershading: a dark back fading to a light belly by the surface's facing (world normal), with a fine
    mottled bump, so smoothed low-poly animals read as skin rather than plastic."""
    m = mat(name, back, 0.45)
    nt = m.node_tree
    p = nt.nodes["Principled BSDF"]
    geo = nt.nodes.new("ShaderNodeNewGeometry")
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].position, ramp.color_ramp.elements[0].color = 0.25, (*belly, 1)
    ramp.color_ramp.elements[1].position, ramp.color_ramp.elements[1].color = 0.6, (*back, 1)
    mr = nt.nodes.new("ShaderNodeMapRange")
    mr.inputs["From Min"].default_value, mr.inputs["From Max"].default_value = -1.0, 1.0
    n = nt.nodes.new("ShaderNodeTexNoise")
    n.inputs["Scale"].default_value = 60
    n.inputs["Detail"].default_value = 6
    bp = nt.nodes.new("ShaderNodeBump")
    bp.inputs["Strength"].default_value = 0.12
    nt.links.new(geo.outputs["Normal"], sep.inputs["Vector"])
    nt.links.new(sep.outputs["Z"], mr.inputs["Value"])
    nt.links.new(mr.outputs["Result"], ramp.inputs["Fac"])
    nt.links.new(ramp.outputs["Color"], p.inputs["Base Color"])
    nt.links.new(n.outputs["Fac"], bp.inputs["Height"])
    nt.links.new(bp.outputs["Normal"], p.inputs["Normal"])
    return m


# ------------------------------------------------------------------ geometry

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


_PROPS = {}  # this beat's imported Poly Haven models: id -> collection


def prop(key, loc, yaw=0.0, scale=1.0):
    """A Poly Haven model (real-world size) at ``loc`` turned ``yaw`` degrees; imported once per beat into a hidden
    collection and placed as an instance, so a street of lamps costs one lamp. None when the model is missing."""
    path = A.get("polyhaven", {}).get(key)
    if not path or not os.path.isfile(path):
        return None
    if key not in _PROPS:
        before = set(bpy.data.objects)
        bpy.ops.import_scene.gltf(filepath=path)
        coll = bpy.data.collections.new(f"prop_{key}")
        for o in [o for o in bpy.data.objects if o not in before]:
            for c in list(o.users_collection):
                c.objects.unlink(o)
            coll.objects.link(o)
        _PROPS[key] = coll
    e = bpy.data.objects.new(key, None)
    e.instance_type, e.instance_collection = "COLLECTION", _PROPS[key]
    e.location, e.rotation_euler, e.scale = loc, (0, 0, math.radians(yaw)), (scale,) * 3
    bpy.context.scene.collection.objects.link(e)
    return e


def scatter(keys, n, area, seed, z=0.0, avoid=None, scale=(0.8, 1.3)):
    """``n`` props picked from ``keys`` at random spots in ``area`` ((x0, x1), (y0, y1)), random yaw and scale,
    skipping spots where ``avoid(x, y)`` is true (the actors' lane)."""
    r = rng(seed)
    for _ in range(n):
        x, y = area[0][0] + r() * (area[0][1] - area[0][0]), area[1][0] + r() * (area[1][1] - area[1][0])
        if avoid and avoid(x, y):
            continue
        prop(keys[int(r() * len(keys))], (x, y, z), r() * 360, scale[0] + r() * (scale[1] - scale[0]))


# ------------------------------------------------------------------ light

def world(place, color=(0.05, 0.05, 0.06), strength=1.0, rotate=0.0):
    w = bpy.data.worlds.new("world")
    bpy.context.scene.world = w
    w.use_nodes = True
    nt = w.node_tree
    bg = nt.nodes["Background"]
    bg.inputs["Strength"].default_value = strength
    path = A.get("hdri", {}).get(place, "")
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


def caustics(z, power):
    """A spot light straight down whose beam is broken up by an animated Voronoi edge pattern: the rippling light
    of a sunlit surface on everything below it, and visible shafts in the water volume."""
    bpy.ops.object.light_add(type="SPOT", location=(0, 0, z))
    s = bpy.context.object
    s.data.energy, s.data.spot_size, s.data.spot_blend = power, math.radians(120), 0.6
    s.data.shadow_soft_size, s.data.use_nodes = 0.0, True
    nt = s.data.node_tree
    em = nt.nodes["Emission"]
    tc = nt.nodes.new("ShaderNodeTexCoord")
    mp = nt.nodes.new("ShaderNodeMapping")
    mp.inputs["Scale"].default_value = (3.5, 3.5, 3.5)
    vo = nt.nodes.new("ShaderNodeTexVoronoi")
    vo.voronoi_dimensions, vo.feature = "4D", "DISTANCE_TO_EDGE"
    vo.inputs["Randomness"].default_value = 0.9
    fc = vo.inputs["W"].driver_add("default_value")
    fc.driver.expression = "frame / 40"
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].position, ramp.color_ramp.elements[0].color = 0.0, (1, 1, 1, 1)
    ramp.color_ramp.elements[1].position, ramp.color_ramp.elements[1].color = 0.12, (0.35, 0.35, 0.35, 1)
    nt.links.new(tc.outputs["Normal"], mp.inputs["Vector"])
    nt.links.new(mp.outputs["Vector"], vo.inputs["Vector"])
    nt.links.new(vo.outputs["Distance"], ramp.inputs["Fac"])
    nt.links.new(ramp.outputs["Color"], em.inputs["Strength"])
    return s


def marine_snow(count, size, seed):
    """Drifting specks around the camera's working volume: points rendered as tiny spheres (Cycles draws point
    clouds natively), sinking slowly over the beat."""
    r = rng(seed)
    me = bpy.data.meshes.new("snow")
    me.from_pydata([((r() - .5) * size[0], (r() - .5) * size[1], (r() - .5) * size[2]) for _ in range(count)], [], [])
    o = bpy.data.objects.new("snow", me)
    bpy.context.scene.collection.objects.link(o)
    gn = o.modifiers.new("points", "NODES")
    tree = bpy.data.node_groups.new("snow", "GeometryNodeTree")
    tree.interface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    tree.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    gi, go = tree.nodes.new("NodeGroupInput"), tree.nodes.new("NodeGroupOutput")
    mtp = tree.nodes.new("GeometryNodeMeshToPoints")
    mtp.inputs["Radius"].default_value = 0.012
    sm = tree.nodes.new("GeometryNodeSetMaterial")
    sm.inputs["Material"].default_value = mat("snow", (0.8, 0.9, 1.0), 0.5, emit=(0.6, 0.8, 1.0), strength=1.0)
    tree.links.new(gi.outputs[0], mtp.inputs["Mesh"])
    tree.links.new(mtp.outputs["Points"], sm.inputs["Geometry"])
    tree.links.new(sm.outputs["Geometry"], go.inputs[0])
    gn.node_group = tree
    fc = o.driver_add("location", 2)
    fc.driver.expression = "-frame * 0.004"
    return o


def grade(place):
    """The Zack D. Films look per place (compositor): teal shadows, warm highlights, saturation and contrast up, a
    little bloom, a soft vignette."""
    lift, gamma, gain, sat, contrast = GRADES.get(place, GRADES["street"])
    sc = bpy.context.scene
    sc.use_nodes = True
    nt = sc.node_tree
    for n in list(nt.nodes):
        nt.nodes.remove(n)
    rl, comp = nt.nodes.new("CompositorNodeRLayers"), nt.nodes.new("CompositorNodeComposite")
    cb = nt.nodes.new("CompositorNodeColorBalance")
    cb.correction_method = "LIFT_GAMMA_GAIN"
    cb.lift, cb.gamma, cb.gain = lift, gamma, gain
    hs = nt.nodes.new("CompositorNodeHueSat")
    hs.inputs["Saturation"].default_value = sat
    bc = nt.nodes.new("CompositorNodeBrightContrast")
    bc.inputs["Contrast"].default_value = contrast
    glare = nt.nodes.new("CompositorNodeGlare")
    glare.glare_type, glare.quality, glare.mix, glare.threshold = "FOG_GLOW", "MEDIUM", -0.85, 0.9
    ell = nt.nodes.new("CompositorNodeEllipseMask")
    ell.width, ell.height = 0.95, 0.9
    blur = nt.nodes.new("CompositorNodeBlur")
    blur.size_x = blur.size_y = 120
    vig = nt.nodes.new("CompositorNodeMixRGB")
    vig.blend_type = "MULTIPLY"
    vig.inputs[0].default_value = 0.35
    nt.links.new(rl.outputs["Image"], cb.inputs["Image"])
    nt.links.new(cb.outputs["Image"], hs.inputs["Image"])
    nt.links.new(hs.outputs["Image"], bc.inputs["Image"])
    nt.links.new(bc.outputs["Image"], glare.inputs["Image"])
    nt.links.new(ell.outputs["Mask"], blur.inputs["Image"])
    nt.links.new(glare.outputs["Image"], vig.inputs[1])
    nt.links.new(blur.outputs["Image"], vig.inputs[2])
    nt.links.new(vig.outputs["Image"], comp.inputs["Image"])


# lift, gamma, gain (RGB), saturation, contrast per place
GRADES = {
    "ocean": ((0.92, 1.0, 1.08), (0.95, 1.0, 1.08), (1.0, 1.05, 1.1), 1.25, 12),
    "street": ((0.95, 1.0, 1.05), (1.0, 1.0, 0.98), (1.08, 1.02, 0.95), 1.2, 10),
    "room": ((0.96, 1.0, 1.04), (1.02, 1.0, 0.96), (1.1, 1.03, 0.94), 1.18, 10),
    "office": ((0.95, 1.0, 1.05), (1.0, 1.0, 1.0), (1.05, 1.03, 0.98), 1.12, 10),
    "hospital": ((0.94, 1.0, 1.06), (0.98, 1.0, 1.04), (1.02, 1.04, 1.06), 1.05, 8),
    "kitchen": ((0.96, 1.0, 1.04), (1.02, 1.0, 0.96), (1.1, 1.03, 0.94), 1.2, 10),
    "park": ((0.95, 1.0, 1.04), (1.0, 1.02, 0.98), (1.06, 1.04, 0.95), 1.25, 10),
    "prehistoric": ((0.95, 0.98, 1.05), (1.02, 1.0, 0.95), (1.12, 1.03, 0.9), 1.2, 12),
    "bedroom": ((0.9, 0.97, 1.1), (0.98, 1.0, 1.04), (1.12, 1.02, 0.9), 1.15, 12),
    "cabin": ((0.96, 1.0, 1.04), (1.0, 1.0, 0.98), (1.06, 1.03, 0.96), 1.12, 8),
    "sky": ((0.94, 0.98, 1.06), (1.0, 1.0, 1.02), (1.05, 1.03, 1.0), 1.2, 10),
    "snow": ((0.92, 0.98, 1.08), (0.98, 1.0, 1.04), (1.02, 1.03, 1.06), 1.05, 10),
}


# ------------------------------------------------------------------ places

def lane(width):
    """True near the x axis, where the scripts put the actors and the cameras work."""
    return lambda x, y: abs(y) < width


def place_ocean(instance):
    """Deep under water: sand with rocks and shells, a dark-blue volume that turns distance into blue, the sun's
    shafts and projected caustics from the surface, marine snow."""
    world("ocean", color=(0.003, 0.03, 0.09), strength=1.0)
    floor = plane(400, -14, pbr("Ground054", 3.0, (0.3, 0.32, 0.28), tint=(0.75, 0.85, 0.9)), cuts=60, name="seabed")
    displace(floor, 1.2, 6.0)
    water = noise_mat("surface", (0.15, 0.45, 0.65), (0.1, 0.35, 0.55), 0.08, 0.05, 1.0)
    water.node_tree.nodes["Principled BSDF"].inputs["Transmission Weight"].default_value = 1.0
    surf = plane(400, 16, water, name="surface")
    surf.visible_shadow = False  # glass would block the sun (caustics): the light shafts need it to pass
    scatter(["coast_rocks_01", "coast_rocks_02", "boulder_01", "sand_rocks_small_01"], 60, ((-120, 120), (-120, 120)), 7,
            z=-14.2, avoid=lambda x, y: abs(x) < 70 and abs(y) < 50, scale=(0.6, 1.4))
    scatter(["lambis_shell", "sand_rocks_small_01"], 40, ((-40, 40), (-20, 40)), 8, z=-13.9, scale=(1.0, 2.0))
    bpy.ops.mesh.primitive_cube_add(size=1, location=(0, 0, 1))
    vol = bpy.context.object
    vol.name, vol.scale = "water_volume", (400, 400, 30)
    vm = bpy.data.materials.new("water_volume")
    vm.use_nodes = True
    nt = vm.node_tree
    nt.nodes.remove(nt.nodes["Principled BSDF"])
    pv = nt.nodes.new("ShaderNodeVolumePrincipled")
    pv.inputs["Color"].default_value = (0.02, 0.22, 0.5, 1)
    pv.inputs["Density"].default_value = 0.035
    pv.inputs["Absorption Color"].default_value = (0.1, 0.45, 0.8, 1)
    pv.inputs["Anisotropy"].default_value = 0.75
    nt.links.new(pv.outputs["Volume"], nt.nodes["Material Output"].inputs["Volume"])
    vol.data.materials.append(vm)
    sun((-12, 6, 20), 14.0, (0.85, 0.97, 1.0), 1.0)
    caustics(15, 400000)
    area((0, 0, 14), (0, 0, 0), 2500, 120, (0.35, 0.7, 1.0))
    marine_snow(5000, (80, 60, 26), 3)


def place_street(instance):
    """A city street in daylight: asphalt and paving, facades with window grids, street lamps, hydrants, bins,
    benches, planters and parked cars along both kerbs."""
    world("street", strength=1.3, rotate=40)
    plane(600, 0, pbr("Asphalt031", 4.0, (0.1, 0.1, 0.11)), name="road")
    side = pbr("PavingStones092", 1.5, (0.5, 0.5, 0.48))
    for y in (-9, 9):
        box((0, y, 0.08), (600, 6, 0.16), side, "pavement")
    lines = mat("lines", (0.9, 0.85, 0.6), 0.5)
    for x in range(-150, 150, 8):
        box((x, 0, 0.01), (3.5, 0.18, 0.02), lines, "line")
    facade = pbr("Facade006", 9.0, (0.4, 0.4, 0.42))
    r = rng(11)
    for y in (-1, 1):
        x = -160
        while x < 160:
            w, h = 10 + 14 * r(), 14 + 45 * r() ** 1.5
            box((x + w / 2, y * (18 + 2 * r()), h / 2), (w - 0.4, 12, h), facade, "building")
            x += w
    for x in range(-60, 61, 12):
        for y in (-11.4, 11.4):
            prop("street_lamp_01", (x, y, 0.16), 90 if y > 0 else -90)
    scatter(["fire_hydrant", "metal_trash_can", "utility_box_01", "modular_street_seating", "planter_box_01",
             "potted_plant_02", "exterior_aircon_unit"], 26, ((-60, 60), (-11.8, -10.2)), 21, z=0.16, scale=(0.95, 1.05))
    scatter(["fire_hydrant", "metal_trash_can", "utility_box_01", "modular_street_seating", "planter_box_01",
             "potted_plant_02"], 26, ((-60, 60), (10.2, 11.8)), 22, z=0.16, scale=(0.95, 1.05))
    for x in range(-50, 51, 20):
        prop("water_manhole_cover", (x + 3, 2.5, 0.01))
    cars = [m for m in ("sedan", "suv", "car") if m in A.get("models", ())]
    for i in range(12):
        x, y = -66 + i * 11 + 3 * r(), 4.6 if i % 2 else -4.6
        if i % 4 == 3:
            prop("covered_car", (x, y, 0), 90 if i % 2 else -90)
        elif cars:
            o = instance(cars[i % len(cars)], 4.5, "l")
            o.location, o.rotation_euler[2] = (x, y, 0), math.radians(90 if i % 2 else -90)
    sun((-22, 10, 128), 6.0, (1, 0.93, 0.82), 1.5)  # high: the towers' shadows stay off the pavement


def _shell(floor_key, wall_key, size=(16, 16), height=3.2, window=True):
    """An interior: floor, four walls (one with a wide window), ceiling, warm practical light and window daylight."""
    w, d = size
    plane(max(w, d) + 4, 0, pbr(floor_key, 1.5, (0.4, 0.3, 0.2)), name="floor")
    wall = pbr(wall_key, 2.0, (0.75, 0.72, 0.66))
    box((0, d / 2, height / 2), (w, 0.2, height), wall, "wall_back")
    box((-w / 2, 0, height / 2), (0.2, d, height), wall, "wall_left")
    box((0, -d / 2 - 6, height / 2), (w, 0.2, height), wall, "wall_front")  # far behind the cameras
    box((0, 0, height + 0.05), (w + 1, d + 14, 0.1), wall, "ceiling")
    if window:  # the right wall: sill, lintel and the two piers around a 6 m window
        box((w / 2, 0, 0.45), (0.2, d, 0.9), wall, "sill")
        box((w / 2, 0, height - 0.3), (0.2, d, 0.6), wall, "lintel")
        box((w / 2, d / 4 + 1.5, height / 2), (0.2, d / 2 - 3, height), wall, "pier")
        box((w / 2, -d / 4 - 1.5, height / 2), (0.2, d / 2 - 3, height), wall, "pier")
        area((w / 2 + 2, 0, height / 2), (0, 90, 0), 8000, 5.0, (1, 0.93, 0.8))
    bpy.ops.object.light_add(type="POINT", location=(-2, 2, height - 0.4))
    bpy.context.object.data.energy, bpy.context.object.data.color = 500, (1, 0.8, 0.6)
    area((0, -4, height - 0.05), (0, 0, 0), 600, 6.0, (1, 0.95, 0.9))  # a soft ceiling bounce
    sun((-35, 0, 90), 3.0, (1, 0.9, 0.75))
    return w, d


def place_room(instance):
    """A lived-in apartment: wooden floor, sofa with cushions, coffee table, TV on a console, bookshelf with books,
    plants, armchair, a desk with a lamp and laptop, pictures and a clock on the walls."""
    world("room", strength=1.0)
    _shell("WoodFloor051", "PaintedPlaster017", (10, 9))  # small, so every framing has furniture in it
    for key, at, yaw in (("Sofa_01", (-2.2, 3.6, 0), 180), ("throw_pillows_01", (-2.2, 3.45, 0.45), 180),
                         ("CoffeeTable_01", (-2.2, 2.3, 0), 0), ("ArmChair_01", (-4.0, 1.6, 0), 120),
                         ("ClassicConsole_01", (-4.6, -1.0, 0), 90), ("Television_01", (-4.6, -1.0, 0.8), 90),
                         ("wooden_bookshelf_worn", (1.6, 4.25, 0), 180), ("WoodenTable_01", (3.6, 3.7, 0), 0),
                         ("desk_lamp_arm_01", (3.2, 3.9, 0.75), 200), ("classic_laptop", (3.8, 3.6, 0.75), 190),
                         ("side_table_01", (-3.9, 3.7, 0), 0), ("potted_plant_01", (-4.4, 4.0, 0), 0),
                         ("potted_plant_04", (4.5, 4.0, 0), 0), ("potted_plant_04", (4.4, -2.5, 0), 0),
                         ("hanging_picture_frame_01", (-2.2, 4.38, 1.8), 180),
                         ("hanging_picture_frame_02", (-1.0, 4.38, 1.6), 180), ("wall_clock", (3.5, 4.38, 2.3), 180),
                         ("modern_ceiling_lamp_01", (-2.0, 1.5, 3.2), 0)):
        prop(key, at, yaw)
    box((-2.2, 2.3, 0.005), (3.2, 2.4, 0.01), pbr("Plaster001", 0.6, (0.6, 0.3, 0.25), tint=(0.9, 0.45, 0.35)), "rug")
    ANCHORS.update(sit=[(-2.2, 3.15, 0, -90), (-4.0, 1.6, 0, -60)], table=(-2.2, 2.3, 0.42))


def place_office(instance):
    """An open-plan office: rows of desks with laptops and notepads, chairs, shelves of boxes, ceiling strip lights,
    plants."""
    world("office", strength=1.0)
    _shell("Concrete034", "Plaster001", (20, 18))
    for i, x in enumerate((-6, -2, 2, 6)):
        for y in (2.0, 5.0):
            prop("metal_office_desk", (x, y, 0), 180)
            prop("GreenChair_01", (x, y - 1.0, 0), 0)
            prop("classic_laptop", (x + 0.2, y + 0.1, 0.76), 180 + 10 * i)
            prop("office_notepads", (x - 0.4, y, 0.76), 30 * i)
    for x in (-8.5, -6.5):
        prop("steel_frame_shelves_01", (x, 8.6, 0), 180)
        prop("cardboard_box_01", (x, 8.6, 1.0), 180)
    for x in (-6, 0, 6):
        for y in (0, 5):
            prop("mounted_fluorescent_lights", (x, y, 3.15))
    for at in ((8.5, 8.0), (-9.0, -2.0), (8.5, -3.0)):
        prop("potted_plant_02", (*at, 0))
    ANCHORS.update(sit=[(-2.0, 1.25, 0, 90), (2.0, 1.25, 0, 90)], table=(-1.7, 1.8, 0.76))


def place_hospital(instance):
    """A ward: tiled floor and walls, beds with pillows, a wheelchair, medical boxes on cabinets, strip lights, a
    wet-floor sign."""
    world("hospital", strength=1.0)
    _shell("Tiles107", "PaintedPlaster017", (18, 16))
    for x in (-6, -2, 2, 6):
        prop("old_bed_frame", (x, 6.0, 0), 180)
        prop("throw_pillows_01", (x, 6.9, 0.55), 180)
        prop("drawer_cabinet", (x + 1.4, 7.2, 0), 180)
        prop("medical_box", (x + 1.4, 7.2, 0.9), 200)
    prop("wheelchair_01", (-7.0, 2.0, 0), 60)
    prop("WetFloorSign_01", (3.5, 1.0, 0), 20)
    for x in (-5, 0, 5):
        prop("mounted_fluorescent_lights", (x, 4, 3.15))
    ANCHORS.update(lie=[(-2.0, 5.15, 0.62, -90), (2.0, 5.15, 0.62, -90)], sit=[(-0.9, 5.4, 0, 0)],
                   table=(-0.6, 7.2, 0.92))


def place_kitchen(instance):
    """A home kitchen: worktop run with stove, microwave, kettle, pots and boards, a dining table with chairs and a
    fruit bowl, shelves, a plant."""
    world("kitchen", strength=1.0)
    _shell("Tiles074", "PaintedPlaster017", (16, 14))
    top = pbr("Concrete034", 1.0, (0.85, 0.85, 0.82))
    box((0, 6.4, 0.45), (10, 0.9, 0.9), mat("cabinets", (0.85, 0.82, 0.75), 0.4), "cabinets")
    box((0, 6.4, 0.92), (10.2, 1.0, 0.05), top, "worktop")
    prop("electric_stove", (-2.0, 6.4, 0), 180)
    prop("vintage_microwave", (2.0, 6.5, 0.95), 180)
    prop("vintage_electric_kettle", (0.8, 6.3, 0.95), 160)
    prop("pot_enamel_01", (-2.2, 6.3, 0.95), 0)
    prop("wooden_cutting_board", (3.5, 6.3, 0.95), 170)
    prop("Shelf_01", (-4.0, 6.85, 1.8), 180)
    prop("dining_table", (-1.0, 2.0, 0))
    for dx, yaw in ((-1.0, 90), (1.0, -90), (0, 0)):
        prop("dining_chair_02", (-1.0 + dx, 2.0 + (0 if dx else -0.9), 0), yaw)
    prop("wooden_bowl_01", (-1.0, 2.0, 0.76))
    for i in range(4):
        prop("food_apple_01", (-1.05 + 0.07 * i, 2.0 + 0.04 * (i % 2), 0.82))
    prop("potted_plant_01", (6.5, 5.5, 0))
    ANCHORS.update(sit=[(-1.0, 1.3, 0, 90), (-2.0, 2.0, 0, 0)], table=(-0.8, 1.9, 0.78))


def place_park(instance):
    """A park: rolling textured grass, a gravel path, full trees and shrubs, benches, a picnic table, lamps, mossy
    rocks."""
    world("park", strength=1.0)
    g = plane(600, 0, pbr("Grass004", 2.5, (0.15, 0.35, 0.08)), cuts=60, name="grass")
    displace(g, 0.4, 25.0)
    box((0, 0, 0.0), (600, 3, 0.36), pbr("Ground037", 2.0, (0.42, 0.34, 0.24)), "path")
    scatter(["island_tree_01", "island_tree_02", "jacaranda_tree"], 70, ((-120, 120), (-70, 70)), 5, avoid=lane(7))
    scatter(["shrub_01", "shrub_02", "shrub_04"], 90, ((-90, 90), (-40, 40)), 6, avoid=lane(3.2))
    scatter(["rock_moss_set_01"], 20, ((-80, 80), (-40, 40)), 9, avoid=lane(4))
    for x in range(-40, 41, 16):
        prop("painted_wooden_bench", (x, 2.8, 0.1), 180)
        prop("street_lamp_02", (x + 6, -2.4, 0.1))
    prop("wooden_picnic_table", (12, -7, 0.1), 20)
    sun((-50, 10, 150), 4.0)


def place_prehistoric(instance):
    """A Late-Cretaceous plain at golden hour: dry ground, boulders, quiver trees, dead trunks and ferns, haze."""
    world("prehistoric", strength=0.8, rotate=120)
    g = plane(800, 0, pbr("Ground037", 3.0, (0.35, 0.28, 0.15), tint=(1.0, 0.85, 0.65)), cuts=60, name="ground")
    displace(g, 0.5, 30.0)
    scatter(["namaqualand_boulders_01", "quiver_tree_01", "dead_tree_trunk"], 50, ((-150, 150), (-100, 100)), 3,
            avoid=lane(14), scale=(1.0, 2.5))
    scatter(["fern_02"], 120, ((-80, 80), (-50, 50)), 4, avoid=lane(9), scale=(1.5, 3.0))
    sun((-70, 0, 30), 5.0, (1, 0.72, 0.45))


def place_bedroom(instance):
    """A bedroom at night: a double bed with pillows, nightstand with an alarm clock and lamp, wardrobe, rug,
    moonlight through the window and a warm bedside light."""
    world("bedroom", strength=0.4)
    _shell("WoodFloor051", "PaintedPlaster017", (9, 8))
    prop("GothicBed_01", (0, 2.4, 0), 180)
    prop("throw_pillows_01", (0, 3.3, 0.6), 180)
    prop("ClassicNightstand_01", (1.4, 3.6, 0), 180)
    prop("alarm_clock_01", (1.4, 3.55, 0.62), 200)
    prop("desk_lamp_arm_01", (1.6, 3.7, 0.62), 220)
    prop("ClassicNightstand_01", (-1.4, 3.6, 0), 180)
    prop("wooden_bookshelf_worn", (-3.6, 3.9, 0), 180)
    prop("potted_plant_04", (3.8, 3.8, 0))
    prop("hanging_picture_frame_02", (0, 3.98, 1.9), 180)
    box((0, 1.0, 0.005), (3.0, 2.0, 0.01), pbr("Carpet014", 0.8, (0.5, 0.4, 0.35)), "rug")
    bpy.ops.object.light_add(type="POINT", location=(1.6, 3.5, 1.0))
    bpy.context.object.data.energy, bpy.context.object.data.color = 60, (1, 0.7, 0.4)
    ANCHORS.update(lie=[(0, 1.55, 0.62, -90)], sit=[(1.0, 1.8, 0, 0)], table=(1.35, 3.5, 0.63))


def place_cabin(instance):
    """An airliner cabin: two-and-two rows of blue fabric seats down a carpeted aisle, overhead bins, window rows
    glowing with daylight, ceiling light strips."""
    world("cabin", strength=0.6)
    carpet, wall = pbr("Carpet014", 1.0, (0.3, 0.3, 0.35), tint=(0.6, 0.65, 0.85)), mat("cabin_wall", (0.88, 0.88, 0.86), 0.5)
    fabric, frame = pbr("Fabric030", 0.5, (0.15, 0.2, 0.45), tint=(0.35, 0.45, 0.95)), mat("seat_frame", (0.25, 0.25, 0.27), 0.4, 0.6)
    box((0, 0, -0.05), (30, 4.0, 0.1), carpet, "floor")
    box((0, 0, 2.25), (30, 4.0, 0.1), wall, "ceiling")
    glass = mat("window", (0.8, 0.9, 1.0), 0.1, emit=(0.75, 0.88, 1.0), strength=6.0)
    for y in (-2.0, 2.0):
        box((0, y, 1.1), (30, 0.1, 2.3), wall, "side")
        box((0, y * 0.85, 1.95), (30, 0.6, 0.35), wall, "bins")
        for x in range(-14, 15):
            box((x + 0.3, y * 0.97, 1.15), (0.28, 0.04, 0.38), glass, "window")
    for x in [i * 0.86 for i in range(-14, 14)]:
        for y in (-1.35, -0.85, 0.85, 1.35):
            box((x, y, 0.42), (0.46, 0.46, 0.12), fabric, "seat")
            back = box((x - 0.24, y, 0.82), (0.09, 0.46, 0.72), fabric, "backrest")
            back.rotation_euler[1] = math.radians(-10)
            box((x, y, 0.2), (0.4, 0.06, 0.4), frame, "leg")
        ANCHORS.setdefault("sit", []).append((x + 0.12, -0.85, 0, 0))
    for x in range(-12, 13, 3):
        area((x, 0, 2.18), (0, 0, 0), 120, 1.5, (1, 0.96, 0.9))
    ANCHORS["sit"].sort(key=lambda a: abs(a[0]))
    ANCHORS["table"] = (0.5, -0.85, 0.75)


def place_sky(instance):
    """High in open sky: sunlit cumulus puffs stacked down the fall column and a sea of cloud far below, so a body
    falling past them shows speed and height."""
    world("sky", strength=1.3)
    r = rng(17)
    puff = mat("cloud", (1, 1, 1), 0.9)
    for _ in range(70):
        x, y = (r() - .5) * 220, (r() - .5) * 220
        if abs(x) < 35 and abs(y) < 35:  # the fall column and the camera's orbit around it stay clear
            continue
        bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=3, radius=4 + 10 * r(), location=(x, y, 30 - r() * 380))
        o = bpy.context.object
        o.scale = (1.6, 1.3, 0.7)
        add(o, puff)
        displace(o, 2.5, 3.0)
    sea = plane(4000, -420, mat("cloud_sea", (0.95, 0.96, 1.0), 0.9), cuts=80, name="cloud_sea")
    displace(sea, 25.0, 60.0)
    sun((-35, 10, 60), 5.0, (1, 0.95, 0.88))


def place_snow(instance):
    """A snowy mountain forest: deep snow on rolling ground, fir and pine trees, falling snow, an overcast sky."""
    world("snow", strength=1.1)
    g = plane(600, 0, pbr("Snow004", 2.0, (0.9, 0.92, 0.95)), cuts=60, name="snow")
    displace(g, 1.5, 30.0)
    # shortcut: fir_tree_01 only (pine_tree_01's huge LODs ran a 12 GB machine out of memory), decimate pines for variety
    scatter(["fir_tree_01"], 45, ((-120, 120), (-80, 120)), 13, avoid=lane(8), scale=(0.9, 1.5))
    scatter(["rock_moss_set_01", "dead_tree_trunk"], 20, ((-60, 60), (-30, 60)), 14, avoid=lane(5))
    snow = marine_snow(4000, (60, 40, 20), 8)
    snow.location.z = 10
    sun((-30, 0, 40), 1.5, (0.9, 0.95, 1.0), 8.0)


def make(kind, size):
    """A simple prop built here when no CC0 model fits: a mug, a catering cart, a broken fuselage tail section.
    -> an empty at the origin holding the parts (render_beat moves or parents it)."""
    root = bpy.data.objects.new(kind, None)
    bpy.context.scene.collection.objects.link(root)
    parts = []
    r = rng(5)
    if kind == "mug":
        white = mat("mug", (0.92, 0.9, 0.86), 0.25)
        bpy.ops.mesh.primitive_cylinder_add(radius=0.04, depth=0.1, location=(0, 0, 0.05))
        parts.append(add(bpy.context.object, white))
        bpy.ops.mesh.primitive_torus_add(major_radius=0.025, minor_radius=0.007, location=(0.045, 0, 0.05),
                                         rotation=(math.radians(90), 0, 0))
        parts.append(add(bpy.context.object, white))
    elif kind == "cart":
        parts.append(box((0, 0, 0.55), (0.8, 0.4, 1.0), mat("cart", (0.75, 0.76, 0.78), 0.3, 0.8), "food_cart"))
        for dx in (-0.3, 0.3):
            for dy in (-0.15, 0.15):
                bpy.ops.mesh.primitive_cylinder_add(radius=0.04, depth=0.03, location=(dx, dy, 0.04),
                                                    rotation=(math.radians(90), 0, 0))
                parts.append(add(bpy.context.object, mat("wheel", (0.05, 0.05, 0.05), 0.6)))
    elif kind == "wreckage":  # the tail of an airliner: a torn white tube along x, its red fin, scattered panels
        bpy.ops.mesh.primitive_cylinder_add(vertices=24, radius=1.9, depth=size, location=(0, 0, 1.6),
                                            rotation=(0, math.radians(90 + 8), 0), end_fill_type="NOTHING")
        tube = add(bpy.context.object, mat("fuselage", (0.88, 0.88, 0.9), 0.35, 0.3))
        tube.modifiers.new("shell", "SOLIDIFY").thickness = 0.06
        displace(tube, 0.25, 0.6)
        parts += [tube, box((size * 0.35, 0, 4.0), (2.2, 0.15, 2.6), mat("fin", (0.7, 0.1, 0.1), 0.4), "fin")]
        for _ in range(8):
            p = box(((r() - .5) * 9, (r() - .5) * 9, 0.1), (0.6 + r(), 0.4 + r(), 0.04),
                    mat("panel", (0.8, 0.8, 0.82), 0.4, 0.4), "panel")
            p.rotation_euler = (r(), r(), r() * 3)
            parts.append(p)
    elif kind in SETUP_PARTS:
        parts += SETUP_PARTS[kind](size, r)
    else:
        raise RuntimeError(f"no builder for prop {kind!r}")
    for p in parts:
        p.parent = root  # the root sits at the origin with no transform, so the parts keep their places
    return root


def glass(name, tint=(0.95, 0.98, 1.0), rough=0.02, ior=1.45, weight=1.0):
    """A clear (or, rougher and tinted, murky) transmissive material: glass and water for the setup props."""
    m = mat(name, tint, rough)
    p = m.node_tree.nodes["Principled BSDF"]
    p.inputs["Transmission Weight"].default_value = weight
    p.inputs["IOR"].default_value = ior
    return m


def _bowl(size, r):
    """A round goldfish bowl, its water murky green (the failing setup)."""
    bpy.ops.mesh.primitive_uv_sphere_add(radius=size / 2, location=(0, 0, size * 0.42), segments=48, ring_count=24)
    shell = add(bpy.context.object, glass("bowl_glass"))
    shell.modifiers.new("open", "SOLIDIFY").thickness = 0.004
    bpy.ops.object.shade_smooth()
    bpy.ops.mesh.primitive_uv_sphere_add(radius=size / 2 - 0.006, location=(0, 0, size * 0.42), segments=48,
                                         ring_count=24)
    water = add(bpy.context.object, glass("murky_water", (0.45, 0.55, 0.3), 0.35, 1.33, 0.75))
    bpy.ops.object.shade_smooth()
    cut = water.modifiers.new("level", "BOOLEAN")  # water up to 70% of the bowl: a box cuts the top away
    bpy.ops.mesh.primitive_cube_add(size=size, location=(0, 0, size * 0.42 + size * 0.7))
    cutter = bpy.context.object
    cutter.hide_render = cutter.hide_viewport = True
    cut.object, cut.operation = cutter, "DIFFERENCE"
    return [shell, water, cutter]


def _seethrough(name, tint, alpha, rough=0.05):
    """Glass or water drawn as a faint, glossy see-through surface (alpha, not refraction): a tank's six layers of
    refracting glass and water ran out of light bounces and rendered as a black box."""
    m = mat(name, tint, rough)
    m.node_tree.nodes["Principled BSDF"].inputs["Alpha"].default_value = alpha
    return m


def _tank(size, r):
    """A rectangular aquarium, ``size`` long, half as deep and 0.6 as tall: see-through glass, lightly tinted water
    up to 90%, a thin black frame along the top edges (open, so the camera sees in from above)."""
    l, w, h = size, size * 0.5, size * 0.6
    walls = [box((0, -w / 2, h / 2), (l, 0.006, h), _seethrough("tank_glass", (0.9, 0.97, 1.0), 0.12), "glass_front"),
             box((0, w / 2, h / 2), (l, 0.006, h), _seethrough("tank_glass", (0.9, 0.97, 1.0), 0.12), "glass_back"),
             box((-l / 2, 0, h / 2), (0.006, w, h), _seethrough("tank_glass", (0.9, 0.97, 1.0), 0.12), "glass_left"),
             box((l / 2, 0, h / 2), (0.006, w, h), _seethrough("tank_glass", (0.9, 0.97, 1.0), 0.12), "glass_right"),
             box((0, 0, 0.003), (l, w, 0.006), mat("tank_floor", (0.05, 0.05, 0.05), 0.6), "glass_floor")]
    water = box((0, 0, h * 0.45), (l - 0.014, w - 0.014, h * 0.88), _seethrough("clear_water", (0.6, 0.85, 0.95), 0.18),
                "water")
    black = mat("rim", (0.02, 0.02, 0.02), 0.4)
    frame = [box((0, s * w / 2, h), (l + 0.01, 0.012, 0.012), black, "rim") for s in (-1, 1)]
    frame += [box((s * l / 2, 0, h), (0.012, w + 0.01, 0.012), black, "rim") for s in (-1, 1)]
    return [*walls, water, *frame]


def _gravel(size, r):
    """A bed of small rounded pebbles, ``size`` long (sits on the tank's floor)."""
    out = [box((0, 0, 0.012), (size, size * 0.48, 0.024), mat("gravel_bed", (0.42, 0.36, 0.28), 0.9), "gravel_bed")]
    for _ in range(40):
        bpy.ops.mesh.primitive_ico_sphere_add(radius=0.006 + r() * 0.006, subdivisions=1,
                                              location=((r() - .5) * size * 0.95, (r() - .5) * size * 0.45, 0.025))
        tone = 0.3 + r() * 0.35
        out.append(add(bpy.context.object, mat(f"pebble{len(out) % 4}", (tone, tone * 0.88, tone * 0.7), 0.8)))
    return out


def _plant(size, r):
    """A clump of tall aquarium plant leaves, ``size`` tall, gently curved."""
    green = mat("leaf", (0.08, 0.4, 0.12), 0.5)
    out = []
    for i in range(9):
        bpy.ops.mesh.primitive_plane_add(size=1, location=((r() - .5) * 0.06, (r() - .5) * 0.04, 0))
        leaf = add(bpy.context.object, green)
        leaf.scale = (0.012, 1, 1)
        leaf.dimensions = (0.014, size * (0.6 + r() * 0.4), 0.001)
        leaf.rotation_euler = (math.radians(90 - 12 * (r() - .5)), 0, r() * math.pi)
        leaf.location.z = leaf.dimensions[1] / 2
        bend = leaf.modifiers.new("bend", "SIMPLE_DEFORM")
        bend.deform_method, bend.angle, bend.deform_axis = "BEND", math.radians(25 + 30 * r()), "X"
        out.append(leaf)
    return out


def _filter(size, r):
    """A hang-on back filter: a dark box with an intake tube into the water."""
    black = mat("filter", (0.04, 0.05, 0.05), 0.5)
    out = [box((0, 0, size * 0.5), (size * 0.6, size * 0.35, size), black, "filter_body")]
    bpy.ops.mesh.primitive_cylinder_add(radius=0.008, depth=size * 1.1, location=(0, -size * 0.2, size * 0.05))
    out.append(add(bpy.context.object, black))
    return out


def _goldfish(size, r):
    """A goldfish ``size`` long, facing +x: an orange body, a fanned tail and fins, black eyes."""
    orange = mat("goldfish", (0.95, 0.35, 0.04), 0.25)
    bpy.ops.mesh.primitive_uv_sphere_add(radius=1, location=(0, 0, 0))
    body = add(bpy.context.object, orange)
    body.scale = (size * 0.32, size * 0.13, size * 0.2)
    bpy.ops.object.shade_smooth()
    bpy.ops.mesh.primitive_cone_add(radius1=size * 0.22, depth=size * 0.35, location=(-size * 0.42, 0, 0),
                                    rotation=(0, math.radians(90), 0))
    tail = add(bpy.context.object, orange)
    tail.scale = (1, 0.15, 1)
    eyes = []
    for side in (-1, 1):
        bpy.ops.mesh.primitive_uv_sphere_add(radius=size * 0.035, location=(size * 0.22, side * size * 0.1, size * 0.05))
        eyes.append(add(bpy.context.object, mat("eye", (0.01, 0.01, 0.01), 0.1)))
    return [body, tail, *eyes]


SETUP_PARTS = {"bowl": _bowl, "tank": _tank, "gravel": _gravel, "plant": _plant, "filter": _filter,
               "goldfish": _goldfish}

PLACES = {"ocean": place_ocean, "street": place_street, "room": place_room, "bedroom": place_bedroom,
          "office": place_office, "hospital": place_hospital, "kitchen": place_kitchen, "park": place_park,
          "prehistoric": place_prehistoric, "cabin": place_cabin, "sky": place_sky, "snow": place_snow}
ANCHORS = {}  # where this place lets a person sit or lie and set things down (filled by the place builder)


def build(place, assets, instance):
    """The place, dressed and lit, with its grade; -> its anchors {"sit": [(x, y, z, face)], "lie": [...],
    "table": (x, y, z)} for render_beat."""
    A.clear()
    A.update(assets)
    _PROPS.clear()
    ANCHORS.clear()
    PLACES[place](instance)
    grade(place)
    return {k: list(v) if isinstance(v, list) else v for k, v in ANCHORS.items()}
