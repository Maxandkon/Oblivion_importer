"""
Голови Oblivion: збирання частин обличчя раси та підключення .tri / .egm.

Простір координат (перевірено на стандартних людських частинах)
    Усі частини обличчя (голова, вуха, очі, рот, зуби, язик) зберігають
    геометрію в одному «просторі голови»: Z угору, Y уперед, початок — в
    опорній точці голови. Порядок вершин .tri такий самий, як у .nif, тож
    морфи .tri лягають на імпортовану сітку 1:1.

    headhuman.nif має скін (переважно на Bip01 Head); його матриця прив'язки
    для Bip01 Head і є переходом з простору голови у світ. Решта частин
    жорсткі й ставляться з тією ж матрицею. Перетворення їхніх кореневих
    вузлів ігноруються, як і в грі: у рота/зубів/язика лишився поворот
    -90° після експорту FaceGen.

Як поєднуються .nif + .tri + .egm
    * Один Empty-контролер на голову зберігає властивість для кожного виразу
      (Aah, Fear, BlinkLeft, LookUp...); ключі .tri усіх частин ведуться
      драйверами від нього, тож "Aah" відкриває рот одразу на голові, губах,
      зубах і язику.
    * Значення FaceGen (.egm форма / .egt текстура) теж на контролері — в
      Properties > Object Data (fgsystem.py); вони керують ключем "FaceGen"
      кожної частини.
"""

import os
import re
import logging

import bpy

from .materials import game_alpha
from mathutils import Matrix, Vector

from .nifmath import decode
from . import facegen

logger = logging.getLogger(__name__)

PART_KINDS = ("head", "ears", "mouth", "teethlower", "teethupper", "tongue", "eyeleft", "eyeright")
_BODY_WORDS = ("body", "hand", "foot", "feet", "skeleton", "tail", "skirt", "upper", "lower")
FALLBACK_RACE = "imperial"

EXPRESSION_GROUPS = (
    ("Emotions", ("Anger", "Fear", "Happy", "Sad", "Surprise",
                  "DispAnger1", "DispAnger2", "DispAnger3", "DispAnger4",
                  "DispHappy1", "DispHappy2", "DispHappy3", "DispHappy4")),
    ("Brows", ("BrowDownLeft", "BrowDownRight", "BrowInLeft", "BrowInRight",
               "BrowUpLeft", "BrowUpRight")),
    ("Speech", ("Aah", "BigAah", "BigAh", "BMP", "ChJSh", "DST", "Eee", "Eh", "FV",
                "I", "K", "N", "Oh", "OohQ", "R", "Th", "W")),
    ("Eyes", ("BlinkLeft", "BlinkRight", "SquintLeft", "SquintRight",
              "LookUp", "LookDown", "LookLeft", "LookRight")),
    ("Hair", ("HairMorph",)),     # довжина волосся (LNAM у NPC): подовжує / вкорочує довгі зачіски
)


# Пошук частин обличчя раси

def _kind_of(filename: str):
    low = filename.lower()
    if not low.endswith(".nif") or re.search(r"_\d+\.nif$", low):  # *_50.nif = LOD
        return None
    for k in PART_KINDS:
        if low.startswith(k):
            return k
    return ""


def scan_race(race_dir: str, female: bool = False):
    r"""Повертає ({тип: шлях}, [додаткові шляхи], {тип: 'race'|'fallback'}).

    Раси мають лише те, що відрізняється від людського обличчя (ельфи —
    лише вуха), тож решта береться з characters\imperial.
    """
    def collect(directory):
        found, extras = {}, []
        try:
            names = sorted(os.listdir(directory))
        except OSError:
            return found, extras
        for name in names:
            kind = _kind_of(name)
            path = os.path.join(directory, name)
            if kind is None:
                continue
            if kind == "":
                if not any(w in name.lower() for w in _BODY_WORDS):
                    extras.append(path)
                continue
            is_f = "female" in name.lower() or name.lower().endswith("f.nif")
            if kind not in found or (female and is_f and not found[kind][1]) or (not female and found[kind][1] and not is_f):
                found[kind] = (path, is_f)
        return {k: v[0] for k, v in found.items()}, extras

    parts, extras = collect(race_dir)
    source = {k: "race" for k in parts}
    fb_dir = os.path.join(os.path.dirname(os.path.normpath(race_dir)), FALLBACK_RACE)
    if os.path.normcase(os.path.abspath(fb_dir)) != os.path.normcase(os.path.abspath(race_dir)):
        fb, _ = collect(fb_dir)
        for k, p in fb.items():
            if k not in parts:
                parts[k] = p
                source[k] = "fallback"
    return parts, extras, source


def sibling(path: str, ext: str):
    """'.../headhuman.nif' -> '.../headhuman.tri' (без урахування регістру)."""
    from .materials import resolve_ci
    d, n = os.path.split(path)
    return resolve_ci(d, os.path.splitext(n)[0] + ext)


# Ключі форми з .tri / .egm

def _ensure_basis(obj):
    if obj.data.shape_keys is None:
        obj.shape_key_add(name="Basis", from_mix=False)


def _rot(vertex_mats, i):
    if vertex_mats is None or vertex_mats[i] is None:
        return None
    return vertex_mats[i].to_3x3()


def apply_tri(obj, tri, vertex_mats=None, warnings=None):
    """Додає вирази/модифікатори .tri як відносні ключі форми. Повертає назви."""
    mesh = obj.data
    if len(mesh.vertices) != len(tri.vertices):
        if warnings is not None:
            warnings.append(f"'{obj.name}': .tri has {len(tri.vertices)} vertices, mesh has "
                            f"{len(mesh.vertices)} — skipped (LOD/other mesh?)")
        return []
    _ensure_basis(obj)
    basis = mesh.shape_keys.key_blocks[0]
    names = []

    def add(name, deltas):
        kb = mesh.shape_keys.key_blocks.get(name) or obj.shape_key_add(name=name, from_mix=False)
        for i, d in deltas:
            v = Vector(d)
            R = _rot(vertex_mats, i)
            if R is not None:
                v = R @ v
            kb.data[i].co = basis.data[i].co + v
        kb.slider_min, kb.slider_max = 0.0, 1.0
        names.append(name)

    for name, deltas in tri.morphs:
        add(name, list(enumerate(deltas)))
    for name, idx, positions in tri.modifiers:
        base = tri.vertices
        add(name, [(i, (p[0] - base[i][0], p[1] - base[i][1], p[2] - base[i][2]))
                   for i, p in zip(idx, positions)])
    return names


def clear_custom_normals(obj):
    """Збережені нормалі NIF не йдуть за ключами форми (вирази мали б смуги),
    тож нехай Blender рахує гладкі нормалі сам."""
    mesh = obj.data
    try:
        if "custom_normal" in mesh.attributes:          # 5.x
            mesh.attributes.remove(mesh.attributes["custom_normal"])
        elif getattr(mesh, "has_custom_normals", False):
            with bpy.context.temp_override(object=obj, active_object=obj):
                bpy.ops.mesh.customdata_custom_splitnormals_clear()
    except Exception:
        logger.exception("Could not clear custom normals on %s", obj.name)
    if hasattr(mesh, "shade_smooth"):
        mesh.shade_smooth()
    else:
        for p in mesh.polygons:
            p.use_smooth = True


# Контролер і драйвери

def _ensure_prop(ctrl, name, lo, hi):
    if name not in ctrl:
        ctrl[name] = 0.0
        try:
            ctrl.id_properties_ui(name).update(min=lo, max=hi, soft_min=lo, soft_max=hi)
        except Exception:
            pass


HAIR_KEY = "HairMorph"


def hair_keys(ctrl):
    """Ключі HairMorph усіх зачісок цього контролера."""
    out = []
    if ctrl is None:
        return out
    for o in bpy.data.objects:
        if o.type != "MESH" or o.data.shape_keys is None:
            continue
        if o.parent != ctrl and o.get("fg_controller") != ctrl.name:
            continue
        kb = o.data.shape_keys.key_blocks.get(HAIR_KEY)
        if kb is not None:
            out.append(kb)
    return out


def set_hair_length(ctrl, value):
    """Довжина волосся (LNAM у NPC, 0..1) на всі зачіски контролера."""
    for kb in hair_keys(ctrl):
        kb.value = max(0.0, min(1.0, float(value or 0.0)))


def drive_keys(obj, ctrl):
    """Веде всі ключі форми obj (крім бази) від ctrl[назва_ключа]."""
    sk = obj.data.shape_keys
    if sk is None:
        return
    from .fgsystem import FACEGEN_KEY
    for kb in sk.key_blocks[1:]:
        if kb.name == FACEGEN_KEY:
            continue
        if kb.name == HAIR_KEY:
            # довжина волосся — без драйвера: повзунок змінює ключ напряму
            # (у старих Blender драйвер на зачіску давав "Invalid Target Channel")
            kb.driver_remove("value")
            continue
        _ensure_prop(ctrl, kb.name, 0.0, 1.0)
        kb.driver_remove("value")
        fc = kb.driver_add("value")
        drv = fc.driver
        drv.type = "AVERAGE"
        var = drv.variables.new()
        var.name = "v"
        var.type = "SINGLE_PROP"
        var.targets[0].id_type = "OBJECT"
        var.targets[0].id = ctrl
        var.targets[0].data_path = f'["{kb.name}"]'


def parse_facegen_text(text):
    """'0.1, -2, ...' -> (FGGS[50], FGGA[30], FGTS[50] або None)."""
    vals = [float(x) for x in re.split(r"[\s,;]+", text.strip()) if x]
    return vals[:50], vals[50:80], (vals[80:130] if len(vals) > 80 else None)


# Збирання голови

def import_head(race_dir, arm_obj=None, female=False, include_extras=False,
                use_tri=True, use_egm=True, data_folder="", facegen_values=None,
                parts_override=None, extra_paths=None, name=None, hair_color=None,
                eye_texture=None):
    from . import nif_parser, importer, skin, materials
    from .armature import bone_nif_world
    materials.clear_caches()

    warnings, created = [], []
    parts, extras, source = scan_race(race_dir, female=female)
    if parts_override:
        for k, p in parts_override.items():
            if p:
                parts[k] = p
                source[k] = "record"
    if extra_paths:
        extras = list(extra_paths)
        include_extras = True
    if not parts:
        raise ValueError(f"No face parts found in '{race_dir}' or its '{FALLBACK_RACE}' fallback.")
    race = os.path.basename(os.path.normpath(race_dir))

    # контролер
    ctrl = bpy.data.objects.new(name or f"OblivionHead_{race}", None)
    ctrl.empty_display_type = "SPHERE"
    ctrl.empty_display_size = 2.0
    ctrl["oblivion_face"] = race
    bpy.context.collection.objects.link(ctrl)
    if arm_obj is None:
        from . import prefs
        k = prefs.get_import_scale()
        ctrl.scale = (k, k, k)
    created.append(ctrl)

    head_space = Matrix.Identity(4)   # простір голови -> простір арматури / світу
    order = [k for k in PART_KINDS + ("beard",) if k in parts]   # beard: Sheogorath
    jobs = [(k, parts[k]) for k in order] + ([("extra", p) for p in extras] if include_extras else [])

    for kind, path in jobs:
        try:
            data = nif_parser.load_nif(path)
        except Exception as e:
            warnings.append(f"{os.path.basename(path)}: {e}")
            continue
        graph = importer.FileGraph(data)
        ctx = importer._Ctx(path, data_folder, warnings, created, graph)
        for shape in graph.shapes:
            vmats = None
            if getattr(shape, "skin_instance", None) is not None:
                obj = importer._import_skinned_shape(ctx, shape, arm_obj, lambda: ctrl)
                vmats = ctx.last_vertex_mats
                if kind == "head" and "Bip01 Head" in ctx.last_bind:
                    head_space = ctx.last_bind["Bip01 Head"]
                    if arm_obj is None:
                        # окремо: контролер у просторі голови, сітка запечена у світ
                        ctrl.matrix_world = head_space
                        importer._parent_plain(obj, ctrl, head_space.inverted_safe())
            else:
                obj = importer._import_shape(shape, warnings, path, data_folder)
                created.append(obj)
                importer._parent_plain(obj, ctrl, Matrix.Identity(4))
            obj["oblivion_face_part"] = kind
            if kind not in ("head",):
                from .materials import enable_texture_alpha
                enable_texture_alpha(obj.active_material)
            from . import fgsystem
            rot = vmats[0].to_3x3() if vmats and vmats[0] is not None else None
            if use_tri or use_egm:
                fgsystem.attach(obj, path, owner=ctrl, rotation=rot, warnings=warnings,
                                use_tri=use_tri, use_egm=use_egm)
            if kind == "extra" and hair_color is not None:
                _tint(obj, hair_color)
            if kind in ("eyeleft", "eyeright") and eye_texture:
                _retexture(obj, eye_texture)
            if obj.data.shape_keys:
                drive_keys(obj, ctrl)
                clear_custom_normals(obj)

    # ставимо контролер (жорсткі частини йдуть за ним)
    if arm_obj is not None and "Bip01 Head" in arm_obj.data.bones:
        importer._parent_to_bone(ctrl, arm_obj, "Bip01 Head", head_space)
    elif arm_obj is None:
        ctrl.matrix_world = head_space

    from . import fgsystem
    fgsystem.ensure_enabled(ctrl)
    if facegen_values:
        fgsystem.set_values(ctrl, *facegen_values)
    else:
        fgsystem.update_geometry(ctrl)

    missing = [k for k in PART_KINDS if k not in parts]
    if missing:
        warnings.append(f"Parts not found: {', '.join(missing)}")
    fb = [k for k, s in source.items() if s == "fallback"]
    if fb:
        warnings.append(f"From '{FALLBACK_RACE}': {', '.join(fb)}")
    if use_egm and not any(sibling(p, ".egm") for p in parts.values()):
        warnings.append("No .egm files next to the parts — FaceGen face shape (NPC sliders) "
                        "unavailable. Extract headhuman.egm etc. from Oblivion - Meshes.bsa.")
    return {"objects": created, "warnings": warnings, "controller": ctrl, "parts": parts}


def _drop_vertex_colours(mat):
    """Кольори вершин волосся — дані шейдера (R~0.2-0.35, G 0/1, B 1), а не
    колір: прибираємо всі Mix, що множать на них."""
    nt = mat.node_tree
    for mix in [n for n in nt.nodes if n.bl_idname == "ShaderNodeMix"]:
        b = mix.inputs[7]
        if b.is_linked and b.links[0].from_node.bl_idname == "ShaderNodeVertexColor":
            a = mix.inputs[6]
            src = a.links[0].from_socket if a.is_linked else None
            targets = [l.to_socket for l in mix.outputs[2].links]
            nt.nodes.remove(mix)
            if src is not None:
                for t in targets:
                    nt.links.new(src, t)
    for vc in [n for n in nt.nodes if n.bl_idname == "ShaderNodeVertexColor"]:
        nt.nodes.remove(vc)


def _srgb_to_linear(c):
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


HAIR_TINT_SCALE = 2.0 ** 2.2   # колір гри x2 у гамма-просторі, перераховано в лінійний


def _tint(obj, rgb):
    """Колір волосся (HCLR) так, як побудовані NIF зачісок:

    - текстура (Grey.dds, short.dds, Dremora.dds...) нейтрально-сіра й
      тонується: текстура x HCLR x 2;
    - ЗЕЛЕНИЙ канал кольорів вершин — маска: 1 = волосся, 0 = аксесуари зі
      своїм кольором (пов'язки, сережки, роги дремор);
    - сітки без кольорів вершин (аргоніани/каджити) мають кольорові
      текстури й не тонуються.
    """
    mat = obj.active_material
    if mat is None or not mat.use_nodes:
        return
    _drop_vertex_colours(mat)
    mesh = obj.data
    if getattr(mesh, "color_attributes", None) is None or mesh.color_attributes.get("Col") is None:
        obj["hair_tint"] = "none: no vertex colours, coloured texture"
        return
    bsdf = next((n for n in mat.node_tree.nodes if n.bl_idname == "ShaderNodeBsdfPrincipled"), None)
    if bsdf is None:
        return
    col = tuple(_srgb_to_linear(c / 255.0) for c in rgb[:3]) + (1.0,)
    nt = mat.node_tree
    sock = bsdf.inputs["Base Color"]
    src = sock.links[0].from_socket if sock.is_linked else None

    tex = nt.nodes.new("NodeReroute")
    tex.label = "Hair texture"
    tex.location = (-120, 380)
    if src is not None:
        nt.links.new(src, tex.inputs[0])

    mul = nt.nodes.new("ShaderNodeMix")
    mul.data_type, mul.blend_type = "RGBA", "MULTIPLY"
    mul.inputs[0].default_value = 1.0
    mul.label = "Hair colour"
    mul.location = (0, 420)
    nt.links.new(tex.outputs[0], mul.inputs[6])
    if src is None:
        mul.inputs[6].default_value = sock.default_value
    mul.inputs[7].default_value = col

    gain = nt.nodes.new("ShaderNodeVectorMath")
    gain.operation = "SCALE"
    gain.label = "Tint strength"
    gain.location = (180, 420)
    nt.links.new(mul.outputs[2], gain.inputs[0])
    gain.inputs["Scale"].default_value = HAIR_TINT_SCALE

    vc = nt.nodes.new("ShaderNodeVertexColor")
    vc.layer_name = "Col"
    vc.label = "Hair mask (G)"
    vc.location = (-120, 600)
    sep = nt.nodes.new("ShaderNodeSeparateColor")
    sep.location = (60, 600)
    nt.links.new(vc.outputs["Color"], sep.inputs[0])

    mix = nt.nodes.new("ShaderNodeMix")
    mix.data_type, mix.blend_type = "RGBA", "MIX"
    mix.label = "Hair / accessory"
    mix.location = (360, 420)
    nt.links.new(sep.outputs[1], mix.inputs[0])
    nt.links.new(tex.outputs[0], mix.inputs[6])
    if src is None:
        mix.inputs[6].default_value = sock.default_value
    nt.links.new(gain.outputs[0], mix.inputs[7])
    nt.links.new(mix.outputs[2], sock)
    obj["hair_tint"] = "texture x HCLR x2, masked by vertex colour G"


def _retexture(obj, path):
    """Заміняє зображення Base (і нормаль '<нове>_n').

    Якщо текстури з NIF не було на диску (напр. зачіски хаджитів: NIF -> Grey_Mane.dds,
    якого немає, запис HAIR -> Mane.dds), матеріал без слотів — додаємо їх так, як
    їх будує звичайний імпорт: колір (через тонування волосся, якщо воно є), альфу
    для прозорого матеріалу, карту нормалей і маску відблиску з її альфи."""
    from .materials import find_sibling
    mat = obj.active_material
    if mat is None or not mat.use_nodes:
        return
    nt = mat.node_tree
    nrm = find_sibling(path, "_n")
    img = game_alpha(bpy.data.images.load(path, check_existing=True))
    bsdf = next((n for n in nt.nodes if n.bl_idname == "ShaderNodeBsdfPrincipled"), None)

    base = next((n for n in nt.nodes if n.bl_idname == "ShaderNodeTexImage" and n.label == "Base"), None)
    if base is not None:
        base.image = img
    else:
        hub = next((n for n in nt.nodes if n.bl_idname == "NodeReroute" and n.label == "Hair texture"), None)
        if hub is not None:
            base = nt.nodes.new("ShaderNodeTexImage")
            base.image, base.label = img, "Base"
            base.location = (-420, 300)
            nt.links.new(base.outputs["Color"], hub.inputs[0])
        else:
            from .fgsystem import _ensure_base_node
            base = _ensure_base_node(obj, img)
        if bsdf is not None and mat.get("oblivion_mode", "OPAQUE") != "OPAQUE" \
                and not bsdf.inputs["Alpha"].is_linked:
            nt.links.new(base.outputs["Alpha"], bsdf.inputs["Alpha"])

    if not nrm:
        return
    nimg = game_alpha(bpy.data.images.load(nrm, check_existing=True))
    nimg.colorspace_settings.name = "Non-Color"
    n_nrm = next((n for n in nt.nodes if n.bl_idname == "ShaderNodeTexImage" and n.label == "Normal (_n)"), None)
    if n_nrm is not None:
        n_nrm.image = nimg
        return
    if bsdf is None:
        return
    n_nrm = nt.nodes.new("ShaderNodeTexImage")
    n_nrm.image, n_nrm.label = nimg, "Normal (_n)"
    n_nrm.location = (-700, -350)
    n_map = nt.nodes.new("ShaderNodeNormalMap")
    n_map.location = (-300, -350)
    nt.links.new(n_nrm.outputs["Color"], n_map.inputs["Color"])
    if not bsdf.inputs["Normal"].is_linked:
        nt.links.new(n_map.outputs["Normal"], bsdf.inputs["Normal"])
    spec = bsdf.inputs.get("Specular IOR Level") or bsdf.inputs.get("Specular")
    if spec is not None and not spec.is_linked:
        nt.links.new(n_nrm.outputs["Alpha"], spec)


# Окремий .tri -> сітка (коли не вибрано відповідної сітки)

def mesh_from_tri(tri, name):
    mesh = bpy.data.meshes.new(name)
    faces = [tuple(t) for t in tri.triangles] + [tuple(q) for q in tri.quads]
    mesh.from_pydata([tuple(v) for v in tri.vertices], [], faces)
    mesh.update(calc_edges=True)
    if tri.uvs and tri.uv_triangles:
        layer = mesh.uv_layers.new(name="UVMap")
        uvf = list(tri.uv_triangles) + list(tri.uv_quads)
        li = 0
        for poly, uvidx in zip(mesh.polygons, uvf):
            for k, loop_index in enumerate(poly.loop_indices):
                u, v = tri.uvs[uvidx[k]]
                layer.data[loop_index].uv = (u, 1.0 - v)
            li += 1
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    return obj
