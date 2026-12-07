"""
Імпорт NIF у сцену Blender.

Один загальний шлях для всіх типів файлів Oblivion:

  * скелети (skeleton.nif і скелети істот із сітками й частинками всередині,
    як у привида) -> Armature (+ жорсткі сітки на кістках)
  * сітки зі скіном і пласкими кістками (одяг, Джиггалаг, тіло привида)
    -> сітки в позі спокою зовнішнього скелета, прив'язані до нього
  * сітки зі скіном і власною ієрархією (shirt_gnd.nif, battle.nif)
    -> Armature з файлу + прив'язані сітки
  * жорсткі частини з тегом 'Prn' (голова/руки привида, шоломи, зброя)
    -> на відповідну кістку, якщо є скелет
  * статичні сітки -> Empty для кореня з фігурами під ним, з урахуванням
    усієї ієрархії вузлів

Координати: одиниці NIF 1:1, +Z угору, осі сіток не змінюються.
"""

import os
import glob
import logging

import bpy
from mathutils import Matrix, Vector

from .nifmath import decode as _decode, local_matrix, is_kind

logger = logging.getLogger(__name__)

SHAPE_CLASSES = ("NiTriShape", "NiTriStrips")


# Допоміжне: граф сцени файлу

def _is_shape(block):
    return block is not None and block.__class__.__name__ in SHAPE_CLASSES


def _walk(root):
    """Повертає (блок, батько, світова матриця відносно батька кореня файлу)."""
    stack = [(root, None, Matrix.Identity(4))]
    seen = set()
    while stack:
        block, parent, parent_world = stack.pop()
        if block is None or id(block) in seen:
            continue
        seen.add(id(block))
        world = parent_world @ local_matrix(block) if hasattr(block, "translation") else parent_world
        yield block, parent, world
        for ch in reversed(list(getattr(block, "children", None) or [])):
            stack.append((ch, block, world))


class FileGraph:
    """Світові матриці / батьки всіх NiAVObject одного NIF."""

    def __init__(self, data):
        self.root = data.roots[0]
        self.world = {}
        self.parent = {}
        self.by_name = {}
        for block, parent, world in _walk(self.root):
            self.world[id(block)] = world
            self.parent[id(block)] = parent
            if is_kind(block, "NiNode"):
                self.by_name.setdefault(_decode(block.name), block)
        self.shapes = [b for b, _p, _w in _walk(self.root) if _is_shape(b)]

    def world_of_name(self, name):
        b = self.by_name.get(name)
        return self.world[id(b)] if b is not None else None

    def node_ancestor(self, block):
        p = self.parent.get(id(block))
        while p is not None and not is_kind(p, "NiNode"):
            p = self.parent.get(id(p))
        return p


def _extra_string(block, name: str) -> str:
    """Значення NiStringExtraData з назвою `name` на блоці ('' якщо немає)."""
    items = list(getattr(block, "extra_data_list", None) or [])
    ed = getattr(block, "extra_data", None)
    while ed is not None and ed not in items:  # зв'язаний список у версіях до 10.0
        items.append(ed)
        ed = getattr(ed, "next_extra_data", None)
    for e in items:
        if e is not None and e.__class__.__name__ == "NiStringExtraData" and _decode(e.name) == name:
            return _decode(e.string_data)
    return ""


def _is_rig_file(data, graph) -> bool:
    """Файл має власну ієрархію кісток (скелет або сітка зі своїм ригом)."""
    from . import armature
    if not armature.has_internal_hierarchy(data):
        return False
    has_skin = any(getattr(s, "skin_instance", None) is not None for s in graph.shapes)
    return has_skin or "Bip01" in graph.by_name or not graph.shapes or _animates_nodes(data)


def _animates_nodes(data) -> bool:
    """Вбудована послідовність рухає NiNode цього файлу (пастки, двері,
    WormRootTrap...): вузли стають кістками, щоб анімація програвалася."""
    for b in data.blocks:
        if b.__class__.__name__ == "NiControllerSequence":
            for cb in b.controlled_blocks:
                if _decode(cb.get_controller_type()) == "NiTransformController":
                    return True
    return False


# Основний імпорт

def import_nif(
    data,
    filepath: str,
    data_folder: str = "",
    skeleton_source: str = "AUTO",
    use_beast_skeleton: bool = False,
    skip_skin_binding: bool = False,
    picked_skeleton_path: str = "",
    arm_override=None,
    skeleton_cache=None,
) -> dict:
    """skeleton_cache: спільний для файлів ОДНОГО імпорту, щоб частини тіла,
    вибрані разом, лягли на один скелет. Арматури, вже наявні в сцені,
    не використовуються: кожен імпорт самодостатній (Ctrl+P для прив'язки)."""
    from . import nif_parser, armature, materials

    if not data.roots:
        raise ValueError("NIF has no root blocks — file is malformed or empty.")
    materials.clear_caches()

    kind = nif_parser.classify(data)
    graph = FileGraph(data)
    warnings, created = [], []
    if len(data.roots) > 1:
        warnings.append(f"NIF has {len(data.roots)} root blocks; importing only the first.")

    ctx = _Ctx(filepath, data_folder, warnings, created, graph)
    skin_opts = {
        "skeleton_source": skeleton_source,
        "use_beast_skeleton": use_beast_skeleton,
        "skip_skin_binding": skip_skin_binding,
        "picked_skeleton_path": picked_skeleton_path,
        "cache": skeleton_cache if skeleton_cache is not None else {},
    }

    skinned = [s for s in graph.shapes if getattr(s, "skin_instance", None) is not None]
    rigid = [s for s in graph.shapes if getattr(s, "skin_instance", None) is None]
    prn = _extra_string(graph.root, "Prn")

    # яка арматура?
    arm_obj = None
    own_rig = _is_rig_file(data, graph)
    if own_rig:
        base = os.path.splitext(os.path.basename(filepath))[0]
        name = _armature_name_for(filepath) if not graph.shapes or base.lower().startswith("skeleton") else base + "_rig"
        arm_obj = armature.build_armature(data, name=name, source_path=_norm(filepath))
        created.append(arm_obj)
    elif arm_override is not None and (skinned or prn):
        arm_obj = arm_override
    elif skinned or prn:
        wanted = set()
        for s in skinned:
            wanted.update(_decode(b.name) for b in s.skin_instance.bones if b is not None)
        if prn:
            wanted.add(prn)
        arm_obj = _resolve_armature(filepath, skin_opts, warnings, created, sorted(wanted))

    has_particles = any(b.__class__.__name__ in ("NiParticleSystem", "NiMeshParticleSystem")
                        for b in data.blocks)
    if not graph.shapes and not has_particles:
        _embedded_sequences(data, arm_obj if own_rig else None, warnings, created)
        return {"kind": "skeleton", "objects": created, "warnings": warnings, "root": arm_obj}

    # контейнер для всього, що не прив'язане до кістки
    root_empty = None

    def get_root_empty():
        nonlocal root_empty
        if root_empty is None:
            root_empty = bpy.data.objects.new(_decode(graph.root.name) or "NIF_Root", None)
            root_empty.empty_display_type = "PLAIN_AXES"
            bpy.context.collection.objects.link(root_empty)
            from . import prefs
            root_empty.matrix_world = Matrix.Scale(prefs.get_import_scale(), 4) @ local_matrix(graph.root)
            created.append(root_empty)
        return root_empty

    root_local_inv = local_matrix(graph.root).inverted_safe()

    # фігури зі скіном
    bind = not skip_skin_binding
    for shape in skinned:
        try:
            _import_skinned_shape(ctx, shape, arm_obj if bind else None, get_root_empty)
        except Exception as e:
            logger.exception("Failed to import shape %r", _decode(shape.name))
            warnings.append(f"Shape '{_decode(shape.name)}' failed: {e}")

    # жорсткі фігури
    prn_bone = prn if (arm_obj is not None and not own_rig and prn in arm_obj.data.bones) else ""
    if prn and arm_obj is not None and not own_rig and not prn_bone:
        warnings.append(f"Parent bone '{prn}' (Prn) not found in '{arm_obj.name}'.")

    for shape in rigid:
        try:
            obj = _import_shape(shape, warnings, filepath, data_folder)
            created.append(obj)
            world = graph.world[id(shape)]
            if own_rig and arm_obj is not None:
                node = graph.node_ancestor(shape)
                bone = _decode(node.name) if node is not None else ""
                if bone in arm_obj.data.bones and node is not graph.root:
                    _parent_to_bone(obj, arm_obj, bone, world)
                else:
                    _parent_plain(obj, arm_obj, world)
            elif prn_bone:
                bone_w = armature.bone_nif_world(arm_obj, prn_bone)
                if prn_bone == "Bip01 Head" and _is_character_rig(arm_obj):
                    # Волосся, шоломи, каптури зроблені в просторі голови FaceGen:
                    # позиція кістки голови з осями світу (збігається з прив'язкою
                    # headhuman.nif до 0.01). Вузли кріплення істот
                    # (AttachmentsHead привида...) беруть повну систему кістки.
                    bone_w = Matrix.Translation(bone_w.to_translation())
                # Корінь файлу ставиться на кістку; усе під ним зберігається.
                # Власне перетворення кореня зберігається (головам гоблінів потрібен
                # їхній -90° по Y); скелети істот беруть повну систему кістки (нижче).
                prn_local = local_matrix(graph.root) @ root_local_inv @ world
                _parent_to_bone(obj, arm_obj, prn_bone, bone_w @ prn_local)
                obj["nif_prn"] = prn_bone
                # піхви (вузол 'Scb'): лишаються на тілі, коли зброю витягнуто
                n = graph.parent.get(id(shape))
                while n is not None and n is not graph.root:
                    if _decode(n.name).lower() in ("scb", "scabbard"):
                        obj["nif_scabbard"] = True
                        break
                    n = graph.parent.get(id(n))
                obj["nif_prn_local"] = [v for row in prn_local for v in row]
            else:
                _parent_plain(obj, get_root_empty(), root_local_inv @ world)
        except Exception as e:
            logger.exception("Failed to import shape %r", _decode(shape.name))
            warnings.append(f"Shape '{_decode(shape.name)}' failed: {e}")

    # системи частинок
    if has_particles:
        from . import particles, prefs

        def place(obj, node):
            created.append(obj)
            n = node
            while n is not None:
                nm = _decode(getattr(n, "name", b""))
                if own_rig and arm_obj is not None and nm in arm_obj.data.bones and n is not graph.root:
                    _parent_to_bone(obj, arm_obj, nm, graph.world[id(node)])
                    return
                n = graph.parent.get(id(n))
            w = graph.world.get(id(node), local_matrix(graph.root)) if node is not None else local_matrix(graph.root)
            _parent_plain(obj, get_root_empty(), root_local_inv @ w)

        particles.build_all(data, graph, filepath, data_folder, place, warnings,
                            scale=prefs.get_import_scale())

    # сусідні файли FaceGen (.tri вирази, .egm/.egt обличчя) для кожної сітки
    from . import fgsystem
    for obj in [o for o in created if o.type == "MESH"]:
        try:
            rot = None
            vm = obj.get("nif_vrot")
            if vm is not None and len(vm) == 9:
                rot = Matrix((vm[0:3], vm[3:6], vm[6:9]))
            fgsystem.attach(obj, filepath, rotation=rot, warnings=warnings)
            if obj.data.shape_keys and obj.get("fg_tri"):
                from .head import clear_custom_normals
                clear_custom_normals(obj)
            if obj.oblivion_facegen.enabled:
                fgsystem.update_geometry(obj)
        except Exception as e:
            logger.exception("FaceGen attach failed for %s", obj.name)
            warnings.append(f"'{obj.name}': FaceGen files failed: {e}")

    _embedded_sequences(data, arm_obj if own_rig else None, warnings, created)

    return {"kind": kind, "objects": created, "warnings": warnings,
            "root": arm_obj if arm_obj is not None else root_empty}


class _Ctx:
    def __init__(self, filepath, data_folder, warnings, created, graph):
        self.filepath, self.data_folder = filepath, data_folder
        self.warnings, self.created, self.graph = warnings, created, graph


# Фігури зі скіном

def _import_skinned_shape(ctx, shape, arm_obj, get_root_empty):
    from . import skin

    file_world_of_bone = {}
    for b in shape.skin_instance.bones:
        if b is not None and id(b) in ctx.graph.world:
            file_world_of_bone[_decode(b.name)] = ctx.graph.world[id(b)]

    skin_list, K_of, missing = skin.bind_matrices_for_shape(shape, arm_obj, file_world_of_bone, ctx.warnings)
    n = len(shape.data.vertices)
    vmats = skin.blend_vertex_matrices(n, [(K_of[name], w) for name, _T, w in skin_list])
    fallback = ctx.graph.world[id(shape)]
    vmats = [m if m is not None else fallback for m in vmats]

    obj = _import_shape(shape, ctx.warnings, ctx.filepath, ctx.data_folder, vertex_mats=vmats)
    ctx.created.append(obj)
    ctx.last_vertex_mats = vmats
    ctx.last_bind = K_of
    if vmats and vmats[0] is not None:
        obj["nif_vrot"] = [v for row in vmats[0].to_3x3() for v in row]
    skin.create_vertex_groups(obj, skin_list)
    skin.store_skin_on_object(obj, skin_list, K_of)

    if arm_obj is not None:
        obj.matrix_world = arm_obj.matrix_world
        skin.attach_to_armature(obj, arm_obj)
        skin.report_missing(_decode(shape.name), arm_obj, missing, ctx.warnings)
    else:
        # Без скелета: сітка у власній позі прив'язки файлу
        # (прив'язати можна через Ctrl+P).
        _parent_plain(obj, get_root_empty(), Matrix.Identity(4))
        root_w = get_root_empty().matrix_world.inverted_safe()
        obj.matrix_basis = root_w
    return obj


# Прив'язка до батьків

def _sequence_morphs(seq, created, warnings):
    """Блоки NiGeomMorpherController послідовності -> анімація ключів форми
    (ваги лежать у послідовності, а не на контролері)."""
    fps = bpy.context.scene.render.fps / bpy.context.scene.render.fps_base
    by_name = {}
    for o in created:
        if o.type == "MESH" and o.data.shape_keys is not None:
            by_name.setdefault(o.get("nif_shape") or o.name.rsplit(".", 1)[0], []).append(o)
    n = 0
    for cb in seq.controlled_blocks:
        if _decode(cb.get_controller_type()) != "NiGeomMorpherController":
            continue
        target = _decode(cb.get_variable_2()) or _decode(cb.get_variable_1())
        it = cb.interpolator
        data = getattr(it, "data", None) if it is not None else None
        keys = list(getattr(getattr(data, "data", None), "keys", None) or []) if data is not None else []
        for o in by_name.get(_decode(cb.get_node_name()), []):
            kb = o.data.shape_keys.key_blocks.get(target)
            if kb is None or kb == o.data.shape_keys.reference_key:
                continue
            if not keys:
                v = getattr(it, "float_value", None)
                if v is not None and abs(v) < 3e38:
                    kb.value = float(v)
                continue
            for k in keys:
                kb.value = float(k.value)
                kb.keyframe_insert("value", frame=1 + float(k.time) * fps)
            n += 1
    return n


def _embedded_sequences(data, arm_obj, warnings, created=()):
    """Послідовності NiControllerManager усередині NIF (Equip/Unequip сцен
    кінця гри, цикли ефектів) стають діями на власному ригу файлу; перша
    призначається. Час випромінювачів частинок береться з тих самих
    послідовностей."""
    seqs = [b for b in data.blocks if b.__class__.__name__ == "NiControllerSequence"]
    if not seqs:
        return
    if created:
        try:
            if _sequence_morphs(seqs[0], created, warnings) and len(seqs) > 1:
                warnings.append(f"Shape key animation taken from sequence '{_decode(seqs[0].name)}' only")
        except Exception as e:
            logger.exception("Morph sequence failed")
            warnings.append(f"Morph animation failed: {e}")
    if arm_obj is None:
        has_tr = any(_decode(cb.get_controller_type()) == "NiTransformController"
                     for s in seqs for cb in s.controlled_blocks)
        if has_tr:
            warnings.append(f"File embeds {len(seqs)} sequence(s) moving nodes of a file without "
                            "its own skeleton; node animation is not imported.")
        return
    from . import kf_import
    first = None
    for seq in seqs:
        try:
            action, _rng = kf_import.import_sequence(seq, arm_obj, warnings)
            action.use_fake_user = True
            from . import anims
            anims.tag_action(action, arm_obj, None, _decode(seq.name))
            first = first or (action, _rng)
        except Exception as e:
            logger.exception("Embedded sequence failed")
            warnings.append(f"Sequence '{_decode(seq.name)}' failed: {e}")
    if first:
        action, (f0, f1) = first
        ad = arm_obj.animation_data_create()
        ad.action = action
        if hasattr(action, "slots") and action.slots and getattr(ad, "action_slot", None) is None:
            ad.action_slot = action.slots[0]
        sc = bpy.context.scene
        sc.frame_start, sc.frame_end = int(f0), int(f1)


def _is_character_rig(arm_obj):
    r"""Скелети персонажів (meshes\characters\...): їхнє волосся, шоломи
    й каптури зроблені в просторі голови FaceGen. Скелети істот (гобліни,
    скелети, мінотаври) беруть справжню систему Bip01 Head."""
    if arm_obj.get("oblivion_character"):
        return True
    src = str(arm_obj.get("oblivion_skeleton", "")).replace("/", "\\").lower()
    return "\\characters\\" in src or src.startswith("characters\\")


def _parent_plain(obj, parent, matrix_in_parent):
    obj.parent = parent
    obj.parent_type = "OBJECT"
    obj.matrix_parent_inverse = Matrix.Identity(4)
    obj.matrix_basis = matrix_in_parent


def _parent_to_bone(obj, arm_obj, bone_name, nif_world):
    """Прив'язує `obj` до кістки так, щоб у спокої він був у `nif_world`
    (простір арматури) і рухався за кісткою."""
    bone = arm_obj.data.bones[bone_name]
    bone_frame = bone.matrix_local @ Matrix.Translation((0.0, bone.length, 0.0))
    obj.parent = arm_obj
    obj.parent_type = "BONE"
    obj.parent_bone = bone_name
    obj.matrix_parent_inverse = Matrix.Identity(4)
    obj.matrix_basis = bone_frame.inverted_safe() @ nif_world


# Вибір арматури

def _norm(p):
    return os.path.normcase(os.path.abspath(p)) if p else ""


def _armature_name_for(path):
    """'.../creatures/ghost/skeleton.nif' -> 'ghost_skeleton'. Усі істоти мають
    'skeleton.nif'; назва теки їх розрізняє."""
    folder = os.path.basename(os.path.dirname(os.path.abspath(path)))
    stem = os.path.splitext(os.path.basename(path))[0]
    return f"{folder}_{stem}" if folder else stem


def _resolve_armature(filepath, skin_opts, warnings, created, bone_names):
    from . import skin
    if skin_opts.get("skip_skin_binding"):
        return None
    src = skin_opts.get("skeleton_source", "AUTO")

    if src == "PICK":
        path = skin_opts.get("picked_skeleton_path") or ""
        if not path:
            warnings.append("'Pick file manually' selected but no skeleton file given.")
            return None
        return _load_skeleton_file(bpy.path.abspath(path), warnings, created, skin_opts.get("cache"))

    return _autodetect_skeleton(filepath, skin_opts, warnings, created, bone_names)


def _autodetect_skeleton(filepath, skin_opts, warnings, created, bone_names):
    from . import prefs, skin

    # 1. skeleton*.nif поруч із файлом (істоти)
    nif_dir = os.path.dirname(os.path.abspath(filepath))
    local = sorted(glob.glob(os.path.join(nif_dir, "[sS][kK][eE][lL][eE][tT][oO][nN]*.nif")))
    if local:
        chosen = next((c for c in local if os.path.basename(c).lower() == "skeleton.nif"), local[0])
        if os.path.normcase(os.path.abspath(chosen)) != os.path.normcase(os.path.abspath(filepath)):
            return _load_skeleton_file(chosen, warnings, created, skin_opts.get("cache"))

    # 2. персонаж / одяг -> стандартний людський або звіриний скелет
    parts = [p.lower() for p in nif_dir.replace("\\", "/").split("/") if p]
    is_character = any(p in parts for p in ("characters", "clothes", "armor", "weapons"))
    beast = bool(skin_opts.get("use_beast_skeleton"))
    if "characters" in parts:
        i = parts.index("characters")
        if i + 1 < len(parts) and parts[i + 1] in ("argonian", "khajiit"):
            beast = True
    human_path = prefs.get_default_human_skeleton()
    beast_path = prefs.get_default_beast_skeleton()
    if is_character or beast:
        chosen = beast_path if (beast and beast_path) else human_path
        if beast and not beast_path and human_path:
            warnings.append("Beast skeleton not found in the Data folder; using the human one.")
        if chosen:
            return _load_skeleton_file(chosen, warnings, created, skin_opts.get("cache"))

    # 3. істоти без власного скелета (Джиггалаг використовує людський)
    if human_path and bone_names and all(n.startswith("Bip01") or n == "Weapon" for n in bone_names):
        warnings.append("No skeleton beside the file; using the default human skeleton.")
        return _load_skeleton_file(human_path, warnings, created, skin_opts.get("cache"))

    warnings.append(
        "Could not find a skeleton: none beside the file, none in the scene, "
        "and the Assets folder isn't set in addon preferences. Mesh imported "
        "unbound (parent it to a skeleton with Ctrl+P).")
    return None


def _load_skeleton_file(path, warnings, created, cache=None):
    from . import nif_parser, armature
    if not os.path.exists(path):
        warnings.append(f"Skeleton file does not exist: '{path}'")
        return None
    key = _norm(path)
    if cache is not None and cache.get(key) is not None and cache[key].name in bpy.data.objects:
        return cache[key]
    try:
        skel_data = nif_parser.load_nif(path)
    except Exception as e:
        warnings.append(f"Failed to load skeleton '{path}': {e}")
        return None
    arm_obj = armature.build_armature(skel_data, name=_armature_name_for(path), source_path=key)
    created.append(arm_obj)
    if cache is not None:
        cache[key] = arm_obj
    return arm_obj


# Фігура -> сітка

def _import_shape(shape_block, warnings, nif_filepath, data_folder, vertex_mats=None):
    """Перетворює один NiTriShape/NiTriStrips на об'єкт-сітку Blender.

    vertex_mats: необов'язкові матриці 4x4 для кожної вершини, запечені в
    геометрію (сітки зі скіном у позі спокою скелета). Сам об'єкт має
    одиничне перетворення; розміщує його той, хто викликає.
    """
    name = _decode(shape_block.name) or "UnnamedShape"
    cls = shape_block.__class__.__name__
    db = shape_block.data
    if db is None:
        raise ValueError(f"{cls} '{name}' has no geometry data block")

    verts = [Vector((v.x, v.y, v.z)) for v in db.vertices]
    if not verts:
        raise ValueError(f"{cls} '{name}' has zero vertices")
    normals = [Vector((n.x, n.y, n.z)) for n in db.normals] if (db.has_normals and db.normals) else None

    if vertex_mats is not None:
        for i, M in enumerate(vertex_mats):
            if M is None:
                continue
            verts[i] = M @ verts[i]
            if normals is not None:
                normals[i] = (M.to_3x3() @ normals[i]).normalized()

    if cls == "NiTriShape":
        tris = [(t.v_1, t.v_2, t.v_3) for t in db.triangles]
    else:
        tris = list(_strips_to_triangles(db))
    tris = [t for t in tris if len(set(t)) == 3]

    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([tuple(v) for v in verts], [], tris)
    mesh.update(calc_edges=True)

    if db.num_uv_sets > 0 and len(db.uv_sets) > 0:
        _apply_uvs(mesh, db)

    has_vc = bool(getattr(db, "has_vertex_colors", False)) and len(db.vertex_colors) == len(verts)
    if has_vc:
        attr = mesh.color_attributes.new("Col", "BYTE_COLOR", "POINT")
        flat = []
        for c in db.vertex_colors:
            flat.extend((c.r, c.g, c.b, c.a))
        attr.data.foreach_set("color_srgb" if hasattr(attr.data[0], "color_srgb") else "color", flat)

    if normals is not None:
        if hasattr(mesh, "use_auto_smooth"):  # Blender < 4.1
            mesh.use_auto_smooth = True
        mesh.normals_split_custom_set_from_vertices([tuple(n) for n in normals])

    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)

    try:
        from . import materials
        mat = materials.build_material_for_shape(shape_block, nif_filepath, data_folder,
                                                 has_vertex_colors=has_vc)
        mesh.materials.append(mat)
        if mat.get("nif_missing_texture"):
            warnings.append(f"Shape '{name}': texture not found '{mat['nif_missing_texture']}'. "
                            f"Set the Data folder in addon preferences or the import dialog.")
    except Exception as e:
        logger.exception("Material build failed for %s", name)
        warnings.append(f"Shape '{name}' material failed: {e}")

    try:
        from . import morphs
        morphs.import_morphs_for_shape(obj, shape_block, warnings, vertex_mats=vertex_mats)
    except Exception as e:
        logger.exception("Morph import failed for %s", name)
        warnings.append(f"Shape '{name}' morphs failed: {e}")

    return obj


def _strips_to_triangles(data_block):
    """Смуги трикутників -> трикутники з чергуванням обходу (вироджені відкидаються)."""
    for strip in data_block.points:
        idx = list(strip)
        for i in range(len(idx) - 2):
            a, b, c = idx[i], idx[i + 1], idx[i + 2]
            if a == b or b == c or a == c:
                continue
            yield (a, b, c) if i % 2 == 0 else (a, c, b)


def _apply_uvs(mesh, data_block):
    """UV вершин NIF -> UV петель Blender (V перевернуто)."""
    uvs = [(uv.u, 1.0 - uv.v) for uv in data_block.uv_sets[0]]
    layer = mesh.uv_layers.new(name="UVMap")
    vidx = [0] * len(mesh.loops)
    mesh.loops.foreach_get("vertex_index", vidx)
    flat = []
    for vi in vidx:
        flat.extend(uvs[vi])
    layer.data.foreach_set("uv", flat)


def _block_local_matrix(block):
    """Лишено для старих викликів; тепер спільна (транспонована) конвенція."""
    return local_matrix(block)
