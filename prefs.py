"""
Налаштування аддону (зберігаються між сеансами Blender).

- Assets folder — видобуті з BSA meshes / textures / facegen: звідси
  беруться текстури, стандартні скелети (meshes/characters/_male/) і si.ctl.
- Game folder — тека гри з Oblivion.esm, з якої будується таблиця.
- Імпорт: масштаб, прозорість (Alpha Blend / Dithered, Backface Culling,
  Show Backface).
"""

import os

import bpy
from bpy.props import StringProperty


# Шляхи відносно теки ресурсів, де Bethesda зберігає стандартні скелети.
HUMAN_SKELETON_REL = os.path.join("meshes", "characters", "_male", "skeleton.nif")
BEAST_SKELETON_REL = os.path.join("meshes", "characters", "_male", "skeletonbeast.nif")


class OblivionAddonPreferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    data_folder: StringProperty(  # type: ignore
        name="Assets folder",
        description=(
            "Folder with the files extracted from the game's BSA archives: "
            "meshes\\, textures\\ and facegen\\ (si.ctl). NIF textures, skeletons, "
            "race parts and FaceGen data are looked up here"
        ),
        subtype="DIR_PATH",
        default="",
    )

    game_folder: StringProperty(  # type: ignore
        name="Game folder",
        description="Oblivion's install folder (or its Data folder): Oblivion.esm and the plugins "
                    "are read from here to build the NPC/race/item table",
        subtype="DIR_PATH",
        default="",
    )


    face_table: StringProperty(  # type: ignore
        name="Face table (JSON)",
        description="RACE/NPC face data extracted from Oblivion.esm (Sidebar > Oblivion > Load ESM)",
        subtype="FILE_PATH",
        default="",
    )

    ctl_path: StringProperty(  # type: ignore
        name="FaceGen si.ctl",
        description="Named FaceGen sliders. Empty = <Data folder>\\facegen\\si.ctl",
        subtype="FILE_PATH",
        default="",
    )

    blend_style: bpy.props.EnumProperty(  # type: ignore
        name="Transparency",
        items=[("BLENDED", "Alpha Blend", "Smooth edges; best for beards, hair, ghosts"),
               ("DITHERED", "Dithered / Hashed", "Order independent but noisy")],
        default="DITHERED",
        update=lambda self, ctx: _refresh_materials(),
    )

    import_scale: bpy.props.FloatProperty(  # type: ignore
        name="Scale", default=0.1, min=0.0001, soft_max=1.0,
        description="Object scale of new skeletons / NIF roots (game units are big; 0.1 is close to metres x1.4)",
    )

    blend_culling: bpy.props.BoolProperty(  # type: ignore
        name="Backface Culling",
        description="Alpha Blend materials: hide faces seen from behind",
        default=False,
        update=lambda self, ctx: _refresh_materials(),
    )

    blend_show_back: bpy.props.BoolProperty(  # type: ignore
        name="Show Backface",
        description="Alpha Blend materials: draw transparent faces behind other transparent faces "
                    "(Transparency Overlap in Blender 4.2+). Off: only the nearest transparent "
                    "layer is drawn, which can hide hair strands behind it",
        default=False,
        update=lambda self, ctx: _refresh_materials(),
    )

    def draw(self, context):
        layout = self.layout
        box = layout.box()
        box.label(text="Paths", icon="FILE_FOLDER")
        box.prop(self, "data_folder")
        df = self.data_folder
        if df:
            col = box.column(align=True)
            col.scale_y = 0.8
            for label, rel in (("Human skeleton", HUMAN_SKELETON_REL), ("Beast skeleton", BEAST_SKELETON_REL),
                               ("FaceGen si.ctl", os.path.join("facegen", "si.ctl"))):
                ok = os.path.exists(os.path.join(df, rel)) or os.path.exists(os.path.join(df, "Data", rel))
                col.label(text=f"{label}: {'found' if ok else 'missing'}", icon="CHECKMARK" if ok else "ERROR")

        box = layout.box()
        box.label(text="Game data (Oblivion.esm + plugins)", icon="FILE_BLEND")
        box.prop(self, "game_folder")
        box.label(text="Reads Oblivion.esm and the official DLC (English, French, German, Italian, Spanish and Polish releases)", icon="INFO")
        try:
            from . import npc
            db = npc.get_db()
        except Exception:
            db = None
        if db:
            meta = db.get("meta") or {}
            box.label(text=f"Table: {len(meta.get('plugins', [])) or '?'} plugins, {len(db['npcs'])} NPCs, "
                           f"{len(db.get('creatures', {}))} creatures", icon="INFO")
            if npc.table_is_stale(db):
                box.label(text="Plugins changed since the table was built", icon="ERROR")
        box.operator("oblivion.import_game_data", text="Rebuild Table" if db else "Build Table", icon="FILE_REFRESH")

        box = layout.box()
        box.label(text="Import", icon="IMPORT")
        box.prop(self, "import_scale")
        box.prop(self, "blend_style")
        if self.blend_style == "BLENDED":
            row = box.row(align=True)
            row.prop(self, "blend_culling", toggle=True)
            row.prop(self, "blend_show_back", toggle=True)


def get_data_folder() -> str:
    """Тека ресурсів з налаштувань ('' якщо не задано)."""
    addons = bpy.context.preferences.addons
    if __package__ in addons:
        prefs = addons[__package__].preferences
        return getattr(prefs, "data_folder", "") or ""
    return ""


def get_default_human_skeleton() -> str:
    """Шлях до стандартного людського скелета в теці ресурсів.

    Повертає абсолютний шлях, якщо тека задана і файл існує, інакше ''.
    """
    df = get_data_folder()
    if not df:
        return ""
    p = os.path.join(df, HUMAN_SKELETON_REL)
    return p if os.path.exists(p) else ""


def get_default_beast_skeleton() -> str:
    """Те саме для звіриного скелета."""
    df = get_data_folder()
    if not df:
        return ""
    p = os.path.join(df, BEAST_SKELETON_REL)
    return p if os.path.exists(p) else ""


def _prefs():
    addons = bpy.context.preferences.addons
    return addons[__package__].preferences if __package__ in addons else None


def get_face_table() -> str:
    p = _prefs()
    return (getattr(p, "face_table", "") or "") if p else ""


def set_face_table(path: str):
    p = _prefs()
    if p is not None:
        p.face_table = path


def get_ctl_path() -> str:
    p = _prefs()
    return (getattr(p, "ctl_path", "") or "") if p else ""


def get_blend_style() -> str:
    p = _prefs()
    return getattr(p, "blend_style", "DITHERED") if p else "DITHERED"


_SCALE_OVERRIDE = None     # задає побудова локацій, поки наповнює бібліотеку моделей


def get_import_scale() -> float:
    if _SCALE_OVERRIDE is not None:
        return _SCALE_OVERRIDE
    p = _prefs()
    return float(getattr(p, "import_scale", 0.1)) if p else 0.1


def set_data_folder(path: str):
    p = _prefs()
    if p is not None:
        p.data_folder = path


def get_game_folder() -> str:
    p = _prefs()
    return (getattr(p, "game_folder", "") or "") if p else ""


def get_blend_options():
    p = _prefs()
    if p is None:
        return False, False
    return bool(getattr(p, "blend_culling", False)), bool(getattr(p, "blend_show_back", False))


def _refresh_materials():
    from . import materials
    materials.refresh_blend_options()
