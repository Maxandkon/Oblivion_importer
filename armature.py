"""
Імпорт арматури (скелета).

Будує об'єкти Armature з ієрархії вузлів NiNode: файли скелета
(skeleton.nif, skeletonbeast.nif) і файли з власною ієрархією (ефекти,
пастки, сцени кінця гри).

Кожен NiNode має локальне перетворення відносно батька; світове
положення кістки — добуток локальних від кореня. Голова кістки — світова
позиція вузла, хвіст — голова першої дочірньої. Точні матриці NIF
зберігаються у властивостях кісток, тож скін і анімації не залежать від
roll Blender.
"""

import logging
from typing import Dict, List, Optional, NamedTuple

import bpy
from mathutils import Matrix, Vector

logger = logging.getLogger(__name__)


# Допоміжні функції без bpy

def _decode(maybe_bytes) -> str:
    if maybe_bytes is None:
        return ""
    if isinstance(maybe_bytes, bytes):
        return maybe_bytes.decode("utf-8", errors="replace")
    return str(maybe_bytes)


def local_matrix(block) -> Matrix:
    """Локальне перетворення NIF як матриця Blender (транспонування — див. nifmath)."""
    from .nifmath import local_matrix as _lm
    return _lm(block)


def _is_node(block) -> bool:
    from .nifmath import is_kind
    return is_kind(block, "NiNode")


class SkeletonData(NamedTuple):
    """Підготовлена структура скелета. Ключі — id(NiNode), бо блоки NIF не хешуються."""
    nodes: List           # вузли NiNode у порядку обходу в глибину
    parent_of: Dict       # id(вузла) -> батьківський NiNode (None для кореня)
    children_of: Dict     # id(вузла) -> список дочірніх NiNode
    world_of: Dict        # id(вузла) -> світова матриця 4x4
    name_of: Dict         # id(вузла) -> унікальна назва кістки
    root: object          # кореневий NiNode


def collect_skeleton(root_node) -> SkeletonData:
    """Обхід дерева NiNode від кореня. Без bpy.

    Повертає SkeletonData, де вузли йдуть від батьків до дітей, тож
    одного проходу досить і для матриць, і для кісток.
    """
    nodes: List = []
    parent_of: Dict = {}
    children_of: Dict = {}
    visited = set()

    def collect(node, parent):
        if id(node) in visited:
            return
        if not _is_node(node):
            return
        visited.add(id(node))
        nodes.append(node)
        parent_of[id(node)] = parent
        children_of[id(node)] = []

        if hasattr(node, "children"):
            for c in node.children:
                if c is not None and _is_node(c):
                    children_of[id(node)].append(c)
                    collect(c, node)

    collect(root_node, None)

    # Світові матриці: вузли йдуть від батьків до дітей,
    # тож батько вже пораховано.
    world_of: Dict = {}
    for n in nodes:
        local = local_matrix(n)
        parent = parent_of[id(n)]
        if parent is None:
            world_of[id(n)] = local
        else:
            world_of[id(n)] = world_of[id(parent)] @ local

    # Унікальні назви: NIF дозволяє однакові назви вузлів, Blender — ні.
    name_of: Dict = {}
    used: set = set()
    for n in nodes:
        raw = _decode(n.name) or f"Bone_{id(n)}"
        nm = raw
        if nm in used:
            i = 1
            while f"{raw}.{i:03d}" in used:
                i += 1
            nm = f"{raw}.{i:03d}"
        used.add(nm)
        name_of[id(n)] = nm

    return SkeletonData(
        nodes=nodes,
        parent_of=parent_of,
        children_of=children_of,
        world_of=world_of,
        name_of=name_of,
        root=root_node,
    )


# Визначення форми дерева

def has_internal_hierarchy(data) -> bool:
    """Чи має NIF власну ієрархію кісток (щонайменше два вузли з дочірніми NiNode)."""
    count = 0
    for b in data.blocks:
        if not _is_node(b):
            continue
        for c in (b.children or []):
            if c is not None and _is_node(c):
                count += 1
                break  # достатньо знати, чи є хоч одна дочірня
        if count >= 2:
            return True
    return False


def is_skeleton_only(data) -> bool:
    """Чи в NIF немає жодної фігури — лише кістки."""
    for b in data.blocks:
        if b.__class__.__name__ in ("NiTriShape", "NiTriStrips"):
            return False
    return True


# Створення арматури Blender

def build_armature(data, name: str = "Armature", source_path: str = "") -> bpy.types.Object:
    """Арматура Blender з NIF, що має власну ієрархію."""
    if not data.roots:
        raise ValueError("NIF has no root blocks")
    skel = collect_skeleton(data.roots[0])
    arm_obj = _build_armature_from_skeleton(skel, name)
    # Позначка скелета Oblivion, щоб відрізняти його від інших арматур.
    arm_obj["oblivion_skeleton"] = source_path or name
    return arm_obj


def _build_armature_from_skeleton(skel: SkeletonData, name: str) -> bpy.types.Object:
    """Арматура Blender з SkeletonData.

    1. Визначаємо «передню» вісь.
    2. Поправка осей через axis_conversion.
    3. У режимі редагування для кожної кістки (від батьків до дітей)
       ставимо матрицю в просторі арматури: nif @ correction_inv.
    4. Виправляємо довжини кісток.
    """
    import math
    from bpy_extras.io_utils import axis_conversion

    # Крок 1: визначаємо «передню» вісь NIF
    AXIS_NAMES = ["X", "Y", "Z", "-X", "-Y", "-Z"]
    axis_counts = [0] * 6
    for n in skel.nodes:
        t = n.translation
        coords = (t.x, t.y, t.z)
        abs_coords = tuple(abs(c) for c in coords)
        max_idx = max(range(3), key=abs_coords.__getitem__)
        if abs_coords[max_idx] < 1e-4:
            continue
        if coords[max_idx] < 0:
            max_idx += 3
        axis_counts[max_idx] += 1

    forward_idx = max(range(6), key=axis_counts.__getitem__)
    from_forward = AXIS_NAMES[forward_idx]
    forward_base = from_forward.lstrip("-")
    candidates = [a for a in ("Z", "Y", "X") if a != forward_base]
    from_up = candidates[0]
    logger.info(
        "Detected NIF orientation: forward=%s up=%s (axis tallies: %s)",
        from_forward, from_up,
        dict(zip(AXIS_NAMES, axis_counts)),
    )

    correction = axis_conversion(
        from_forward=from_forward,
        from_up=from_up,
    ).to_4x4()
    correction_inv = correction.inverted()

    # Крок 2: будуємо кістки в режимі редагування
    if bpy.context.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")

    arm_data = bpy.data.armatures.new(name)
    arm_data.display_type = "STICK"
    arm_obj = bpy.data.objects.new(name, arm_data)
    bpy.context.collection.objects.link(arm_obj)
    try:
        from . import prefs
        k = prefs.get_import_scale()
    except Exception:
        k = 1.0
    arm_obj.scale = (k, k, k)      # кістки лишаються в ігрових одиницях, KF не треба масштабувати

    for o in bpy.context.selected_objects:
        o.select_set(False)
    arm_obj.select_set(True)
    bpy.context.view_layer.objects.active = arm_obj
    bpy.ops.object.mode_set(mode="EDIT")

    eb_for_id: Dict = {}

    # Один прохід від батьків до дітей. Для кожної кістки:
    # 1. створюємо кістку з тимчасовим хвостом (нульову довжину Blender видалить);
    # 2. ставимо матрицю в просторі арматури з поправкою осей (як у niftools);
    # 3. лише потім задаємо батька, інакше Blender перерахує матрицю.
    for n in skel.nodes:
        bone_name = skel.name_of[id(n)]
        eb = arm_data.edit_bones.new(bone_name)
        # тимчасовий хвіст, щоб довжина була > 0
        eb.tail = Vector((0.0, 1.0, 0.0))
        # Поправка осей до матриці в просторі арматури —
        # обов'язково ДО призначення батька.
        nif_arm_space = skel.world_of[id(n)]
        eb.matrix = nif_arm_space @ correction_inv
        eb_for_id[id(n)] = eb

        # Батько: матриця в просторі арматури не змінюється.
        parent = skel.parent_of[id(n)]
        if parent is not None and id(parent) in eb_for_id:
            eb.parent = eb_for_id[id(parent)]

    # Крок 3: довжини кісток
    # Не кінцева кістка: середня відстань до голів дочірніх.
    # Кінцева: довжина батька.
    for n in skel.nodes:
        bone_name = skel.name_of[id(n)]
        if bone_name not in arm_data.edit_bones:
            continue
        eb = arm_data.edit_bones[bone_name]
        if eb.parent is None:
            continue
        kids = skel.children_of[id(n)]
        if kids:
            mean_child = Vector()
            n_kids = 0
            for kid in kids:
                kid_name = skel.name_of[id(kid)]
                if kid_name in arm_data.edit_bones:
                    mean_child = mean_child + arm_data.edit_bones[kid_name].head
                    n_kids += 1
            if n_kids > 0:
                mean_child = mean_child * (1.0 / n_kids)
                length = (eb.head - mean_child).length
                if length < 0.01:
                    length = 0.25
                eb.length = length
        else:
            eb.length = eb.parent.length

    bpy.ops.object.mode_set(mode="OBJECT")

    # Зберігаємо точні матриці NIF кожної кістки і поправку осей:
    # прив'язка скіну та імпорт KF беруть їх, а не roll кістки Blender.
    #     bone.matrix_local == nif_world @ correction_inv
    from .nifmath import matrix_to_list
    arm_data["nif_correction"] = matrix_to_list(correction)
    for n in skel.nodes:
        bone_name = skel.name_of[id(n)]
        if bone_name in arm_data.bones:
            arm_data.bones[bone_name]["nif_world"] = matrix_to_list(skel.world_of[id(n)])

    # Локальні матриці NIF — у властивостях поз-кісток.
    for n in skel.nodes:
        bone_name = skel.name_of[id(n)]
        if bone_name not in arm_obj.pose.bones:
            continue
        local = local_matrix(n)
        arm_obj.pose.bones[bone_name]["nif_local_matrix"] = [
            list(row) for row in local
        ]

    logger.info("Created armature '%s' with %d bones", name, len(skel.nodes))
    return arm_obj


# Доступ до збережених даних (скін, KF)

def get_correction(arm_obj) -> Matrix:
    """Поправка осей, з якою зібрано арматуру (одинична, якщо невідомо)."""
    from .nifmath import list_to_matrix
    vals = arm_obj.data.get("nif_correction")
    if vals is None or len(vals) != 16:
        return Matrix.Identity(4)
    return list_to_matrix(vals)


def bone_nif_world(arm_obj, bone_name: str):
    """Матриця спокою кістки в просторі арматури NIF, або None.

    Для арматур зі старих версій аддону відновлюється з матриці кістки
    та збереженої поправки.
    """
    from .nifmath import list_to_matrix
    bone = arm_obj.data.bones.get(bone_name)
    if bone is None:
        return None
    vals = bone.get("nif_world")
    if vals is not None and len(vals) == 16:
        return list_to_matrix(vals)
    return bone.matrix_local @ get_correction(arm_obj)


def is_oblivion_skeleton(obj) -> bool:
    return obj is not None and obj.type == "ARMATURE" and "oblivion_skeleton" in obj
