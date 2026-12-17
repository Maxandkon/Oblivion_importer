"""
Голова конкретного NPC (з таблиці гри) або гравця (зі збереження).

Таблиця гри — JSON, який esm.py робить з Oblivion.esm (+ .esp). У ній:
    NPC_  -> раса, стать, волосся, очі, колір/довжина волосся, FGGS/FGGA/FGTS
    RACE  -> моделі частин обличчя (голова, вуха ч/ж, рот, зуби, язик, очі)
    HAIR  -> модель волосся;  EYES -> текстура очей
FaceGen: значення NPC — це ЗСУВИ від раси (перевірено на справжньому
Oblivion.esm: середні NPC кожної раси біля 0, а не біля значень раси —
у каджитів |FGGS| 0.42 проти 3.38 у раси). Обличчя = RACE + NPC.
Колір шкіри обличчя — з текстури ICON частини раси та FGTS.
"""

import os
import logging

import bpy
from bpy.props import StringProperty, EnumProperty, BoolProperty

logger = logging.getLogger(__name__)

_DB = None
_DB_PATH = ""
_ITEMS = []


def table_path():
    from . import prefs
    p = prefs.get_face_table()
    if p:
        return p
    return os.path.join(bpy.utils.user_resource("CONFIG", path="oblivion_nif_tools", create=True),
                        "oblivion_faces.json")


def get_db():
    global _DB, _DB_PATH
    from . import esm
    p = table_path()
    if _DB is not None and _DB_PATH == p:
        return _DB
    if p and os.path.exists(p):
        _DB, _DB_PATH = esm.load_json(p), p
        return _DB
    return None


def set_db(db, path):
    global _DB, _DB_PATH, _ITEMS, _CREA_ITEMS
    _DB, _DB_PATH, _ITEMS, _CREA_ITEMS = db, path, [], []
    try:
        from . import location
        location.reset_items()
    except Exception:
        pass


def _resolve(data_folder, *parts):
    from .materials import resolve_ci
    rel = os.sep.join(x.replace("\\", os.sep).replace("/", os.sep) for x in parts if x)
    for root in (data_folder, os.path.join(data_folder, "Data")):
        hit = resolve_ci(root, rel)
        if hit:
            return hit
    return None


def _add(a, b, n):
    a = list(a or []) + [0.0] * n
    b = list(b or []) + [0.0] * n
    return [x + y for x, y in zip(a[:n], b[:n])]


def build(face, data_folder, arm_obj=None, race=None, name=None, warnings=None, add_race=True):
    """face: словник з fggs/fgga/fgts/female/hair/eyes/hair_color; race: RACE або None."""
    from . import head
    warnings = warnings if warnings is not None else []
    db = get_db()
    overrides, race_dir = {}, None
    if race is not None:
        for kind, rel in race.get("parts", {}).items():
            if kind == "ears_female":
                continue
            p = _resolve(data_folder, "meshes", rel)
            if p:
                overrides[kind] = p
            else:
                warnings.append(f"Race part not found on disk: meshes\\{rel}")
        if face.get("female") and race["parts"].get("ears_female"):
            p = _resolve(data_folder, "meshes", race["parts"]["ears_female"])
            if p:
                overrides["ears"] = p
        if overrides.get("head"):
            race_dir = os.path.dirname(overrides["head"])
        # Sheogorath: у слоті язика раси лежить борода (Beard.NIF), а в грі він має
        # і бороду, і язик — бороду імпортуємо окремою частиною, язик стандартний.
        t = overrides.get("tongue")
        if t and "tongue" not in os.path.basename(t).lower():
            overrides["beard"] = t
            std = _resolve(data_folder, "meshes", "characters", "imperial", "tonguehuman.nif")
            if std:
                overrides["tongue"] = std
            else:
                overrides.pop("tongue")
    if race_dir is None:
        rname = (race or {}).get("edid") or face.get("race_name") or "imperial"
        race_dir = _resolve(data_folder, "meshes", "characters", rname) or \
            os.path.join(_resolve(data_folder, "meshes", "characters") or data_folder, rname.lower())

    extra, hair_color, eye_tex, hair_icon = [], None, None, None
    female = bool(face.get("female"))
    hair_key = face.get("hair")
    if not hair_key and race is not None:
        # немає HNAM: стандартна зачіска раси (DNAM: чоловіча, жіноча), якщо є
        dh = [k for k in (race.get("default_hair") or []) if k]
        if dh:
            hair_key = dh[min(int(female), len(dh) - 1)]
    eyes_key = face.get("eyes")
    if not eyes_key and race is not None and race.get("eyes"):
        eyes_key = race["eyes"][0]          # немає ENAM: перші очі раси (дремори: eyeDremora)
    if db and hair_key and hair_key in db["hairs"]:
        h = db["hairs"][hair_key]
        if h.get("icon"):                   # ICON запису HAIR — текстура, яку гра ставить на модель
            hair_icon = _resolve(data_folder, "textures", h["icon"])
        p = _resolve(data_folder, "meshes", h["model"]) if h.get("model") else None
        if p:
            extra.append(p)
            hair_color = face.get("hair_color")
        else:
            warnings.append(f"Hair model not found: {h.get('model')}")
    if db and eyes_key and eyes_key in db["eyes"]:
        icon = db["eyes"][eyes_key].get("icon")
        eye_tex = _resolve(data_folder, "textures", icon) if icon else None
        if icon and not eye_tex:
            warnings.append(f"Eye texture not found: textures\\{icon}")

    fggs, fgga, fgts = face.get("fggs") or [], face.get("fgga") or [], face.get("fgts") or []
    if add_race and race is not None:
        fggs = _add(race.get("fggs"), fggs, 50)
        fgga = _add(race.get("fgga"), fgga, 30)
        fgts = _add(race.get("fgts"), fgts, 50)
    res = head.import_head(
        race_dir, arm_obj=arm_obj, female=bool(face.get("female")), data_folder=data_folder,
        facegen_values=(fggs, fgga, fgts or None),
        parts_override=overrides, extra_paths=extra or None, name=name,
        hair_color=hair_color, eye_texture=eye_tex)
    res["warnings"] = warnings + res["warnings"]
    ctrl = res["controller"]

    # Текстури шкіри раси (ICON частини раси) замінюють типову текстуру NIF
    icons = (race or {}).get("icons", {})
    for o in bpy.data.objects:
        if o.get("fg_controller") != ctrl.name and o.parent != ctrl:
            continue
        kind = o.get("oblivion_face_part")
        icon = icons.get("ears_female" if (kind == "ears" and face.get("female")) else kind)
        if kind == "tongue" and overrides.get("beard"):
            icon = None                     # ICON язика раси — текстура бороди
        if icon:
            tex = _resolve(data_folder, "textures", icon)
            if tex:
                head._retexture(o, tex)
                o.pop("fg_base_image", None)
            else:
                res["warnings"].append(f"Race texture not found: textures\\{icon}")
    if hair_icon:
        for o in res["objects"]:
            if o.get("oblivion_face_part") == "extra" and o.type == "MESH":
                head._retexture(o, hair_icon)
    ctrl["oblivion_female"] = female
    # Довжина волосся керує "HairMorph" у .tri зачіски
    from .head import set_hair_length
    set_hair_length(ctrl, face.get("hair_length"))
    from . import fgsystem
    fgsystem.update_texture(ctrl)
    try:
        fgsystem.auto_detail(ctrl)
    except Exception as e:
        res["warnings"].append(f"Age detail map: {e}")
    return res


# Оператори

class OBLIVION_OT_load_face_table(bpy.types.Operator):
    """Read RACE/NPC_/HAIR/EYES from Oblivion.esm (+ .esp) or load a ready JSON table"""
    bl_idname = "oblivion.load_face_table"
    bl_label = "Load ESM / Face Table"
    filepath: StringProperty(subtype="FILE_PATH")  # type: ignore
    directory: StringProperty(subtype="DIR_PATH")  # type: ignore
    files: bpy.props.CollectionProperty(type=bpy.types.OperatorFileListElement)  # type: ignore
    filter_glob: StringProperty(default="*.esm;*.esp;*.json", options={"HIDDEN"})  # type: ignore
    encoding: EnumProperty(  # type: ignore
        name="Text encoding",
        items=[("cp1252", "Western (cp1252)", ""), ("cp1251", "Cyrillic (cp1251, 1C)", "")],
        default="cp1252")

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        from . import esm, prefs
        paths = [os.path.join(self.directory, f.name) for f in self.files if f.name] or [self.filepath]
        try:
            if len(paths) == 1 and paths[0].lower().endswith(".json"):
                db, out = esm.load_json(paths[0]), paths[0]
            else:
                # спершу Oblivion.esm, потім решта в заданому порядку
                paths.sort(key=lambda p: (not p.lower().endswith(".esm"), os.path.basename(p).lower() != "oblivion.esm"))
                wm = context.window_manager
                wm.progress_begin(0, 100)
                db = esm.read_plugins(paths, self.encoding, progress=lambda x: wm.progress_update(int(x * 100)))
                wm.progress_end()
                out = table_path()
                esm.save_json(db, out)
        except Exception as e:
            logger.exception("Face table load failed")
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        prefs.set_face_table(out)
        set_db(db, out)
        self.report({"INFO"}, f"{len(db['npcs'])} NPCs, {len(db['races'])} races -> {out}")
        return {"FINISHED"}


OFFICIAL_PLUGINS = ("oblivion.esm", "dlcshiveringisles.esp", "knights.esp", "dlcbattlehorncastle.esp",
                    "dlcfrostcrag.esp", "dlchorsearmor.esp", "dlcmehrunesrazor.esp", "dlcorrery.esp",
                    "dlcspelltomes.esp", "dlcthievesden.esp", "dlcvilelair.esp")


def find_data_folder(path):
    """Тека гри або її Data -> тека Data (з Oblivion.esm)."""
    from .materials import resolve_ci
    for cand in (path, os.path.join(path, "Data")):
        if cand and os.path.isdir(cand) and resolve_ci(cand, "Oblivion.esm"):
            return resolve_ci(path, "Data") if cand != path else cand
    return None


def game_plugins(data, include_mods=False):   # include_mods лишено лише для старих таблиць
    """Плагіни в порядку завантаження: спершу .esm, потім .esp, кожні за
    датою — правило самої гри."""
    out = []
    for f in os.listdir(data):
        low = f.lower()
        if not low.endswith((".esm", ".esp")):
            continue
        if not include_mods and low not in OFFICIAL_PLUGINS:
            continue
        full = os.path.join(data, f)
        out.append(full)
    out.sort(key=lambda p: (not p.lower().endswith(".esm"), os.path.basename(p).lower() != "oblivion.esm",
                            os.path.getmtime(p)))
    return out


def plugin_stamp(paths):
    return [[os.path.basename(p), int(os.path.getmtime(p)), os.path.getsize(p)] for p in paths]


def table_is_stale(db):
    """True, якщо плагіни, з яких зроблено таблицю, змінилися на диску."""
    meta = (db or {}).get("meta") or {}
    data = meta.get("data")
    if not data or not os.path.isdir(data):
        return False
    try:
        paths = [os.path.join(data, n) for n, _t, _s in meta.get("plugins", [])]
        return plugin_stamp(paths) != meta.get("plugins") or len(game_plugins(data)) != len(paths)
    except OSError:
        return True


class OBLIVION_OT_import_game_data(bpy.types.Operator):
    """Read Oblivion.esm and the official DLC (or all plugins) from the Game
    folder set in the addon preferences, in load order, and store the
    NPC/race/item table in Blender's config folder"""
    bl_idname = "oblivion.import_game_data"
    bl_label = "Build Table from Game"

    def execute(self, context):
        from . import esm, prefs
        game = prefs.get_game_folder()
        data = find_data_folder(game.rstrip("\\/")) if game else None
        if not data:
            self.report({"ERROR"}, "Set the Game folder (with Oblivion.esm) in the addon preferences")
            return {"CANCELLED"}
        include_mods = False          # лише офіційні файли: за моди не ручаємося
        paths = game_plugins(data)
        wm = context.window_manager
        try:
            wm.progress_begin(0, 100)
            db = esm.read_plugins(paths, "auto", progress=lambda x: wm.progress_update(int(x * 100)))
            enc = db.get("encoding", "cp1252")
        except Exception as e:
            logger.exception("Game data import failed")
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        finally:
            wm.progress_end()
        db["meta"] = {"data": data, "plugins": plugin_stamp(paths), "encoding": enc,
                      "include_mods": include_mods}
        out = os.path.join(bpy.utils.user_resource("CONFIG", path="oblivion_nif_tools", create=True),
                           "oblivion_faces.json")
        esm.save_json(db, out)
        prefs.set_face_table(out)
        set_db(db, out)
        self.report({"INFO"}, f"{len(paths)} plugins ({enc}): {len(db['npcs'])} NPCs, "
                    f"{len(db.get('creatures', {}))} creatures -> {out}")
        return {"FINISHED"}


def _npc_items(self, context):
    global _ITEMS
    if not _ITEMS:
        db = get_db()
        if db:
            items = []
            for k, n in db["npcs"].items():
                if not n.get("fggs") or not n.get("race"):
                    continue
                race = db["races"].get(n["race"], {}).get("edid", "?")
                label = f"{n.get('name') or n['edid']}  [{n['edid']}, {race}{', F' if n.get('female') else ''}]"
                items.append((k, label, k))
            items.sort(key=lambda x: x[1].lower())
            _ITEMS = items
    return _ITEMS or [("NONE", "No face table loaded", "")]


class OBLIVION_OT_build_npc(bpy.types.Operator):
    """Assemble an NPC's head (race parts, FaceGen, hair, eyes) from the face table"""
    bl_idname = "oblivion.build_npc"
    bl_label = "Build NPC Head"
    bl_options = {"REGISTER", "UNDO"}
    bl_property = "npc"
    npc: EnumProperty(name="NPC", items=_npc_items)  # type: ignore
    attach: BoolProperty(name="Attach to target skeleton", default=True)  # type: ignore
    add_race: BoolProperty(name="Add race FaceGen", default=True,
                           description="NPC FaceGen values are offsets from the race's (game behaviour)")  # type: ignore
    whole: BoolProperty(name="Whole character", default=True,
                        description="Skeleton, race body and starting outfit, not only the head")  # type: ignore

    def invoke(self, context, event):
        if get_db() is None:
            self.report({"ERROR"}, "Load Oblivion.esm (or a face table) first")
            return {"CANCELLED"}
        context.window_manager.invoke_search_popup(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        from . import prefs
        from .panel import get_target
        db = get_db()
        n = db["npcs"].get(self.npc) if db else None
        if n is None:
            return {"CANCELLED"}
        data = prefs.get_data_folder()
        if not data:
            self.report({"ERROR"}, "Set the Oblivion Data folder in addon preferences")
            return {"CANCELLED"}
        warnings = []
        try:
            if self.whole:
                from . import character
                res = character.build_character(
                    n, data, db, race=db["races"].get(n["race"]), name=n["edid"], items=n.get("items"),
                    skeleton_rel=n.get("model") or None, female=bool(n.get("female")), warnings=warnings,
                    with_outfit=_scene_outfit(context), weapons=_scene_weapons(context), quiver=_scene_quiver(context))
                __import__('io_scene_oblivion.panel', fromlist=['x']).activate(context, res["armature"])
            else:
                res = build(n, data, get_target(context) if self.attach else None,
                            race=db["races"].get(n["race"]), name=f"OblivionHead_{n['edid']}", warnings=warnings,
                            add_race=self.add_race)
        except Exception as e:
            logger.exception("NPC build failed")
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        res["controller"].oblivion_facegen.source = f"NPC {n['edid']}"
        if self.whole:
            self.report({"INFO"}, f"{n['edid']}: outfit " + (", ".join(r.get("edid", "?") for _k, r in res["outfit"]) or "none"))
        for w in res["warnings"]:
            self.report({"WARNING"}, w)
        return {"FINISHED"}


class OBLIVION_OT_build_player(bpy.types.Operator):
    """Assemble the player from a save game (.ess): face, sex and equipped items"""
    bl_idname = "oblivion.build_player"
    bl_label = "Build Player from Save"
    bl_options = {"REGISTER", "UNDO"}
    filepath: StringProperty(subtype="FILE_PATH")  # type: ignore
    filter_glob: StringProperty(default="*.ess", options={"HIDDEN"})  # type: ignore
    attach: BoolProperty(name="Attach to target skeleton", default=True)  # type: ignore
    whole: BoolProperty(name="Whole character", default=True,
                        description="Skeleton, race body and the equipment worn in the save")  # type: ignore
    sex: EnumProperty(name="Sex", default="AUTO", items=[
        ("AUTO", "From save", ""), ("MALE", "Male", ""), ("FEMALE", "Female", "")])  # type: ignore

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        from . import facegen, esm, prefs
        from .panel import get_target
        data = prefs.get_data_folder()
        if not data:
            self.report({"ERROR"}, "Set the Oblivion Data folder in addon preferences")
            return {"CANCELLED"}
        try:
            f = facegen.read_save_face(self.filepath)
        except Exception as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        key = lambda r: esm.form_key(r["plugin"], r["formid"]) if r else None
        face = {"fggs": f["fggs"], "fgga": f["fgga"], "fgts": f["fgts"],
                "hair": key(f["hair"]), "eyes": key(f["eyes"]), "hair_color": f["hair_color"],
                "hair_length": f["hair_length"]}
        db = get_db()
        race = db["races"].get(key(f["race"])) if db else None
        warnings = []
        if race is None:
            rid = f["race"]["formid"] if f["race"] else None
            face["race_name"] = esm.VANILLA_RACES.get(rid, "Imperial")
            warnings.append(f"No face table: race guessed as {face['race_name']} from its FormID; "
                            "hair/eyes skipped. Load Oblivion.esm for exact parts.")
        worn, inventory, female = [], [], self.sex == "FEMALE"
        if db:
            cats = (set(db.get("armor", {})) | set(db.get("clothing", {})) | set(db.get("weapons", {}))
                    | set(db.get("ammo", {})))
            try:
                eq = facegen.read_save_equipment(self.filepath, cats.__contains__)
                worn = eq["worn"]
                inventory = eq["inventory"]
                if eq["created"]:          # зачаровані / створені в грі речі
                    db = dict(db)
                    for cat, kind in (("weapons", "weapon"), ("armor", "armor"), ("clothing", "clothing")):
                        db[cat] = dict(db.get(cat, {}))
                        db[cat].update({k: dict(r, edid=r.get("edid") or r.get("name") or k)
                                        for k, (kd, r) in eq["created"].items() if kd == kind})
                if self.sex == "AUTO" and eq["female"] is not None:
                    female = eq["female"]
            except Exception as e:
                warnings.append(f"Could not read equipment from the save: {e}")
        elif self.whole:
            warnings.append("No ESM table loaded: the player is built without equipment")
        try:
            if self.whole:
                from . import character
                face["female"] = female
                res = character.build_character(face, data, db or {}, race=race, name=f["name"],
                                                 items=[[k, 1] for k in worn], female=female,
                                                 spare_items=[[k, 1] for k in inventory],
                                                 with_outfit=bool(worn) and _scene_outfit(context),
                                                 warnings=warnings,
                                                 weapons=_scene_weapons(context), quiver=_scene_quiver(context))
                __import__('io_scene_oblivion.panel', fromlist=['x']).activate(context, res["armature"])
            else:
                res = build(face, data, get_target(context) if self.attach else None, race=race,
                            name=f"OblivionHead_{f['name']}", warnings=warnings)
        except Exception as e:
            logger.exception("Player build failed")
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        res["controller"].oblivion_facegen.source = f"save: {f['name']}"
        if self.whole and worn:
            self.report({"INFO"}, f"{f['name']} ({'female' if female else 'male'}): wearing " +
                        ", ".join(r.get("edid", "?") for _k, r in res.get("outfit", [])))
        for w in res["warnings"]:
            self.report({"WARNING"}, w)
        return {"FINISHED"}


_CREA_ITEMS = []


def _crea_items(self, context):
    global _CREA_ITEMS
    db = get_db()
    if db and not _CREA_ITEMS:
        items = []
        for k, c in db.get("creatures", {}).items():
            if not c.get("model") or not c.get("parts"):
                continue
            items.append((k, f"{c.get('name') or c['edid']}  [{c['edid']}]", k))
        items.sort(key=lambda x: x[1].lower())
        _CREA_ITEMS = items
    return _CREA_ITEMS or [("NONE", "No creatures in the table (re-run the ESM dump)", "")]


def _scene_weapons(context):
    return getattr(context.scene, "oblivion_weapon_mode", "SHEATHED")


def _scene_quiver(context):
    return "ALWAYS"         # стріли зі спорядження завжди висять на вузлі Quiver


def _scene_outfit(context):
    return getattr(context.scene, "oblivion_with_outfit", True)


class OBLIVION_OT_build_creature(bpy.types.Operator):
    """Assemble a creature: its skeleton plus every body part NIF bound to it"""
    bl_idname = "oblivion.build_creature"
    bl_label = "Build Creature"
    bl_options = {"REGISTER", "UNDO"}
    bl_property = "creature"
    creature: EnumProperty(name="Creature", items=_crea_items)  # type: ignore

    def invoke(self, context, event):
        if get_db() is None:
            self.report({"ERROR"}, "Load Oblivion.esm (or a face table) first")
            return {"CANCELLED"}
        context.window_manager.invoke_search_popup(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        from . import prefs, character
        db = get_db()
        rec = (db or {}).get("creatures", {}).get(self.creature)
        data = prefs.get_data_folder()
        if rec is None or not data:
            self.report({"ERROR"}, "Unknown creature or Data folder not set")
            return {"CANCELLED"}
        try:
            res = character.build_creature(rec, data, db, name=rec.get("edid"), weapons=_scene_weapons(context), quiver=_scene_quiver(context))
        except Exception as e:
            logger.exception("Creature build failed")
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        __import__('io_scene_oblivion.panel', fromlist=['x']).activate(context, res["armature"])
        for w in res["warnings"]:
            self.report({"WARNING"}, w)
        return {"FINISHED"}


classes = (OBLIVION_OT_load_face_table, OBLIVION_OT_import_game_data, OBLIVION_OT_build_npc, OBLIVION_OT_build_player,
           OBLIVION_OT_build_creature)
