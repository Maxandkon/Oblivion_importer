"""
Oblivion NIF Tools — аддон Blender для імпорту файлів TES IV: Oblivion (.nif / .kf).
"""

bl_info = {
    "name": "Oblivion NIF Tools",
    "author": "Maxandkon",
    "version": (1, 0, 25),
    "blender": (4, 0, 0),
    "location": "File > Import > Oblivion NIF / KF · View3D > Sidebar > Oblivion",
    "description": "Import TES IV: Oblivion meshes, animations, characters, creatures and locations (test release)",
    "category": "Import-Export",
}

_MODULES = ("nifmath", "nif_parser", "materials", "armature", "skin", "morphs",
            "particles", "importer", "kf_import", "facegen", "fgsystem", "head", "esm", "npc", "character", "location", "anims", "operators", "prefs", "panel")

if "bpy" in locals():
    import importlib
    for _mod in _MODULES:
        if _mod in locals():
            importlib.reload(locals()[_mod])

import bpy
from . import nifmath
from . import nif_parser
from . import materials
from . import armature
from . import skin
from . import morphs
from . import importer
from . import kf_import
from . import facegen
from . import fgsystem
from . import location
from . import anims
from . import head
from . import esm
from . import npc
from . import character
from . import operators
from . import prefs
from . import panel
from . import weapondyn


def menu_import(self, context):
    self.layout.operator(operators.IMPORT_OT_oblivion_nif.bl_idname, text="Oblivion NIF (.nif)")
    self.layout.operator(operators.IMPORT_OT_oblivion_kf.bl_idname, text="Oblivion Animation (.kf)")


classes = (
    prefs.OblivionAddonPreferences,
    operators.IMPORT_OT_oblivion_nif,
    operators.IMPORT_OT_oblivion_kf,
) + fgsystem.classes + npc.classes + location.classes + anims.classes + weapondyn.classes + panel.classes


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    panel.register_props()
    weapondyn.register_props()
    location.register_props()
    fgsystem.register_props()
    bpy.types.TOPBAR_MT_file_import.append(menu_import)


def unregister():
    bpy.types.TOPBAR_MT_file_import.remove(menu_import)
    panel.unregister_props()
    weapondyn.unregister_props()
    location.unregister_props()
    fgsystem.unregister_props()
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    register()
