"""
Оператори Blender для Oblivion NIF Tools.

Оператор — точка входу для користувача: показує вибір файлу, викликає
розбір та імпорт і повідомляє результат.
"""

import logging
import traceback

import bpy
import os

from bpy.props import StringProperty, BoolProperty, EnumProperty, CollectionProperty
from bpy_extras.io_utils import ImportHelper

logger = logging.getLogger(__name__)


def _weapon_record(path):
    """Запис WEAP за шляхом моделі (meshes/...), якщо є таблиця гри."""
    try:
        from . import npc
        db = npc.get_db()
    except Exception:
        return None
    if not db:
        return None
    p = path.replace("/", "\\").lower()
    i = p.rfind("\\meshes\\")
    rel = p[i + 8:] if i >= 0 else os.path.basename(p)
    for rec in (db.get("weapons") or {}).values():
        if (rec.get("model") or "").replace("/", "\\").lower() == rel:
            return rec
    return None


def _fit_to_character(result, path, arm, weapon_mode, move=True):
    """«From scene»: одяг уже прив'язано до скелета персонажа (його пропорції й
    анімація); зброю ставимо в піхви чи в руку, як при збиранні персонажа.
    Усе кладемо в колекцію персонажа."""
    from . import character
    objs = result.get("objects", [])
    prn = character._prn_of(objs)
    rec = _weapon_record(path)
    if rec is None and prn in ("Weapon", "SideWeapon", "BackWeapon"):
        name = os.path.basename(path).lower()
        kind = "staff" if "staff" in name else ("bow" if prn == "BackWeapon" else "blade1h")
        rec = {"edid": os.path.splitext(os.path.basename(path))[0], "type": kind}
    if rec is not None:
        from . import weapondyn
        mode = weapon_mode if weapon_mode in ("SHEATHED", "DRAWN") else "SHEATHED"
        for o in objs:
            o["oblivion_weapon"] = rec.get("edid", "")
        if not weapondyn.make_switchable(objs, arm, rec, mode, result["warnings"]):
            character._place_weapon(objs, arm, rec, mode, result["warnings"])
        if rec.get("type") == "bow":
            weapondyn.setup_bow(objs, path, arm, [o for o in bpy.data.objects
                                                  if o.get("oblivion_weapon") and o.name.split(".")[0].lower() == "arrow:0"])
    cols = list(arm.users_collection) if move else []
    if cols:
        for o in objs:
            for c in list(o.users_collection):
                if c not in cols:
                    c.objects.unlink(o)
            if cols[0] not in o.users_collection:
                cols[0].objects.link(o)


class IMPORT_OT_oblivion_nif(bpy.types.Operator, ImportHelper):
    """Import a TES IV: Oblivion NIF file."""

    bl_idname = "import_scene.oblivion_nif"
    bl_label = "Import Oblivion NIF"
    bl_options = {"REGISTER", "UNDO"}

    # ImportHelper дає self.filepath через вибір файлу.
    filename_ext = ".nif"
    filter_glob: StringProperty(default="*.nif", options={"HIDDEN"})  # type: ignore
    files: CollectionProperty(type=bpy.types.OperatorFileListElement, options={"HIDDEN", "SKIP_SAVE"})  # type: ignore
    directory: StringProperty(subtype="DIR_PATH", options={"HIDDEN", "SKIP_SAVE"})  # type: ignore

    data_folder_override: StringProperty(  # type: ignore
        name="Data folder",
        description=(
            "Folder that contains 'textures' and 'meshes'. Empty = addon "
            "preferences, then auto-detect by walking up from the .nif"
        ),
        subtype="DIR_PATH",
        default="",
        options={"HIDDEN", "SKIP_SAVE"},   # тека ресурсів береться з налаштувань аддону
    )

    # Прив'язка: спершу чи прив'язувати взагалі, далі звідки брати скелет
    bind_skin: BoolProperty(  # type: ignore
        name="Bind skin",
        description=(
            "Bind skinned meshes (clothing, armour, bodies) to a skeleton and put "
            "weapons on their nodes. Off: import the geometry on its own"
        ),
        default=True,
    )

    skeleton_source: EnumProperty(  # type: ignore
        name="Skeleton",
        description="Where the skeleton for binding comes from",
        items=[
            ("AUTO", "Auto",
             "skeleton.nif next to the file, then by path, then the standard "
             "skeleton from the Assets folder"),
            ("SCENE", "From scene",
             "Bind to the selected character or creature: its skeleton, race "
             "proportions and animation"),
            ("PICK", "Manual", "Choose a skeleton .nif"),
        ],
        default="AUTO",
    )

    use_beast_skeleton: BoolProperty(  # type: ignore
        name="Beastfolk",
        description=(
            "Use the beast skeleton instead of the human one (Argonian / Khajiit). "
            "Only for clothing, armour and weapons that use the shared skeleton; "
            "files with their own skeleton ignore it"
        ),
        default=False,
    )

    weapon_mode: EnumProperty(  # type: ignore
        name="Weapon",
        description="Where a weapon goes on the skeleton (same as the Weapon switch on the panel)",
        items=[
            ("SHEATHED", "Sheathed", "Where the weapon's own Prn tag puts it (side / back)"),
            ("DRAWN", "In hand", "Blade in the right hand, scabbard stays on the hip; bows in the left hand"),
        ],
        default="SHEATHED",
    )

    picked_skeleton_path: StringProperty(  # type: ignore
        name="Skeleton file",
        description="skeleton.nif to bind to (Manual)",
        subtype="FILE_PATH",
        default="",
    )

    def invoke(self, context, event):
        from .panel import get_target
        arm = get_target(context)
        # вибрано персонажа / істоту -> одразу «From scene»
        if arm is not None and (arm.get("oblivion_character") or arm.get("oblivion_creature")):
            self.skeleton_source = "SCENE"
        elif self.skeleton_source == "SCENE":
            self.skeleton_source = "AUTO"
        m = getattr(context.scene, "oblivion_weapon_mode", "SHEATHED")
        self.weapon_mode = m if m in ("SHEATHED", "DRAWN") else "SHEATHED"
        return ImportHelper.invoke(self, context, event)

    def draw(self, context):
        from .panel import get_target
        layout = self.layout
        box = layout.box()
        box.prop(self, "bind_skin", icon="ARMATURE_DATA")
        col = box.column()
        col.enabled = self.bind_skin
        col.row().prop(self, "skeleton_source", expand=True)
        if self.skeleton_source == "AUTO":
            col.prop(self, "use_beast_skeleton")
            note = col.column(align=True)
            note.scale_y = 0.8
            note.label(text="Only for clothing, armour and weapons", icon="INFO")
            note.label(text="that use the shared skeleton")
        elif self.skeleton_source == "SCENE":
            arm = get_target(context)
            if arm is None:
                col.label(text="Select a character first", icon="ERROR")
                col.label(text="(its skeleton or any part of it)")
            else:
                who = arm.get("oblivion_character") or arm.get("oblivion_creature") or arm.name
                col.label(text=f"Bind to: {who}", icon="OUTLINER_OB_ARMATURE")
        else:
            col.prop(self, "picked_skeleton_path")
        # положення зброї — однаково для всіх трьох джерел скелета
        wb = layout.box()
        wb.enabled = self.bind_skin
        wb.row().prop(self, "weapon_mode", expand=True)
        note = wb.row()
        note.scale_y = 0.8
        note.label(text="Only for weapons", icon="INFO")

    def execute(self, context):
        # Імпорт тут, а не на початку файлу: якщо pyffi не завантажиться,
        # оператор покаже зрозумілу помилку, а не зламає весь аддон.
        try:
            from . import nif_parser, importer, prefs
        except ImportError as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}

        data_folder = bpy.path.abspath(self.data_folder_override) if self.data_folder_override \
            else prefs.get_data_folder()

        paths = [os.path.join(self.directory, f.name) for f in self.files if f.name] \
            if self.files and self.directory else [self.filepath]

        scene_arm = None
        if self.bind_skin and self.skeleton_source == "SCENE":
            from .panel import get_target
            scene_arm = get_target(context)
            if scene_arm is None:
                self.report({"ERROR"}, "From scene: select a character (its skeleton or any part) first")
                return {"CANCELLED"}

        n_ok = 0
        skeletons = {}           # файли цього імпорту мають спільний скелет
        for path in paths:
            try:
                data = nif_parser.load_nif(path)
                if scene_arm is not None:
                    result = importer.import_nif(data, path, data_folder=data_folder,
                                                 arm_override=scene_arm)
                    _fit_to_character(result, path, scene_arm, self.weapon_mode)
                else:
                    result = importer.import_nif(
                        data, path,
                        data_folder=data_folder,
                        skeleton_source=self.skeleton_source,
                        use_beast_skeleton=self.use_beast_skeleton,
                        skip_skin_binding=not self.bind_skin,
                        picked_skeleton_path=self.picked_skeleton_path,
                        skeleton_cache=skeletons,
                    )
                    root = result.get("root")
                    if self.bind_skin and root is not None and root.type == "ARMATURE" \
                            and result.get("kind") != "skeleton":
                        _fit_to_character(result, path, root, self.weapon_mode, move=False)
            except ValueError as e:
                self.report({"ERROR"}, f"{os.path.basename(path)}: {e}")
                continue
            except Exception as e:
                logger.exception("Import failed")
                self.report({"ERROR"}, f"{os.path.basename(path)}: {e}\n{traceback.format_exc()}")
                continue
            n_ok += 1
            root = result.get("root")
            if root is not None:
                from .panel import activate
                activate(context, root)
            for w in result["warnings"]:
                logger.warning(w)
                self.report({"WARNING"}, w)
            self.report({"INFO"}, f"Imported {result.get('kind', '?')} NIF: "
                                  f"{len(result['objects'])} object(s) from '{os.path.basename(path)}'")
        return {"FINISHED"} if n_ok else {"CANCELLED"}


class IMPORT_OT_oblivion_kf(bpy.types.Operator, ImportHelper):
    """Import TES IV: Oblivion .kf animations onto a skeleton"""

    bl_idname = "import_anim.oblivion_kf"
    bl_label = "Import Oblivion KF"
    bl_options = {"REGISTER", "UNDO"}

    filename_ext = ".kf"
    filter_glob: StringProperty(default="*.kf", options={"HIDDEN"})  # type: ignore
    files: CollectionProperty(type=bpy.types.OperatorFileListElement, options={"HIDDEN", "SKIP_SAVE"})  # type: ignore
    directory: StringProperty(subtype="DIR_PATH", options={"HIDDEN", "SKIP_SAVE"})  # type: ignore

    in_place: BoolProperty(  # type: ignore
        name="In place",
        description="Keep the root (Bip01) from travelling horizontally (root motion removed)",
        default=False,
    )
    set_scene_range: BoolProperty(  # type: ignore
        name="Set scene frame range",
        description="Fit the scene's start/end frame to the last imported animation",
        default=True,
    )

    def draw(self, context):
        from .panel import get_target
        t = get_target(context)
        self.layout.label(text=f"Skeleton: {t.name if t else 'select one first'}", icon="ARMATURE_DATA")
        self.layout.prop(self, "in_place")
        self.layout.prop(self, "set_scene_range")

    def execute(self, context):
        from . import kf_import, skin
        from .panel import get_target

        paths = [os.path.join(self.directory, f.name) for f in self.files if f.name] \
            if self.files and self.directory else [self.filepath]

        arm = get_target(context)
        if arm is None:
            self.report({"ERROR"}, "Select a skeleton (or anything bound to one) first")
            return {"CANCELLED"}

        from . import anims
        folder = anims.anim_folder(arm)
        warnings, last = [], None
        for path in paths:
            try:
                rel = os.path.relpath(path, folder).replace("\\", "/") if folder and \
                    os.path.abspath(path).lower().startswith(os.path.abspath(folder).lower()) else os.path.basename(path)
                for action in anims.import_for(arm, path, warnings, self.in_place, rel):
                    last = (action, tuple(action.frame_range))
            except Exception as e:
                logger.exception("KF import failed")
                self.report({"ERROR"}, f"{os.path.basename(path)}: {e}")
        for w in warnings:
            logger.warning(w)
            self.report({"WARNING"}, w)
        if last is None:
            return {"CANCELLED"}
        action, (f0, f1) = last
        ad = arm.animation_data or arm.animation_data_create()
        ad.action = action
        if hasattr(action, "slots") and action.slots and ad.action_slot is None:
            ad.action_slot = action.slots[0]
        from . import weapondyn
        weapondyn.on_action_change(arm, action)
        if self.set_scene_range:
            context.scene.frame_start, context.scene.frame_end = int(f0), int(round(f1))
            context.scene.frame_set(int(f0))
        self.report({"INFO"}, f"Imported {len(paths)} KF file(s) onto '{arm.name}'")
        return {"FINISHED"}


# FaceGen: .tri / .egm / ціла голова

def _matching_mesh(context, num_vertices):
    """Активна (або вибрана) сітка з тією ж кількістю вершин, інакше None."""
    cands = [context.view_layer.objects.active] + list(context.selected_objects)
    for o in cands:
        if o is not None and o.type == "MESH" and len(o.data.vertices) == num_vertices:
            return o
    return None


class IMPORT_OT_oblivion_tri(bpy.types.Operator, ImportHelper):
    """Import FaceGen .tri expressions as shape keys on the selected part (or as a new mesh)"""

    bl_idname = "import_scene.oblivion_tri"
    bl_label = "Import Oblivion TRI"
    bl_options = {"REGISTER", "UNDO"}
    filename_ext = ".tri"
    filter_glob: StringProperty(default="*.tri", options={"HIDDEN"})  # type: ignore
    files: CollectionProperty(type=bpy.types.OperatorFileListElement, options={"HIDDEN", "SKIP_SAVE"})  # type: ignore
    directory: StringProperty(subtype="DIR_PATH", options={"HIDDEN", "SKIP_SAVE"})  # type: ignore

    def execute(self, context):
        from . import facegen, head
        paths = [os.path.join(self.directory, f.name) for f in self.files if f.name] \
            if self.files and self.directory else [self.filepath]
        warnings = []
        for path in paths:
            try:
                tri = facegen.read_tri(path)
            except Exception as e:
                self.report({"ERROR"}, f"{os.path.basename(path)}: {e}")
                continue
            obj = _matching_mesh(context, len(tri.vertices))
            if obj is None:
                obj = head.mesh_from_tri(tri, os.path.splitext(os.path.basename(path))[0])
                self.report({"INFO"}, f"No selected mesh with {len(tri.vertices)} vertices: created '{obj.name}'")
            names = head.apply_tri(obj, tri, None, warnings)
            ctrl = obj.parent if (obj.parent and "oblivion_face" in obj.parent) else None
            if ctrl is not None:
                head.drive_keys(obj, ctrl)
            self.report({"INFO"}, f"'{obj.name}': {len(names)} shape key(s) from {os.path.basename(path)}")
        for w in warnings:
            self.report({"WARNING"}, w)
        return {"FINISHED"}


class IMPORT_OT_oblivion_egm(bpy.types.Operator, ImportHelper):
    """Attach a FaceGen .egm (face shape) to the selected part; sliders appear in Object Data"""

    bl_idname = "import_scene.oblivion_egm"
    bl_label = "Import Oblivion EGM"
    bl_options = {"REGISTER", "UNDO"}
    filename_ext = ".egm"
    filter_glob: StringProperty(default="*.egm", options={"HIDDEN"})  # type: ignore

    def execute(self, context):
        from . import facegen, fgsystem
        try:
            egm = facegen.read_egm(self.filepath)
        except Exception as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        obj = None
        for o in [context.view_layer.objects.active] + list(context.selected_objects):
            if o is not None and o.type == "MESH":
                nv = len(o.data.vertices)
                tri = facegen.read_tri(o["fg_tri"]) if o.get("fg_tri") else None
                n_mod = sum(len(i) for _n, i, _p in tri.modifiers) if tri else 0
                if egm.num_vertices in (nv, nv + n_mod):
                    obj = o
                    break
        if obj is None:
            self.report({"ERROR"}, f"Select the face part this .egm belongs to ({egm.num_vertices} vertices)")
            return {"CANCELLED"}
        obj["fg_egm"] = self.filepath
        owner = fgsystem.owner_of(obj) or obj
        fgsystem.ensure_enabled(owner)
        fgsystem._ensure_key(obj)
        fgsystem.update_geometry(owner)
        self.report({"INFO"}, f"FaceGen attached to '{obj.name}' — sliders in Object Data")
        return {"FINISHED"}


class IMPORT_OT_oblivion_head(bpy.types.Operator, ImportHelper):
    """Assemble a whole Oblivion face from a race folder (meshes\\characters\\<race>)"""

    bl_idname = "import_scene.oblivion_head"
    bl_label = "Import Oblivion Head"
    bl_options = {"REGISTER", "UNDO"}
    filename_ext = ".nif"
    filter_glob: StringProperty(default="*.nif", options={"HIDDEN"})  # type: ignore

    attach_to_target: BoolProperty(  # type: ignore
        name="Attach to target skeleton",
        description="Bind the head and parent the face to Bip01 Head of the target skeleton (Sidebar > Oblivion)",
        default=True)
    female: BoolProperty(name="Female parts", description="Prefer *female* part files when a race has them", default=False)  # type: ignore
    include_extras: BoolProperty(  # type: ignore
        name="Extra parts",
        description="Also import other .nif files of the race folder (beards and other race-specific bits)",
        default=False)
    use_tri: BoolProperty(name="Expressions (.tri)", default=True)  # type: ignore
    use_egm: BoolProperty(name="FaceGen (.egm/.egt)", default=True)  # type: ignore
    facegen_text: StringProperty(  # type: ignore
        name="FaceGen values",
        description="Optional: 50 FGGS, 30 FGGA, 50 FGTS coefficients, separated by spaces or commas",
        default="")

    def draw(self, context):
        from . import head
        from .panel import get_target
        layout = self.layout
        race_dir = os.path.dirname(self.filepath) if self.filepath else ""
        if race_dir and os.path.isdir(race_dir):
            parts, extras, source = head.scan_race(race_dir, female=self.female)
            box = layout.box()
            box.label(text=f"Race folder: {os.path.basename(race_dir)}", icon="USER")
            for k in head.PART_KINDS:
                p = parts.get(k)
                icon = "CHECKMARK" if p else "X"
                txt = f"{k}: {os.path.basename(p)}" + (" (imperial)" if source.get(k) == "fallback" else "") if p else f"{k}: —"
                box.label(text=txt, icon=icon)
            for e in extras:
                box.label(text=f"extra: {os.path.basename(e)}", icon="ADD")
        t = get_target(context)
        row = layout.row()
        row.enabled = t is not None
        row.prop(self, "attach_to_target", text=f"Attach to '{t.name}'" if t else "Attach to target skeleton")
        layout.prop(self, "female")
        layout.prop(self, "include_extras")
        layout.prop(self, "use_tri")
        layout.prop(self, "use_egm")
        layout.prop(self, "facegen_text")

    def execute(self, context):
        from . import head, prefs
        from .panel import get_target
        race_dir = os.path.dirname(self.filepath)
        arm = get_target(context) if self.attach_to_target else None
        fg = head.parse_facegen_text(self.facegen_text) if self.facegen_text.strip() else None
        try:
            res = head.import_head(race_dir, arm_obj=arm, female=self.female,
                                   include_extras=self.include_extras, use_tri=self.use_tri,
                                   use_egm=self.use_egm, data_folder=prefs.get_data_folder(),
                                   facegen_values=fg)
        except Exception as e:
            logger.exception("Head import failed")
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        for w in res["warnings"]:
            logger.warning(w)
            self.report({"WARNING"}, w)
        for o in context.selected_objects:
            o.select_set(False)
        res["controller"].select_set(True)
        context.view_layer.objects.active = res["controller"]
        self.report({"INFO"}, f"Head '{res['controller'].name}': {len(res['parts'])} part(s)")
        return {"FINISHED"}
