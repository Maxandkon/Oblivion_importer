"""
Зброя, що перемикається між піхвами й рукою, і стріла в луку.

Зброя персонажа ставиться двома обмеженнями Child Of: «Sheathed» (вузол з Prn
або піхви) і «Drawn» (рука; лук — ліва рука). Вплив «Drawn» веде властивість
скелета oblivion_weapon_drawn (0 / 1), тож її можна змінювати кнопкою, ставити
ключами.

Лук (Oblivion: AttackBow*.kf):
  - BowMorph (натяг тятиви)   — вага з KF, через obl_morph_<сітка>_<номер>
  - ArrowBone (вузол лука)    — порожній об'єкт, рух з KF через obl_arrowbone_*
  - стріла в руці              — копія Arrow:0 з моделі стріл на ArrowBone, видима
                                між текстовими ключами Attach і Release
Ці значення пишуться в дію скелета як його властивості, тож перемикання
анімації одразу перемикає й лук.

Сагайдак: модель стріл має Arrow1..Arrow5 — видно стільки, скільки стріл
у персонажа (не більше 5). Постріл кількість не зменшує: гра теж показує
стріли в сагайдаку, поки вони є в спорядженні.
"""

from __future__ import annotations

import logging
import os

import bpy
from mathutils import Matrix

logger = logging.getLogger(__name__)

DRAWN_PROP = "oblivion_weapon_drawn"
NOCK_PROP = "obl_arrow_nocked"
ARROW_LOC = "obl_arrowbone_loc"
ARROW_ROT = "obl_arrowbone_rot"
ARROW_REST = "obl_arrowbone_rest"
QUIVER_MAX = 5

def morph_prop(node, index):
    return f"obl_morph_{node}_{index}"


def _ensure_prop(arm, name, value):
    if name not in arm:
        arm[name] = value


def _driver(owner, path, arm, prop, expr="v", index=-1):
    fc = owner.driver_add(path, index) if index >= 0 else owner.driver_add(path)
    d = fc.driver
    d.type = "SCRIPTED"
    for v in list(d.variables):
        d.variables.remove(v)
    v = d.variables.new()
    v.name = "v"
    v.type = "SINGLE_PROP"
    v.targets[0].id_type = "OBJECT"
    v.targets[0].id = arm
    v.targets[0].data_path = prop
    d.expression = expr
    return fc


# Зброя: піхви <-> рука

def _snapshot(objs, arm):
    bpy.context.view_layer.update()
    out = {}
    for o in objs:
        if o.parent == arm and o.parent_type == "BONE" and o.parent_bone in arm.pose.bones:
            B = arm.matrix_world @ arm.pose.bones[o.parent_bone].matrix
            out[o.name] = (o.parent_bone, B.inverted_safe() @ o.matrix_world)
    return out


# Лук за спиною, коли анімацій немає: значення з bowequip.kf стандартного скелета.
BOW_BACK = Matrix((
    (1.0, 0.0, 0.0, -26.7261),
    (0.0, 0.9932, 0.1162, 0.0),
    (0.0, -0.1162, 0.9932, 0.0),
    (0.0, 0.0, 0.0, 1.0),
))

# Анімація діставання зброї з-за спини: на ключі «Attach» рука стоїть там,
# де зброя висить. Беремо це положення з анімації самого скелета.
EQUIP_KF = {"bow": "bowequip.kf", "staff": "staffequip.kf"}


def _find_kf(arm, name):
    from . import anims
    folder = anims.anim_folder(arm)
    if not folder:
        return None
    for rel in anims.list_kf(folder):
        if os.path.basename(rel).lower() == name:
            return os.path.join(folder, rel)
    return None


def equip_offset(arm, wtype, sheath_bone, hand_bone):
    """Положення вузла руки відносно вузла піхов у мить «Attach» анімації
    діставання (простір кісток Blender), або None."""
    from . import kf_import
    cache = f"obl_equip_{wtype}_{sheath_bone}_{hand_bone}"
    if cache in arm:
        v = list(arm[cache])
        return Matrix((v[0:4], v[4:8], v[8:12], v[12:16]))
    path = _find_kf(arm, EQUIP_KF.get(wtype, ""))
    if not path or sheath_bone not in arm.pose.bones or hand_bone not in arm.pose.bones:
        return None
    sc = bpy.context.scene
    ad = arm.animation_data or arm.animation_data_create()
    prev_act = ad.action
    prev_slot = getattr(ad, "action_slot", None)
    prev_frame = sc.frame_current
    # поза скелета без дії лишається такою, якою її востаннє обчислили, —
    # зберігаємо й повертаємо її, інакше персонаж застигне в кадрі анімації
    prev_pose = {pb.name: (pb.rotation_mode, pb.matrix_basis.copy()) for pb in arm.pose.bones}
    acts = []
    try:
        acts = [a for a, _r in kf_import.import_kf_file(path, arm, [])]
        act = acts[0] if acts else None
        if act is None:
            return None
        m = next((m for m in act.pose_markers if m.name.lower() == "attach"), None)
        if m is None:
            return None
        ad.action = act
        if hasattr(act, "slots") and act.slots and getattr(ad, "action_slot", None) is None:
            ad.action_slot = act.slots[0]
        sc.frame_set(m.frame)
        bpy.context.view_layer.update()
        rel = arm.pose.bones[sheath_bone].matrix.inverted_safe() @ arm.pose.bones[hand_bone].matrix
    except Exception:
        logger.exception("equip offset")
        return None
    finally:
        ad.action = prev_act
        if prev_slot is not None and hasattr(ad, "action_slot"):
            try:
                ad.action_slot = prev_slot
            except Exception:
                pass
        for a in acts:
            bpy.data.actions.remove(a)
        for pb in arm.pose.bones:
            mode, basis = prev_pose[pb.name]
            pb.rotation_mode = mode
            pb.matrix_basis = basis
        sc.frame_set(prev_frame)
        bpy.context.view_layer.update()
    arm[cache] = [x for row in rel for x in row]
    return rel


def make_switchable(objs, arm, weapon, mode, warnings):
    """Ставить зброю на обидва місця (Child Of «Sheathed» і «Drawn») і вмикає
    потрібне за mode. Повертає True, якщо вдалося."""
    from . import character
    saved = {o.name: list(o["nif_prn_local"]) for o in objs if o.get("nif_prn_local") is not None}
    character._place_weapon(objs, arm, weapon, "SHEATHED", warnings)
    sheathed = _snapshot(objs, arm)
    for o in objs:                      # посох перевертається лише за спиною
        if o.name in saved:
            o["nif_prn_local"] = saved[o.name]
    character._place_weapon(objs, arm, weapon, "DRAWN", [])
    drawn = _snapshot(objs, arm)
    if not sheathed or not drawn:
        return False
    wtype = weapon.get("type")
    back = None
    if wtype in EQUIP_KF:
        bs0 = next(iter(sheathed.values()))[0]
        bd0 = next(iter(drawn.values()))[0]
        back = equip_offset(arm, wtype, bs0, bd0)
        if back is None and wtype == "bow" and (bs0, bd0) == ("BackWeapon", "Torch"):
            back = BOW_BACK
    _ensure_prop(arm, DRAWN_PROP, 0.0)
    for o in objs:
        if o.name not in sheathed or o.name not in drawn:
            continue
        (bs, ls), (bd, ld) = sheathed[o.name], drawn[o.name]
        if back is not None and not o.get("nif_scabbard"):
            ls = back @ ld
        o.parent = None
        o.matrix_basis = Matrix.Identity(4)
        for c in [c for c in o.constraints if c.name in ("Sheathed", "Drawn")]:
            o.constraints.remove(c)
        c1 = o.constraints.new("CHILD_OF")
        c1.name, c1.target, c1.subtarget = "Sheathed", arm, bs
        c1.inverse_matrix = ls
        c2 = o.constraints.new("CHILD_OF")
        c2.name, c2.target, c2.subtarget = "Drawn", arm, bd
        c2.inverse_matrix = ld
        # обмеження йдуть одне за одним, тож разом діє лише одне з них
        _driver(c1, "influence", arm, f'["{DRAWN_PROP}"]', expr="1 - v")
        _driver(c2, "influence", arm, f'["{DRAWN_PROP}"]')
        o["oblivion_switchable"] = True
    arm[DRAWN_PROP] = 1.0 if mode == "DRAWN" else 0.0
    arm.update_tag()
    return True


def refresh(arm):
    """Зміна властивості з Python не будить драйвери сама — оновлюємо одразу
    скелет, зброю й вікна, щоб перемикання було видно без зняття виділення."""
    arm.update_tag()
    for o in bpy.data.objects:
        if o.get("oblivion_switchable") or o.get("oblivion_bow_part"):
            o.update_tag(refresh={"OBJECT", "DATA"})
    try:
        bpy.context.view_layer.update()
        bpy.context.scene.frame_set(bpy.context.scene.frame_current)
    except Exception:
        pass
    wm = bpy.context.window_manager
    for win in (wm.windows if wm else []):
        for area in win.screen.areas:
            area.tag_redraw()


def set_drawn(arm, drawn):
    if DRAWN_PROP in arm:
        arm[DRAWN_PROP] = 1.0 if drawn else 0.0
        refresh(arm)


def _animates(action, prop):
    path = f'["{prop}"]'
    try:
        from .kf_import import _all_fcurves
        return any(fc.data_path == path for fc in _all_fcurves(action))
    except Exception:
        return False


def on_action_change(arm, action):
    """Після вибору анімації: скидає стан лука (тятива, стріла)."""
    if arm is None:
        return
    rest = arm.get(ARROW_REST)
    if rest is not None:
        r = list(rest)
        arm[ARROW_LOC] = r[0:3]
        arm[ARROW_ROT] = r[3:7]
    if NOCK_PROP in arm:
        arm[NOCK_PROP] = 0.0
    for k in list(arm.keys()):
        if k.startswith("obl_morph_"):
            arm[k] = 0.0
    refresh(arm)


# Лук і стріли

def _nif_nodes(path):
    """{назва вузла: локальна матриця (відносно батька)}, {назва: батько}."""
    from . import nif_parser, nifmath
    data = nif_parser.load_nif(path)
    local, parent = {}, {}

    def walk(n, par):
        name = n.name.decode("latin-1") if isinstance(n.name, bytes) else str(n.name)
        local[name] = nifmath.local_matrix(n)
        parent[name] = par
        for c in getattr(n, "children", None) or []:
            if c is not None:
                walk(c, name)
    for r in data.roots:
        walk(r, None)
    return local, parent


def _root_local(local, parent, name):
    """Матриця вузла відносно кореня файлу."""
    M = Matrix.Identity(4)
    while name is not None and parent.get(name) is not None:
        M = local[name] @ M
        name = parent[name]
    return M


def setup_bow(bow_objs, bow_path, arm, quiver_objs):
    """Морф натягу, ArrowBone і стріла в руці для лука."""
    try:
        local, parent = _nif_nodes(bow_path)
    except Exception:
        logger.exception("bow nodes")
        return
    bow_mesh = None
    for o in bow_objs:
        if o.type == "MESH" and o.data.shape_keys is not None and len(o.data.shape_keys.key_blocks) > 1:
            node = o.name.split(".")[0]
            for i, kb in enumerate(o.data.shape_keys.key_blocks):
                if i == 0:
                    continue
                prop = morph_prop(node, i)
                _ensure_prop(arm, prop, 0.0)
                kb.driver_remove("value")
                _driver(kb, "value", arm, f'["{prop}"]')
            bow_mesh = bow_mesh or o
    if bow_mesh is None:
        bow_mesh = next((o for o in bow_objs if o.type == "MESH"), None)
    if bow_mesh is None or "ArrowBone" not in local:
        return
    # ArrowBone: порожній об'єкт у просторі кореня лука
    mesh_node = bow_mesh.name.split(".")[0]
    M_mesh = _root_local(local, parent, mesh_node) if mesh_node in local else Matrix.Identity(4)
    rest = _root_local(local, parent, "ArrowBone")
    eb = bpy.data.objects.new(f"{bow_mesh.name} ArrowBone", None)
    eb.empty_display_size = 4
    eb.empty_display_type = "ARROWS"
    for c in bow_mesh.users_collection:
        c.objects.link(eb)
    eb.parent = bow_mesh
    eb.matrix_parent_inverse = M_mesh.inverted_safe()
    eb.rotation_mode = "QUATERNION"
    loc, q, _s = rest.decompose()
    arm[ARROW_REST] = list(loc) + list(q)
    arm[ARROW_LOC] = list(loc)
    arm[ARROW_ROT] = list(q)
    for i in range(3):
        _driver(eb, "location", arm, f'["{ARROW_LOC}"][{i}]', index=i)
    for i in range(4):
        _driver(eb, "rotation_quaternion", arm, f'["{ARROW_ROT}"][{i}]', index=i)
    eb["oblivion_weapon"] = bow_mesh.get("oblivion_weapon", "")
    bow_objs.append(eb)

    # стріла в руці — копія Arrow:0 з моделі стріл
    src = next((o for o in quiver_objs or [] if o.type == "MESH" and o.name.split(".")[0].lower() == "arrow:0"), None)
    if src is None:
        return
    _ensure_prop(arm, NOCK_PROP, 0.0)
    a = src.copy()
    a.name = "Arrow (in hand)"
    a.constraints.clear()
    for c in eb.users_collection:
        c.objects.link(a)
    a.parent = eb
    a.parent_type = "OBJECT"
    a.matrix_parent_inverse = Matrix.Identity(4)
    v = list(src.get("nif_prn_local") or [])
    a.matrix_basis = Matrix((v[0:4], v[4:8], v[8:12], v[12:16])) if len(v) == 16 else Matrix.Identity(4)
    a.hide_set(False)
    a.hide_render = False
    # видимість через масштаб: драйвер на hide_viewport вікно не перемальовує
    for i in range(3):
        _driver(a, "scale", arm, f'["{NOCK_PROP}"]', expr="1.0 if v >= 0.5 else 0.0", index=i)
    a["oblivion_bow_part"] = True
    eb["oblivion_bow_part"] = True
    # верхня стріла сагайдака зникає, поки вона на тятиві
    if not src.hide_get():
        for i in range(3):
            sv = float(src.scale[i])
            _driver(src, "scale", arm, f'["{NOCK_PROP}"]', expr=f"0.0 if v >= 0.5 else {sv:.6g}", index=i)
        src["oblivion_bow_part"] = True
    a["oblivion_weapon"] = src.get("oblivion_weapon", "")
    bow_objs.append(a)


def quiver_count(quiver_objs, count):
    """Стріл у сагайдаку видно стільки, скільки їх у персонажа: верхня Arrow:0
    і ще до 5 (Arrow1..Arrow5)."""
    import re
    count = max(0, int(count or 0))
    n = min(QUIVER_MAX, count - 1)
    for o in quiver_objs:
        if o.type != "MESH":
            continue
        name = o.name.split(".")[0].lower()
        m = re.match(r"arrow(\d+):", name)
        if m:
            hide = int(m.group(1)) > n
        elif name == "arrow:0":
            hide = count < 1
        else:
            continue
        o.hide_set(hide)
        o.hide_render = hide


# Інтерфейс

class OBLIVION_OT_change_draw(bpy.types.Operator):
    """Move the selected character's weapon between the sheath and the hand"""
    bl_idname = "oblivion.change_draw"
    bl_label = "Change draw"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        from .panel import get_target
        a = get_target(context)
        return a is not None and DRAWN_PROP in a

    def execute(self, context):
        from .panel import get_target
        arm = get_target(context)
        act = arm.animation_data.action if arm.animation_data else None
        if act is not None and _animates(act, DRAWN_PROP):
            self.report({"WARNING"}, "This animation keys the weapon itself")
        set_drawn(arm, arm.get(DRAWN_PROP, 0.0) < 0.5)
        return {"FINISHED"}


classes = (OBLIVION_OT_change_draw,)


def register_props():
    pass


def unregister_props():
    pass
