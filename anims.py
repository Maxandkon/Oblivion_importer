r"""Анімації для кожного скелета.

Кожна дія з .kf (або вбудована в NIF) позначається скелетом, для якого її
імпортовано, тож панель показує лише анімації вибраного скелета з назвами
"<тека>:<файл>" (goblin:idle, _male:idleanims/talk...).

Гра тримає анімації поруч зі скелетом: meshes\creatures\goblin\skeleton.nif
+ *.kf (і підтеки SpecialAnims, IdleAnims, типи зброї...), для людей —
meshes\characters\_male\. "Animation…" показує це дерево тек і імпортує
вибраний файл на вимогу.
"""
from __future__ import annotations

import os
import logging

import bpy

logger = logging.getLogger(__name__)


def skeleton_file(arm):
    """Шлях до .nif скелета, з якого зібрано арматуру ('' якщо невідомо)."""
    src = str(arm.get("oblivion_skeleton", "") or "") if arm is not None else ""
    return src.split("#", 1)[0]


def skeleton_key(arm):
    return skeleton_file(arm).replace("\\", "/").lower()


def anim_folder(arm):
    path = skeleton_file(arm)
    folder = os.path.dirname(path) if path else ""
    return folder if folder and os.path.isdir(folder) else ""


def folder_label(arm):
    f = anim_folder(arm) or os.path.dirname(skeleton_file(arm))
    return os.path.basename(f.rstrip("\\/")) or (arm.name if arm else "")


_CACHE = {}


def list_kf(folder):
    """Відносні шляхи всіх .kf у теці скелета (з кешем)."""
    if not folder:
        return []
    try:
        stamp = os.path.getmtime(folder)
    except OSError:
        return []
    hit = _CACHE.get(folder)
    if hit and hit[0] == stamp:
        return hit[1]
    out = []
    for root, _dirs, files in os.walk(folder):
        for f in files:
            if f.lower().endswith(".kf"):
                rel = os.path.relpath(os.path.join(root, f), folder).replace("\\", "/")
                out.append(rel)
    out.sort(key=lambda r: (r.count("/"), r.lower()))
    _CACHE[folder] = (stamp, out)
    return out


def tag_action(action, arm, kf_rel=None, seq_name=None):
    action["oblivion_skeleton"] = skeleton_key(arm)
    if kf_rel:
        action["oblivion_kf"] = kf_rel
    stem = os.path.splitext(kf_rel)[0] if kf_rel else (seq_name or action.name)
    label = f"{folder_label(arm)}:{stem}"
    if seq_name and kf_rel and seq_name.lower() != os.path.splitext(os.path.basename(kf_rel))[0].lower():
        label += f" ({seq_name})"
    action["oblivion_label"] = label
    try:
        action.name = label[:63]
    except Exception:
        pass


def actions_for(arm):
    key = skeleton_key(arm)
    if not key:
        return []
    acts = [a for a in bpy.data.actions if a.get("oblivion_skeleton") == key]
    acts.sort(key=lambda a: (str(a.get("oblivion_kf", "")).count("/"), a.get("oblivion_label", a.name).lower()))
    return acts


def bone_overlap(kf_path, arm):
    """Яка частка анімованих вузлів KF є в скелеті."""
    from . import kf_import
    try:
        names = set(kf_import.kf_bone_names(kf_path))
    except Exception:
        return 1.0
    if not names:
        return 1.0
    return len(names & set(arm.data.bones.keys())) / len(names)


def assign(arm, action, set_range=True):
    ad = arm.animation_data or arm.animation_data_create()
    ad.action = action
    if hasattr(action, "slots") and action.slots and getattr(ad, "action_slot", None) is None:
        ad.action_slot = action.slots[0]
    from . import weapondyn
    weapondyn.on_action_change(arm, action)
    if set_range:
        sc = bpy.context.scene
        f0, f1 = action.frame_range
        sc.frame_start, sc.frame_end = int(f0), max(int(f1), int(f0) + 1)
        sc.frame_set(sc.frame_start)


def import_for(arm, kf_path, warnings, in_place=False, kf_rel=None):
    """Імпорт .kf на арматуру (повторно використовує попередній імпорт того ж файлу)."""
    from . import kf_import
    key = skeleton_key(arm)
    rel = kf_rel or os.path.basename(kf_path)
    for a in bpy.data.actions:
        if a.get("oblivion_skeleton") == key and a.get("oblivion_kf") == rel and \
                bool(a.get("oblivion_in_place", False)) == bool(in_place):
            return [a]
    share = bone_overlap(kf_path, arm)
    if share < 0.5:
        warnings.append(f"{os.path.basename(kf_path)}: only {share:.0%} of its bones are in "
                        f"'{arm.name}' — it was made for another skeleton")
    out = []
    for action, _rng in kf_import.import_kf_file(kf_path, arm, warnings, in_place=in_place):
        tag_action(action, arm, rel, action.get("nif_sequence") or None)
        action["oblivion_in_place"] = bool(in_place)
        action.use_fake_user = True
        out.append(action)
    return out


# Оператор: вибір анімації з теки скелета

_ITEMS = []
_ITEMS_KEY = None


def _items(self, context):
    global _ITEMS, _ITEMS_KEY
    from .panel import get_target
    arm = get_target(context)
    folder = anim_folder(arm) if arm else ""
    if folder != _ITEMS_KEY:
        done = {a.get("oblivion_kf") for a in actions_for(arm)} if arm else set()
        _ITEMS = [(rel, ("● " if rel in done else "") + rel, os.path.join(folder, rel))
                  for rel in list_kf(folder)]
        _ITEMS_KEY = folder
    return _ITEMS or [("NONE", "No .kf files next to this skeleton", "")]


class OBLIVION_OT_pick_animation(bpy.types.Operator):
    """Import an animation from the selected skeleton's folder (and its sub-folders)"""
    bl_idname = "oblivion.pick_animation"
    bl_label = "Animation"
    bl_options = {"REGISTER", "UNDO"}
    bl_property = "kf"
    kf: bpy.props.EnumProperty(name="Animation", items=_items)  # type: ignore
    in_place: bpy.props.BoolProperty(  # type: ignore
        name="In place", default=False,
        description="Keep the root from travelling horizontally (root motion removed)")

    def invoke(self, context, event):
        global _ITEMS_KEY
        from .panel import get_target
        arm = get_target(context)
        if arm is None or not anim_folder(arm):
            self.report({"ERROR"}, "Select a skeleton imported from the game folders first")
            return {"CANCELLED"}
        _ITEMS_KEY = None              # оновити список (і позначки ●)
        context.window_manager.invoke_search_popup(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        from .panel import get_target
        arm = get_target(context)
        if arm is None or self.kf == "NONE":
            return {"CANCELLED"}
        path = os.path.join(anim_folder(arm), self.kf)
        warnings = []
        try:
            acts = import_for(arm, path, warnings, self.in_place, self.kf)
        except Exception as e:
            logger.exception("KF import failed")
            self.report({"ERROR"}, f"{self.kf}: {e}")
            return {"CANCELLED"}
        for w in warnings:
            self.report({"WARNING"}, w)
        if not acts:
            return {"CANCELLED"}
        assign(arm, acts[-1])
        return {"FINISHED"}


classes = (OBLIVION_OT_pick_animation,)
