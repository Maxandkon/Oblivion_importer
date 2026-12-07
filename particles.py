"""Системи частинок Gamebryo (NiParticleSystem + модифікатори NiPSys*) як
наближені системи частинок Blender.

Що переноситься:
  випромінювач  розмір коробки / сфери / циліндра, на своєму вузлі (у файлах
                зі скелетом — на кістці, тож рухається з анімацією)
  народження    швидкість (значення NiPSysEmitterCtlr) і вікна активності
                (ключі EmitterActive вбудованої послідовності)
  частинки      час життя (+розкид), швидкість, розліт, радіус (+розкид),
                гравітація (вертикальна складова)
  вигляд        текстура, колір/альфа за життя (рампа NiPSysColorModifier
                через Particle Info), ріст/згасання як альфа, адитивне
                чи звичайне змішування
Частинки малюються площинами («спрайтами»), повернутими до камери сцени,
або трьома схрещеними площинами, якщо камери немає.
"""
from __future__ import annotations

import math
import logging

import bpy
from mathutils import Matrix, Vector

from .nifmath import decode, is_kind

logger = logging.getLogger(__name__)

MAX_PARTICLES = 20000


def _cls(b):
    return b.__class__.__name__ if b is not None else ""


def _float_value(interp):
    """Стале значення або середнє ключів NiFloatInterpolator."""
    if interp is None:
        return None
    data = getattr(interp, "data", None)
    keys = list(getattr(getattr(data, "data", None), "keys", None) or []) if data is not None else []
    if keys:
        return sum(float(k.value) for k in keys) / len(keys)
    v = getattr(interp, "float_value", None)
    if v is not None and abs(v) < 3.0e38:
        return float(v)
    return None


def _bool_windows(interp):
    """[(t_увімк, t_вимк)] з ключів NiBoolInterpolator (None, якщо ключів немає)."""
    data = getattr(interp, "data", None) if interp is not None else None
    keys = list(getattr(getattr(data, "data", None), "keys", None) or []) if data is not None else []
    if not keys:
        v = getattr(interp, "bool_value", None) if interp is not None else None
        return None if v in (None, 2) else ([(0.0, None)] if v else [])
    wins, on = [], None
    for k in sorted(keys, key=lambda k: k.time):
        if k.value and on is None:
            on = float(k.time)
        elif not k.value and on is not None:
            wins.append((on, float(k.time)))
            on = None
    if on is not None:
        wins.append((on, None))
    return wins


def sequence_emitter_info(data):
    """{назва системи частинок: {'rate': float, 'windows': [...], 'stop': t}}
    з усіх вбудованих NiControllerSequence (перша має перевагу)."""
    info = {}
    for seq in [b for b in data.blocks if _cls(b) == "NiControllerSequence"]:
        stop = float(seq.stop_time)
        for cb in seq.controlled_blocks:
            if decode(cb.get_controller_type()) != "NiPSysEmitterCtlr":
                continue
            name = decode(cb.get_node_name())
            d = info.setdefault(name, {"stop": stop, "sequence": decode(seq.name)})
            if d["sequence"] != decode(seq.name):
                continue
            it = cb.interpolator
            if _cls(it) == "NiFloatInterpolator" and "rate" not in d:
                d["rate"] = _float_value(it)
            elif _cls(it) == "NiBoolInterpolator" and "windows" not in d:
                d["windows"] = _bool_windows(it)
    return info


def _modifiers(psys):
    return [m for m in (getattr(psys, "modifiers", None) or []) if m is not None]


def _first(mods, *names):
    return next((m for m in mods if _cls(m) in names), None)


def _texture_path(psys, nif_path, data_folder):
    from . import materials
    for p in getattr(psys, "properties", None) or []:
        if _cls(p) == "NiTexturingProperty" and p.has_base_texture:
            src = p.base_texture.source
            if src is not None:
                rel = decode(src.file_name)
                return rel, materials.find_texture(rel, nif_path, data_folder)
    return "", None


def _blend_mode(psys):
    """'ADD' для SRC_ALPHA/ONE, 'BLEND' для звичайного змішування, None — непрозоре."""
    for p in getattr(psys, "properties", None) or []:
        if _cls(p) == "NiAlphaProperty":
            f = int(p.flags)
            if f & 1:
                dst = (f >> 5) & 0xF
                return "ADD" if dst == 0 else "BLEND"
    return None


def _sprite_mesh(name, billboard):
    """billboard: одна площина (повертається до камери обмеженням), як
    частинки Gamebryo; інакше три схрещені площини."""
    me = bpy.data.meshes.new(name)
    v, f = [], []
    for axis in ((2,) if billboard else range(3)):
        a, b = [(1, 2), (0, 2), (0, 1)][axis]
        base = len(v)
        for x, y in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
            co = [0.0, 0.0, 0.0]
            co[a], co[b] = x, y
            v.append(co)
        f.append((base, base + 1, base + 2, base + 3))
    me.from_pydata(v, [], f)
    uv = me.uv_layers.new(name="UVMap")
    for poly in me.polygons:
        for li, (x, y) in zip(poly.loop_indices, ((0, 0), (1, 0), (1, 1), (0, 1))):
            uv.data[li].uv = (x, y)
    return me


def _material(name, image, colour_keys, init_color, emissive, life, grow, fade, blend):
    from .materials import _set_render_mode
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    out.location = (900, 0)
    em = nt.nodes.new("ShaderNodeEmission")
    em.location = (450, 100)
    tr = nt.nodes.new("ShaderNodeBsdfTransparent")
    tr.location = (450, -100)

    # вік частинки 0..1 за її життя
    pinfo = nt.nodes.new("ShaderNodeParticleInfo")
    pinfo.location = (-700, -200)
    frac = nt.nodes.new("ShaderNodeMath")
    frac.operation = "DIVIDE"
    frac.use_clamp = True
    frac.location = (-700, -400)
    nt.links.new(pinfo.outputs["Age"], frac.inputs[0])
    nt.links.new(pinfo.outputs["Lifetime"], frac.inputs[1])
    # В EEVEE немає Particle Info (Lifetime = 0): беремо середину життя,
    # щоб усі системи було видно; Cycles отримує справжній вік.
    ok = nt.nodes.new("ShaderNodeMath")
    ok.operation = "GREATER_THAN"
    ok.location = (-700, -600)
    nt.links.new(pinfo.outputs["Lifetime"], ok.inputs[0])
    ok.inputs[1].default_value = 0.0
    div = nt.nodes.new("ShaderNodeMix")
    div.data_type = "FLOAT"
    div.location = (-500, -300)
    div.label = "Age (0..1)"
    nt.links.new(ok.outputs[0], div.inputs[0])
    div.inputs[2].default_value = 0.5
    nt.links.new(frac.outputs[0], div.inputs[3])

    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.location = (-300, -150)
    ramp.label = "NiPSysColorModifier"
    els = ramp.color_ramp.elements
    keys = colour_keys or [(0.0, (1, 1, 1, 1)), (1.0, (1, 1, 1, 1))]
    els[0].position, els[0].color = keys[0][0], keys[0][1]
    els[1].position, els[1].color = keys[-1][0], keys[-1][1]
    for t, c in keys[1:-1]:
        e = els.new(t)
        e.color = c
    nt.links.new(div.outputs[0], ramp.inputs[0])

    col = nt.nodes.new("ShaderNodeMix")
    col.data_type = "RGBA"
    col.blend_type = "MULTIPLY"
    col.inputs[0].default_value = 1.0
    col.location = (100, 150)
    col.inputs[6].default_value = (*init_color[:3], 1.0)
    nt.links.new(ramp.outputs["Color"], col.inputs[7])

    alpha = nt.nodes.new("ShaderNodeMath")
    alpha.operation = "MULTIPLY"
    alpha.location = (100, -150)
    nt.links.new(ramp.outputs["Alpha"], alpha.inputs[1])
    alpha.inputs[0].default_value = init_color[3] if len(init_color) > 3 else 1.0

    if image is not None:
        tex = nt.nodes.new("ShaderNodeTexImage")
        tex.image = image
        tex.label = "Base"
        tex.location = (-300, 250)
        mix2 = nt.nodes.new("ShaderNodeMix")
        mix2.data_type = "RGBA"
        mix2.blend_type = "MULTIPLY"
        mix2.inputs[0].default_value = 1.0
        mix2.location = (280, 150)
        nt.links.new(col.outputs[2], mix2.inputs[6])
        nt.links.new(tex.outputs["Color"], mix2.inputs[7])
        colour_out = mix2.outputs[2]
        a2 = nt.nodes.new("ShaderNodeMath")
        a2.operation = "MULTIPLY"
        a2.location = (280, -150)
        nt.links.new(alpha.outputs[0], a2.inputs[0])
        nt.links.new(tex.outputs["Alpha"], a2.inputs[1])
        alpha_out = a2.outputs[0]
    else:
        colour_out, alpha_out = col.outputs[2], alpha.outputs[0]

    # ріст / згасання (Gamebryo змінює розмір, тут — альфу)
    for t, is_grow in ((grow, True), (fade, False)):
        if t and life and t > 0:
            m = nt.nodes.new("ShaderNodeMapRange")
            m.location = (-300, -450 if is_grow else -650)
            m.label = "Grow" if is_grow else "Fade"
            k = min(t / life, 1.0)
            nt.links.new(div.outputs[0], m.inputs["Value"])
            if is_grow:
                m.inputs["From Min"].default_value, m.inputs["From Max"].default_value = 0.0, k
            else:
                m.inputs["From Min"].default_value, m.inputs["From Max"].default_value = 1.0, 1.0 - k
            mul = nt.nodes.new("ShaderNodeMath")
            mul.operation = "MULTIPLY"
            mul.location = (300, -450 if is_grow else -650)
            nt.links.new(alpha_out, mul.inputs[0])
            nt.links.new(m.outputs["Result"], mul.inputs[1])
            alpha_out = mul.outputs[0]

    nt.links.new(colour_out, em.inputs["Color"])
    em.inputs["Strength"].default_value = max(1.0, sum(emissive[:3]) / 3.0) if emissive else 1.0
    if blend == "ADD":
        # SRC_ALPHA, ONE: колір * альфа додається до того, що позаду
        mul = nt.nodes.new("ShaderNodeMath")
        mul.operation = "MULTIPLY"
        mul.location = (300, 0)
        nt.links.new(alpha_out, mul.inputs[0])
        mul.inputs[1].default_value = em.inputs["Strength"].default_value
        nt.links.new(mul.outputs[0], em.inputs["Strength"])
        add = nt.nodes.new("ShaderNodeAddShader")
        add.location = (700, 0)
        nt.links.new(tr.outputs[0], add.inputs[0])
        nt.links.new(em.outputs[0], add.inputs[1])
        nt.links.new(add.outputs[0], out.inputs["Surface"])
    else:
        mix = nt.nodes.new("ShaderNodeMixShader")
        mix.location = (700, 0)
        nt.links.new(alpha_out, mix.inputs[0])
        nt.links.new(tr.outputs[0], mix.inputs[1])
        nt.links.new(em.outputs[0], mix.inputs[2])
        nt.links.new(mix.outputs[0], out.inputs["Surface"])
    _set_render_mode(mat, "BLEND")
    if hasattr(mat, "use_backface_culling"):
        mat.use_backface_culling = False
    return mat


def _sprite_collection(file_name):
    name = f"{file_name}_particle_sprites"
    col = bpy.data.collections.get(name)
    if col is None:
        col = bpy.data.collections.new(name)
        bpy.context.scene.collection.children.link(col)

        def find(lc):
            if lc.collection == col:
                return lc
            for ch in lc.children:
                r = find(ch)
                if r:
                    return r
        lc = find(bpy.context.view_layer.layer_collection)
        if lc is not None:
            lc.exclude = True
    return col


def build(psys, graph, seq_info, nif_path, data_folder, place, warnings, scale=1.0, file_name="NIF"):
    """Об'єкт-випромінювач + налаштування частинок для однієї NiParticleSystem.

    place(obj, вузол) ставить випромінювач туди, де вузол (кістка чи корінь).
    Повертає випромінювач або None."""
    from . import materials
    name = decode(psys.name) or "Particles"
    mods = _modifiers(psys)
    emitter = _first(mods, "NiPSysBoxEmitter", "NiPSysSphereEmitter", "NiPSysCylinderEmitter",
                     "NiPSysMeshEmitter")
    if emitter is None:
        warnings.append(f"Particles '{name}': no supported emitter, skipped")
        return None

    fps = bpy.context.scene.render.fps / bpy.context.scene.render.fps_base
    info = seq_info.get(name, {})
    data = getattr(psys, "data", None)
    max_alive = int(getattr(data, "num_vertices", 0) or 0)

    # форма випромінювача
    me = bpy.data.meshes.new(f"{name}_emitter")
    kind = _cls(emitter)
    if kind == "NiPSysBoxEmitter":
        w, h, d = (max(float(getattr(emitter, a)), 0.5) / 2 for a in ("width", "height", "depth"))
        verts = [(x * w, y * h, z * d) for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)]
        faces = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    else:
        r = max(float(getattr(emitter, "radius", 1.0) or 1.0), 0.5)
        hh = float(getattr(emitter, "height", 0.0) or 0.0) / 2 if kind == "NiPSysCylinderEmitter" else r
        verts = [(r * math.cos(a), r * math.sin(a), z) for z in (-hh, hh)
                 for a in (i * math.tau / 12 for i in range(12))]
        faces = [tuple(range(12)), tuple(range(23, 11, -1))] + \
                [(i, (i + 1) % 12, 12 + (i + 1) % 12, 12 + i) for i in range(12)]
    me.from_pydata(verts, [], faces)
    obj = bpy.data.objects.new(name, me)
    bpy.context.collection.objects.link(obj)
    obj["nif_particles"] = kind
    obj.display_type = "WIRE"
    node = getattr(emitter, "emitter_object", None)
    place(obj, node)

    # налаштування частинок
    mod = obj.modifiers.new("Particles", "PARTICLE_SYSTEM")
    ps = mod.particle_system.settings
    ps.name = f"{name}_settings"
    life = float(getattr(emitter, "life_span", 1.0) or 1.0)
    life_var = float(getattr(emitter, "life_span_variation", 0.0) or 0.0)
    rate = info.get("rate")
    if rate is None:
        ctlr = next((c for c in _controllers(psys) if _cls(c) == "NiPSysEmitterCtlr"), None)
        rate = _float_value(getattr(ctlr, "interpolator", None)) if ctlr else None
        if rate is None and ctlr is not None:
            rate = _float_value(getattr(ctlr, "data", None))
    rate = rate if rate and rate > 0 else (max_alive / life if max_alive else 50.0)

    windows = info.get("windows")
    stop = float(info.get("stop", 0.0) or 0.0)
    if windows:
        t0 = windows[0][0]
        t1 = windows[-1][1] if windows[-1][1] is not None else (stop or t0 + 5.0)
        active = sum(((b if b is not None else t1) - a) for a, b in windows)
    elif windows == []:
        t0 = t1 = active = 0.0
    else:
        t0, t1 = 0.0, (stop or 5.0)
        active = t1 - t0
    if active <= 0:
        obj["nif_particles_inactive"] = True
        t1 = t0 + 1.0 / fps
    count = int(min(max(rate * max(active, 1.0 / fps), 1), MAX_PARTICLES))
    ps.count = count
    ps.frame_start = 1 + t0 * fps
    ps.frame_end = max(1 + t1 * fps, ps.frame_start + 1)
    ps.lifetime = max(life * fps, 1)
    ps.lifetime_random = min(life_var / life, 1.0) if life else 0.0
    ps.emit_from = "VOLUME"
    ps.use_emit_random = True
    ps.physics_type = "NEWTON"
    ps.normal_factor = 0.0
    speed = float(getattr(emitter, "speed", 0.0) or 0.0) * scale / fps * fps  # одиниці / с
    ps.object_align_factor = (0.0, 0.0, speed)
    spread = float(getattr(emitter, "declination_variation", 0.0) or 0.0)
    ps.factor_random = speed * min(math.sin(min(spread, math.pi / 2)), 1.0) + \
        float(getattr(emitter, "speed_variation", 0.0) or 0.0) * scale
    radius = float(getattr(emitter, "initial_radius", 1.0) or 1.0)
    ps.particle_size = max(radius * scale, 1e-4)
    ps.size_random = min(float(getattr(emitter, "radius_variation", 0.0) or 0.0) / radius, 1.0) if radius else 0
    ps.use_rotations = False
    ps.effector_weights.gravity = 0.0
    grav = _first(mods, "NiPSysGravityModifier")
    if grav is not None and int(getattr(grav, "force_type", 0)) == 0:
        ax = grav.gravity_axis
        axis = Vector((ax.x, ax.y, ax.z))
        gobj = getattr(grav, "gravity_object", None)
        if gobj is not None and id(gobj) in graph.world:
            axis = graph.world[id(gobj)].to_3x3() @ axis
        if axis.length:
            axis.normalize()
        g = float(grav.strength) * scale
        # У Blender один напрямок гравітації (-Z): беремо вертикальну складову
        ps.effector_weights.gravity = (g * -axis.z) / 9.81
    ps.render_type = "OBJECT"
    ps.show_unborn = False
    ps.use_dead = False
    obj.show_instancer_for_render = False
    obj.show_instancer_for_viewport = True

    # вигляд
    rel, tex = _texture_path(psys, nif_path, data_folder)
    image = materials._load_image(tex) if tex else None
    if rel and not tex:
        warnings.append(f"Particles '{name}': texture not found '{rel}'")
    cm = _first(mods, "NiPSysColorModifier")
    keys = []
    cdata = getattr(cm, "data", None) if cm is not None else None
    if cdata is not None:
        ks = list(cdata.data.keys)
        tmax = max((float(k.time) for k in ks), default=1.0) or 1.0
        keys = [(float(k.time) / tmax, (k.value.r, k.value.g, k.value.b, k.value.a)) for k in ks]
    ic = getattr(emitter, "initial_color", None)
    init = (ic.r, ic.g, ic.b, ic.a) if ic is not None else (1, 1, 1, 1)
    emissive = None
    for p in getattr(psys, "properties", None) or []:
        if _cls(p) == "NiMaterialProperty":
            e = p.emissive_color
            emissive = (e.r, e.g, e.b)
    gf = _first(mods, "NiPSysGrowFadeModifier")
    grow = float(getattr(gf, "grow_time", 0.0) or 0.0) if gf else 0.0
    fade = float(getattr(gf, "fade_time", 0.0) or 0.0) if gf else 0.0
    mat = _material(f"{name}_mat", image, keys, init, emissive, life, grow, fade, _blend_mode(psys))
    cam = bpy.context.scene.camera
    sprite = bpy.data.objects.new(f"{name}_sprite", _sprite_mesh(f"{name}_sprite", cam is not None))
    sprite.data.materials.append(mat)
    _sprite_collection(file_name).objects.link(sprite)
    ps.instance_object = sprite
    if cam is not None:
        face_camera(sprite, cam)
        ps.use_rotation_instance = True
    obj["nif_particle_texture"] = rel
    return obj


def face_camera(sprite, cam):
    """Тримає площину-спрайт паралельно площині огляду камери."""
    c = sprite.constraints.get("Face camera") or sprite.constraints.new("COPY_ROTATION")
    c.name = "Face camera"
    c.target = cam


def _controllers(block):
    c = getattr(block, "controller", None)
    while c is not None:
        yield c
        c = getattr(c, "next_controller", None)


def build_all(data, graph, nif_path, data_folder, place, warnings, scale=1.0):
    """Системи частинок одного файлу. Повертає випромінювачі."""
    import os
    seq = sequence_emitter_info(data)
    out = []
    file_name = os.path.splitext(os.path.basename(nif_path))[0]
    for b in data.blocks:
        if _cls(b) in ("NiParticleSystem", "NiMeshParticleSystem"):
            try:
                o = build(b, graph, seq, nif_path, data_folder, place, warnings, scale, file_name)
                if o is not None:
                    out.append(o)
            except Exception as e:
                logger.exception("Particle system failed")
                warnings.append(f"Particles '{decode(b.name)}' failed: {e}")
    return out
