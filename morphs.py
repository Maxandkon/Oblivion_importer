"""
Імпорт ключів форми (морфів).

NIF зберігає анімацію ключів форми в блоках NiGeomMorpherController +
NiMorphData. Кожен морф має назву (напр. "Base", "Bite", "Brow_Up") і зсуви
для кожної вершини.

У Blender: перший морф ("Base") — це Basis (поза спокою), решта — ключі
форми з вершинами база + зсув. Вирази облич (.tri) — окремий формат,
див. head.py / facegen.py.
"""

import logging

import bpy

logger = logging.getLogger(__name__)


def _decode(maybe_bytes) -> str:
    if maybe_bytes is None:
        return ""
    if isinstance(maybe_bytes, bytes):
        return maybe_bytes.decode("utf-8", errors="replace")
    return str(maybe_bytes)


def find_morph_controller(shape_block):
    """Шукає NiGeomMorpherController у ланцюжку контролерів фігури (.next_controller)."""
    ctrl = getattr(shape_block, "controller", None)
    while ctrl is not None:
        if ctrl.__class__.__name__ == "NiGeomMorpherController":
            return ctrl
        ctrl = getattr(ctrl, "next_controller", None)
    return None


def import_morphs_for_shape(obj: bpy.types.Object, shape_block, warnings: list,
                            vertex_mats=None) -> int:
    """Додає до `obj` ключі форми з морфів `shape_block`.

    `vertex_mats` (необов'язково, матриця 4x4 або None на вершину) —
    перетворення, застосоване до вершин при імпорті (сітки зі скіном у позі
    спокою скелета). Відносні зсуви повертаються його 3x3 частиною,
    абсолютні позиції — повною матрицею.

    Повертає кількість створених ключів (0, якщо морфера немає).
    """
    morpher = find_morph_controller(shape_block)
    if morpher is None or morpher.data is None:
        return 0

    md = morpher.data  # NiMorphData
    num_morphs = md.num_morphs
    num_vertices = md.num_vertices

    if num_morphs == 0:
        return 0

    if num_vertices != len(obj.data.vertices):
        warnings.append(
            f"Shape '{_decode(shape_block.name)}': morph data has {num_vertices} "
            f"vertices but mesh has {len(obj.data.vertices)} — skipping morphs"
        )
        return 0

    morphs = list(md.morphs)
    if not morphs:
        return 0

    # Ключ «Basis» у Blender — це вигляд сітки на момент додавання ПЕРШОГО ключа,
    # тож спершу додаємо Basis із поточного стану (поза спокою).
    basis_key = obj.shape_key_add(name="Basis", from_mix=False)

    # Прапорець relative_targets: чи зсуви морфів абсолютні, чи відносні.
    # В Oblivion майже завжди 1 (відносні).
    relative = bool(getattr(md, "relative_targets", 1))

    # morphs[0] («Base») — службовий: або нулі, або копія пози спокою.
    # Його не застосовуємо; він лише означає, що решта морфів — зсуви
    # відносно пози спокою. При створенні ключів morphs[0] пропускаємо.

    created = 0
    for i, morph in enumerate(morphs[1:], start=1):
        frame_name = _decode(morph.frame_name) or f"Morph_{i}"
        key = obj.shape_key_add(name=frame_name, from_mix=False)

        offsets = list(morph.vectors)
        if len(offsets) != num_vertices:
            warnings.append(
                f"Shape '{_decode(shape_block.name)}' morph '{frame_name}': "
                f"vertex count mismatch ({len(offsets)} vs {num_vertices})"
            )
            continue

        # Кожен morph[1:] — зсув від пози спокою: нова позиція = спокій + зсув.
        # Вершини ключа щойно скопійовано з сітки (спокій), тож просто додаємо зсув.
        from mathutils import Vector
        if relative:
            for vi, offset in enumerate(offsets):
                d = Vector((offset.x, offset.y, offset.z))
                M = vertex_mats[vi] if vertex_mats else None
                if M is not None:
                    d = M.to_3x3() @ d
                key.data[vi].co = obj.data.vertices[vi].co + d
        else:
            # абсолютні морфи (рідко в Oblivion) — записуємо напряму
            for vi, offset in enumerate(offsets):
                p = Vector((offset.x, offset.y, offset.z))
                M = vertex_mats[vi] if vertex_mats else None
                key.data[vi].co = (M @ p) if M is not None else p

        # типове значення 0 — повзунок вимкнено
        key.value = 0.0
        created += 1

    try:
        _import_morph_animation(obj, morpher, morphs)
    except Exception:
        logger.exception("Morph animation import failed for %s", obj.name)

    logger.info(
        "Shape '%s': imported %d shape key(s)",
        _decode(shape_block.name), created,
    )
    return created


def _float_keys(interp):
    """Пари (час, значення) з NiFloatInterpolator, або []."""
    fd = getattr(interp, "data", None)
    if fd is None or getattr(fd, "data", None) is None:
        return []
    return [(float(k.time), float(k.value)) for k in fd.data.keys]


def _import_morph_animation(obj, morpher, morphs):
    """Ключові кадри значень ключів форми з інтерполяторів NiGeomMorpherController.

    Ключі ставляться лише морфам, вага яких справді змінюється (більшість
    контролерів Oblivion мають сталу 0 і вмикаються кодом).
    """
    interps = list(getattr(morpher, "interpolators", []) or [])
    if not interps or obj.data.shape_keys is None:
        return
    fps = bpy.context.scene.render.fps / bpy.context.scene.render.fps_base
    kbs = obj.data.shape_keys.key_blocks
    animated = []
    for i, interp in enumerate(interps):
        if i == 0 or i >= len(morphs) or interp is None:
            continue  # морф 0 — база
        keys = _float_keys(interp)
        if len(keys) < 2 or len({round(v, 6) for _t, v in keys}) < 2:
            continue
        name = _decode(morphs[i].frame_name) or f"Morph_{i}"
        if name in kbs:
            animated.append((kbs[name], keys))
    if not animated:
        return
    sk = obj.data.shape_keys
    sk.animation_data_create()
    for kb, keys in animated:
        for t, v in keys:
            kb.value = v
            kb.keyframe_insert("value", frame=1.0 + t * fps)
    if sk.animation_data.action:
        sk.animation_data.action.name = f"{obj.name}-Morphs"
