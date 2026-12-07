"""
Спільна математика NIF <-> Blender.

Усі модулі перетворюють NIF лише через цей файл, тож у аддоні одна конвенція:

- Matrix33 з NIF/PyFFI — це ТРАНСПОНОВАНА матриця повороту Blender
  (перевірено: кватерніон KF як матриця mathutils збігається з
  транспонованим поворотом NiNode до 1e-4).
- Кватерніони KF — (w, x, y, z), 1:1 з mathutils.Quaternion.
- Ключі повороту XYZ (rotation_type 4) — кути Ейлера в радіанах, порядок
  'XYZ' Blender (перевірено на позах спокою скелетів).
"""

from mathutils import Matrix, Quaternion, Vector

# PyFFI позначає «немає значення» в інтерполяторах як -FLT_MAX.
FLT_INVALID = 3.0e38


def is_valid_float(x) -> bool:
    return abs(x) < FLT_INVALID


def rotation_matrix33(r) -> Matrix:
    """Matrix33 NIF -> 3x3 Blender (транспонована)."""
    return Matrix((
        (r.m_11, r.m_21, r.m_31),
        (r.m_12, r.m_22, r.m_32),
        (r.m_13, r.m_23, r.m_33),
    ))


def trs_matrix(translation, rotation33: Matrix, scale: float) -> Matrix:
    return (Matrix.Translation(translation)
            @ rotation33.to_4x4()
            @ Matrix.Diagonal((scale, scale, scale, 1.0)))


def local_matrix(block) -> Matrix:
    """Локальне перетворення будь-якого NiAVObject (NiNode, NiTriShape...)."""
    t = block.translation
    return trs_matrix(Vector((t.x, t.y, t.z)), rotation_matrix33(block.rotation), float(block.scale))


def skin_transform_matrix(st) -> Matrix:
    """Структура SkinTransform з NiSkinData / кістки (поворот, переміщення, масштаб)."""
    t = st.translation
    return trs_matrix(Vector((t.x, t.y, t.z)), rotation_matrix33(st.rotation), float(st.scale))


def matrix_to_list(m: Matrix):
    return [v for row in m for v in row]


def list_to_matrix(values) -> Matrix:
    v = list(values)
    return Matrix((v[0:4], v[4:8], v[8:12], v[12:16]))


def quat_from_nif(q) -> Quaternion:
    return Quaternion((q.w, q.x, q.y, q.z))


def decode(maybe_bytes) -> str:
    if maybe_bytes is None:
        return ""
    if isinstance(maybe_bytes, bytes):
        return maybe_bytes.decode("utf-8", errors="replace")
    return str(maybe_bytes)


def is_kind(block, class_name: str) -> bool:
    """isinstance за назвою з урахуванням ієрархії класів PyFFI.

    `block.__class__.__name__ == "NiNode"` пропускає NiBSAnimationNode,
    NiBillboardNode, NiBSParticleNode, RootCollisionNode..., які теж є NiNode.
    PyFFI будує справжні підкласи Python, тож обходимо MRO.
    """
    if block is None:
        return False
    return any(c.__name__ == class_name for c in type(block).__mro__)
