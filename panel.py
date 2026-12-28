"""
Бічна панель: View3D > Sidebar (N) > Oblivion.

  Import                  окремий .nif (зі своїм скелетом) або .kf
  Characters & creatures  NPC / гравець (.ess) / істота з даних гри,
                          з налаштуваннями спорядження
  Face                    вирази вибраного персонажа
  Animation               анімації вибраного скелета
  Location                інтер'єри / зовнішні комірки з даних гри
Шляхи й таблиця гри — у налаштуваннях аддону.
"""

import bpy
from bpy.props import StringProperty


def get_target(context):
    """Скелет вибраного: активна арматура або арматура, до якої належить
    активний об'єкт (батько / модифікатор Armature)."""
    a = context.view_layer.objects.active
    if a is None:
        return None
    if a.type == "ARMATURE":
        return a
    p = a.parent
    while p is not None:
        if p.type == "ARMATURE":
            return p
        p = p.parent
    for m in getattr(a, "modifiers", []):
        if m.type == "ARMATURE" and m.object is not None:
            return m.object
    return None


def activate(context, obj):
    """Вибирає й робить активним (замість окремого «цільового» скелета)."""
    if obj is None or obj.name not in context.view_layer.objects:
        return
    for o in context.selected_objects:
        o.select_set(False)
    obj.select_set(True)
    context.view_layer.objects.active = obj


def get_face(context):
    """Контролер голови для активного об'єкта: сам контролер, будь-яка частина
    голови / волосся або будь-що зібраного персонажа (тіло, одяг, скелет)."""
    o = context.view_layer.objects.active
    if o is None:
        return None
    name = o.get("fg_controller")
    if name and name in bpy.data.objects:
        return bpy.data.objects[name]
    p = o
    while p is not None:
        if "oblivion_face" in p:
            return p
        if p.type == "ARMATURE":
            arm = p
            break
        p = p.parent
    else:
        arm = None
    if arm is not None:     # контролер прив'язаний до кістки цього скелета
        for ch in arm.children:
            if "oblivion_face" in ch:
                return ch
    return None


# Оператори

class OBLIVION_OT_set_action(bpy.types.Operator):
    """Play this action on the target skeleton"""
    bl_idname = "oblivion.set_action"
    bl_label = "Use Action"
    bl_options = {"REGISTER", "UNDO"}
    action: StringProperty()  # type: ignore

    def execute(self, context):
        arm = get_target(context)
        act = bpy.data.actions.get(self.action)
        if arm is None or act is None:
            return {"CANCELLED"}
        ad = arm.animation_data or arm.animation_data_create()
        ad.action = act
        if hasattr(act, "slots") and act.slots and ad.action_slot is None:
            ad.action_slot = act.slots[0]
        from . import weapondyn
        weapondyn.on_action_change(arm, act)
        sc = context.scene
        if act.use_frame_range:
            sc.frame_start, sc.frame_end = int(act.frame_start), int(act.frame_end)
        sc.frame_set(sc.frame_start)
        return {"FINISHED"}


class OBLIVION_OT_face_reset(bpy.types.Operator):
    """Set all expression sliders of this head to 0 (FaceGen values live in Object Data and are kept)"""
    bl_idname = "oblivion.face_reset"
    bl_label = "Reset Expressions"
    bl_options = {"REGISTER", "UNDO"}
    def execute(self, context):
        ctrl = get_face(context)
        if ctrl is None:
            return {"CANCELLED"}
        # довжина волосся й службові значення (fg_age тощо) — не вирази, їх не чіпаємо
        for k in list(ctrl.keys()):
            if isinstance(ctrl[k], float) and k != "HairMorph" and not k.startswith(("fg_", "oblivion_", "nif_")):
                ctrl[k] = 0.0
        ctrl.update_tag()
        context.view_layer.update()
        return {"FINISHED"}


class OBLIVION_OT_rest_pose(bpy.types.Operator):
    """Clear the action and return the target skeleton to its rest pose"""
    bl_idname = "oblivion.rest_pose"
    bl_label = "Rest Pose"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        arm = get_target(context)
        if arm is None:
            return {"CANCELLED"}
        if arm.animation_data:
            arm.animation_data.action = None
        for pb in arm.pose.bones:
            pb.matrix_basis.identity()
        from . import weapondyn
        weapondyn.on_action_change(arm, None)
        return {"FINISHED"}


# Панель

class VIEW3D_PT_oblivion(bpy.types.Panel):
    bl_label = "Oblivion"
    bl_idname = "VIEW3D_PT_oblivion"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Oblivion"

    def draw(self, context):
        from . import npc
        layout = self.layout
        scene = context.scene
        db = npc.get_db()

        # нагадування про таблицю гри
        if db is None or npc.table_is_stale(db):
            box = layout.box()
            box.label(text="No game table yet" if db is None else "Game files changed",
                      icon="INFO" if db is None else "ERROR")
            box.label(text="Paths: Edit > Preferences > Add-ons")
            box.operator("oblivion.import_game_data",
                         text="Build Table" if db is None else "Rebuild Table", icon="FILE_REFRESH")

        # окремі файли
        box = layout.box()
        box.label(text="Import", icon="IMPORT")
        row = box.row(align=True)
        row.operator("import_scene.oblivion_nif", text=".nif…")
        row.operator("import_anim.oblivion_kf", text=".kf…")

        # персонажі та істоти
        box = layout.box()
        box.label(text="Characters & creatures", icon="COMMUNITY")
        col = box.column(align=True)
        row = col.row(align=True)
        sub = row.row(align=True)
        sub.enabled = db is not None
        sub.operator("oblivion.build_npc", text="NPC…", icon="USER")
        row.operator("oblivion.build_player", text="Player (.ess)…", icon="FILE")
        sub = col.row(align=True)
        sub.enabled = db is not None
        sub.operator("oblivion.build_creature", text="Creature…", icon="GHOST_ENABLED")
        eq = box.column(align=True)
        eq.prop(scene, "oblivion_with_outfit")
        r = eq.row(align=True)
        r.prop(scene, "oblivion_weapon_mode", expand=True)

        # обличчя
        ctrl = get_face(context)
        if ctrl is not None:
            from .head import EXPRESSION_GROUPS
            box = layout.box()
            box.label(text=f"Face: {ctrl.name}", icon="USER")
            box.operator("oblivion.face_reset", text="Reset Expressions")
            if ctrl.oblivion_facegen.enabled:
                box.label(text="FaceGen sliders: Properties > Object Data", icon="INFO")
            from .head import hair_keys
            known = {"HairMorph"}
            for title, names in EXPRESSION_GROUPS:
                if names == ("HairMorph",):
                    # довжина волосся: сам ключ форми зачіски (без драйвера)
                    hk = hair_keys(ctrl)
                    if hk:
                        c = box.column(align=True)
                        c.label(text=title)
                        c.prop(hk[0], "value", text="Hair length", slider=True)
                    continue
                present = [n for n in names if n in ctrl]
                if not present:
                    continue
                c = box.column(align=True)
                c.label(text=title)
                grid = c.grid_flow(columns=2, align=True)
                for n in present:
                    grid.prop(ctrl, f'["{n}"]', text=n, slider=True)
                known.update(present)
            # службові значення (fg_age тощо) — не вирази, їх не показуємо
            other = [k for k in ctrl.keys() if isinstance(ctrl[k], float) and k not in known
                     and not k.startswith(("fg_", "oblivion_", "nif_"))]
            if other:
                c = box.column(align=True)
                c.label(text="Other")
                for n in other:
                    c.prop(ctrl, f'["{n}"]', text=n, slider=True)

        # анімація
        target = get_target(context)
        if target is not None:
            box = layout.box()
            box.label(text=f"Animation: {target.name}", icon="ACTION")
            from . import anims
            c = box.column(align=True)
            row = c.row(align=True)
            sub = row.row(align=True)
            sub.enabled = bool(anims.anim_folder(target))
            n = len(anims.list_kf(anims.anim_folder(target)))
            sub.operator("oblivion.pick_animation", text=f"Animation… ({n})" if n else "Animation…", icon="IMPORT")
            row.operator("oblivion.rest_pose", text="", icon="ARMATURE_DATA")
            from . import weapondyn
            if weapondyn.DRAWN_PROP in target:
                r2 = c.row(align=True)
                drawn = target.get(weapondyn.DRAWN_PROP, 0.0) >= 0.5
                r2.operator("oblivion.change_draw", text="Sheathe" if drawn else "Draw",
                            icon="TRIA_DOWN" if drawn else "TRIA_UP")
            current = target.animation_data.action if target.animation_data else None
            group = None
            for act in anims.actions_for(target):
                rel = str(act.get("oblivion_kf", ""))
                g = rel.rsplit("/", 1)[0] if "/" in rel else ""
                if g != group:
                    group = g
                    if g:
                        c.label(text=g, icon="FILE_FOLDER")
                label = act.get("oblivion_label", act.name).split(":", 1)[-1]
                op = c.operator("oblivion.set_action", text=label.rsplit("/", 1)[-1],
                                icon="PLAY" if act == current else "ACTION", depress=act == current)
                op.action = act.name

        # локація
        box = layout.box()
        box.label(text="Location", icon="WORLD")
        r = box.row(align=True)
        r.enabled = db is not None
        r.operator("oblivion.import_location", text="Location…", icon="IMPORT")
        r.prop(scene, "oblivion_loc_radius")
        g = box.grid_flow(columns=3, align=True)
        for p in ("oblivion_loc_objects", "oblivion_loc_land", "oblivion_loc_lights", "oblivion_loc_trees",
                  "oblivion_loc_actors", "oblivion_loc_water"):
            g.prop(scene, p, toggle=True)
        box.prop(scene, "oblivion_loc_skip_disabled")
        box.prop(scene, "oblivion_loc_tiling")
        box.prop(scene, "oblivion_loc_rot", text="")


classes = (
    OBLIVION_OT_set_action,
    OBLIVION_OT_rest_pose,
    OBLIVION_OT_face_reset,
    VIEW3D_PT_oblivion,
)


def register_props():
    from bpy.props import EnumProperty, BoolProperty
    bpy.types.Scene.oblivion_with_outfit = BoolProperty(
        name="Outfit", default=True,
        description="Clothes/armour (NPC: starting outfit; player: what is worn in the save)")
    bpy.types.Scene.oblivion_weapon_mode = EnumProperty(
        name="Weapon", default="SHEATHED", items=[
            ("SHEATHED", "Sheathed", "Where the weapon's own Prn tag puts it (side / back)"),
            ("DRAWN", "In hand", "Blade in the right hand, scabbard stays on the hip; bows in the left hand"),
            ("NONE", "No weapon", "")])


def unregister_props():
    for k in ("oblivion_with_outfit", "oblivion_weapon_mode"):
        if hasattr(bpy.types.Scene, k):
            delattr(bpy.types.Scene, k)
