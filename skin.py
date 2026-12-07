"""
Імпорт скіну — прив'язка сіток NIF до арматур Blender.

Формула скіну (перевірено чисельно на Джиггалагу, привиді, мечі)
    Gamebryo деформує вершину v (у просторі скіну фігури) як

        v_world = сума_i  w_i * BoneWorld_i @ SkinOffset_i @ v

    де SkinOffset_i — NiSkinData.bone_list[i].skin_transform. Загальний
    NiSkinData.skin_transform у розміщення НЕ входить: з ним OuterBody
    привида перевертається, а меч Джиггалага відлітає на 100+ одиниць.

    Поза прив'язки сітки часто НЕ збігається з позою спокою скелета, тож
    ставимо сітку в позу спокою скелета: кожна вершина зсувається на

        M_v = сума_i w_i * RestWorld_i @ SkinOffset_i   (нормовані ваги)

    Після цього модифікатор Armature у спокої нічого не змінює, а анімація
    арматури деформує сітку, як у грі.

Перенесення
    На об'єкті зберігаються для кожної кістки:
        nif_skin_T[кістка] = SkinOffset_i               (не змінюється)
        nif_skin_K[кістка] = RestWorld_i @ SkinOffset_i (поза сітки)
    тож сітку можна перенести на іншу арматуру без повторного імпорту:
        v_new = M_new @ M_old^-1 @ v_current
"""

import logging
from typing import Optional, Dict, List

import bpy
from mathutils import Matrix

from .nifmath import (decode, skin_transform_matrix, matrix_to_list,
                      list_to_matrix)

logger = logging.getLogger(__name__)


# Вибір арматури

def get_bone_names(arm_obj) -> set:
    if arm_obj is None or arm_obj.type != "ARMATURE":
        return set()
    return {b.name for b in arm_obj.data.bones}


def skin_bone_names(shape_block) -> List[str]:
    si = getattr(shape_block, "skin_instance", None)
    if si is None:
        return []
    return [decode(b.name) for b in si.bones if b is not None]


def object_skin_bone_names(obj) -> List[str]:
    """Назви кісток, до яких була прив'язана імпортована сітка."""
    t = obj.get("nif_skin_T")
    if t:
        return list(t.keys())
    return [vg.name for vg in obj.vertex_groups]


def match_score(arm_obj, bone_names) -> float:
    """Частка потрібних кісток, що є в арматурі."""
    names = [n for n in bone_names if n]
    if not names:
        return 0.0
    have = get_bone_names(arm_obj)
    return sum(1 for n in names if n in have) / len(names)


def find_target_armature(bone_names=None) -> Optional[bpy.types.Object]:
    """Вибирає арматуру для прив'язки.

    З bone_names: перемагає арматура з найбільшою часткою цих кісток
    (за рівності — скелети Oblivion, потім активний об'єкт).
    Без bone_names: активна арматура, інакше перша в сцені.
    """
    from .armature import is_oblivion_skeleton
    # Заблоковані скелети ніколи не отримують автоматичної прив'язки.
    armatures = [o for o in bpy.context.scene.objects
                 if o.type == "ARMATURE" and not o.get("oblivion_locked", False)]
    if not armatures:
        return None
    active = bpy.context.view_layer.objects.active

    if bone_names:
        def key(a):
            return (round(match_score(a, bone_names), 3),
                    is_oblivion_skeleton(a),
                    a == active)
        best = max(armatures, key=key)
        return best if match_score(best, bone_names) > 0 else None

    if active is not None and active.type == "ARMATURE":
        return active
    return armatures[0]


# Математика пози прив'язки

def collect_skin(shape_block):
    """Повертає [(назва_кістки, матриця SkinOffset, [(індекс_вершини, вага)])]."""
    si = shape_block.skin_instance
    if si is None or si.data is None:
        return []
    out = []
    for bone_node, bone_data in zip(si.bones, si.data.bone_list):
        if bone_node is None:
            continue
        weights = [(w.index, w.weight) for w in bone_data.vertex_weights if w.weight > 0.0]
        out.append((decode(bone_node.name),
                    skin_transform_matrix(bone_data.skin_transform),
                    weights))
    return out


def blend_vertex_matrices(num_vertices: int, per_bone) -> List[Optional[Matrix]]:
    """per_bone: [(матриця K_i, [(vi, w)])] -> змішана матриця для кожної вершини.

    Вершини без ваги отримують None (що робити — вирішує той, хто викликає).
    """
    acc = [None] * num_vertices
    tot = [0.0] * num_vertices
    for K, weights in per_bone:
        for vi, w in weights:
            if vi >= num_vertices:
                continue
            if acc[vi] is None:
                acc[vi] = K * w
            else:
                acc[vi] = acc[vi] + K * w
            tot[vi] += w
    for vi in range(num_vertices):
        if acc[vi] is not None and tot[vi] > 0 and abs(tot[vi] - 1.0) > 1e-6:
            acc[vi] = acc[vi] * (1.0 / tot[vi])
    return acc


def bind_matrices_for_shape(shape_block, arm_obj, file_world_of_bone: Dict[str, Matrix],
                            warnings: list):
    """Обчислює для кожної кістки K_i = RestWorld_i @ SkinOffset_i.

    RestWorld береться з цільової арматури; кістки, яких у ній немає, беруть
    світову матрицю вузла з самого файлу сітки (сітка виглядає правильно, а
    відсутня кістка потрапляє у звіт).
    Повертає (список скіну, {кістка: K}, відсутні кістки).
    """
    from .armature import bone_nif_world
    skin = collect_skin(shape_block)
    K_of, missing = {}, []
    for name, T, _w in skin:
        W = bone_nif_world(arm_obj, name) if arm_obj is not None else None
        if W is None:
            if arm_obj is not None:
                missing.append(name)
            W = file_world_of_bone.get(name, Matrix.Identity(4))
        K_of[name] = W @ T
    return skin, K_of, missing


# Прив'язка об'єкта Blender

def store_skin_on_object(obj, skin, K_of):
    obj["nif_skin_T"] = {name: matrix_to_list(T) for name, T, _w in skin}
    obj["nif_skin_K"] = {name: matrix_to_list(K_of[name]) for name, _T, _w in skin}


def create_vertex_groups(obj, skin):
    for name, _T, weights in skin:
        vg = obj.vertex_groups.get(name) or obj.vertex_groups.new(name=name)
        # групуємо за вагою, щоб було менше викликів API
        by_w: Dict[float, list] = {}
        for vi, w in weights:
            by_w.setdefault(w, []).append(vi)
        for w, idx in by_w.items():
            vg.add(idx, w, "REPLACE")


def attach_to_armature(obj, arm_obj):
    """Модифікатор Armature + батько. Вершини зі скіном завжди будуються в
    просторі спокою арматури, тож сітка стоїть у її початку координат (і
    успадковує масштаб об'єкта)."""
    mod = next((m for m in obj.modifiers if m.type == "ARMATURE"), None)
    if mod is None:
        mod = obj.modifiers.new(name="Armature", type="ARMATURE")
    mod.object = arm_obj
    mod.use_vertex_groups = True
    obj.parent = arm_obj
    obj.parent_type = "OBJECT"
    obj.matrix_parent_inverse = Matrix.Identity(4)
    obj.matrix_basis = Matrix.Identity(4)


def detach_from_armature(obj):
    mw = obj.matrix_world.copy()
    for m in [m for m in obj.modifiers if m.type == "ARMATURE"]:
        obj.modifiers.remove(m)
    obj.parent = None
    obj.matrix_world = mw


def report_missing(shape_name, arm_obj, missing, warnings):
    if missing:
        warnings.append(
            f"Shape '{shape_name}': {len(missing)} bone(s) not in armature "
            f"'{arm_obj.name}': {', '.join(missing[:5])}"
            + ("..." if len(missing) > 5 else "")
            + ". They keep the mesh file's own bind pose."
        )


# Перенесення наявної сітки на іншу арматуру

def _vertex_weights_from_groups(obj):
    """{індекс_вершини: [(група, вага)]} з груп вершин об'єкта."""
    names = {vg.index: vg.name for vg in obj.vertex_groups}
    out = {}
    for v in obj.data.vertices:
        lst = [(names[g.group], g.weight) for g in v.groups if g.weight > 0 and g.group in names]
        if lst:
            out[v.index] = lst
    return out


def _blend(per_vertex_weights, mats_by_bone, n):
    res = [None] * n
    for vi, lst in per_vertex_weights.items():
        acc, tot = None, 0.0
        for name, w in lst:
            M = mats_by_bone.get(name)
            if M is None:
                continue
            acc = M * w if acc is None else acc + M * w
            tot += w
        if acc is not None and tot > 0:
            res[vi] = acc * (1.0 / tot)
    return res


def rebind_object(obj, arm_obj, warnings: list) -> bool:
    """Переносить імпортовану сітку зі скіном у позу спокою іншої арматури."""
    from .armature import bone_nif_world
    T_store = obj.get("nif_skin_T")
    K_store = obj.get("nif_skin_K")
    if not T_store or not K_store:
        warnings.append(f"'{obj.name}' has no stored NIF skin data (re-import it with v0.4+).")
        return False

    T_of = {k: list_to_matrix(v) for k, v in T_store.items()}
    K_old = {k: list_to_matrix(v) for k, v in K_store.items()}
    K_new, missing = {}, []
    for name, T in T_of.items():
        W = bone_nif_world(arm_obj, name)
        if W is None:
            missing.append(name)
            K_new[name] = K_old[name]
        else:
            K_new[name] = W @ T
    report_missing(obj.name, arm_obj, missing, warnings)

    mesh = obj.data
    n = len(mesh.vertices)
    vw = _vertex_weights_from_groups(obj)
    M_old = _blend(vw, K_old, n)
    M_new = _blend(vw, K_new, n)
    delta = []
    for vi in range(n):
        if M_old[vi] is None or M_new[vi] is None:
            delta.append(None)
        else:
            delta.append(M_new[vi] @ M_old[vi].inverted_safe())

    # Зберігаємо поточні нормалі кутів, щоб повернути і їх.
    try:
        old_normals = [c.vector.copy() for c in mesh.corner_normals]
    except AttributeError:  # Blender < 4.1
        mesh.calc_normals_split()
        old_normals = [l.normal.copy() for l in mesh.loops]

    # Позиції (базова сітка + кожен ключ форми)
    if mesh.shape_keys:
        for kb in mesh.shape_keys.key_blocks:
            for vi, D in enumerate(delta):
                if D is not None:
                    kb.data[vi].co = D @ kb.data[vi].co
    for vi, D in enumerate(delta):
        if D is not None:
            mesh.vertices[vi].co = D @ mesh.vertices[vi].co

    new_normals = []
    for li, loop in enumerate(mesh.loops):
        D = delta[loop.vertex_index]
        nrm = old_normals[li]
        if D is not None:
            nrm = (D.to_3x3() @ nrm).normalized()
        new_normals.append(nrm)
    mesh.normals_split_custom_set(new_normals)
    mesh.update()

    obj["nif_skin_K"] = {k: matrix_to_list(v) for k, v in K_new.items()}
    attach_to_armature(obj, arm_obj)
    return True
