r"""
Цілий персонаж: скелет + тіло раси + одяг + голова.

    скелет     MODL з NPC_ (напр. Characters\_Male\SkeletonBeast.NIF),
               інакше Characters\_Male\skeleton.nif
    тіло       Characters\_Male\{upperbody,lowerbody,hand,foot}.nif (жінки:
               female*.nif) з текстурами раси; хвіст для звіриних рас
    одяг       інвентар NPC (CNTO) -> CLOT / ARMO, рівневі списки — нижчий
               рівень. Вдягається по черзі (спершу броня), поки слоти вільні;
               зайнятий слот ховає частину тіла. Гра вибирає одяг під час гри,
               тож це найближчий *стартовий* варіант. Шолом/каптур зі слотом
               'hair' ховає волосся у вимкнену колекцію 'Extras_<ім'я>', а закритий
               шолом (слот 'head') — усю голову туди ж.
    зброя      перша WEAP з інвентаря: у піхвах (SideWeapon / BackWeapon)
               або в руці (Weapon). Щити — ARMO з тегом 'Prn Bip01 L ForearmTwist'.
    тон шкіри  .egt тіла з тими ж значеннями FaceGen, що й обличчя;
               .egm спорядження (шоломи) повторює форму обличчя.
"""

import os
import logging

import bpy

logger = logging.getLogger(__name__)

BODY_FILES = {
    False: {"upperbody": "upperbody.nif", "lowerbody": "lowerbody.nif", "hand": "hand.nif", "foot": "foot.nif"},
    True: {"upperbody": "femaleupperbody.nif", "lowerbody": "femalelowerbody.nif",
           "hand": "femalehand.nif", "foot": "femalefoot.nif"},
}
BEAST_RACES = ("argonian", "khajiit")


def _resolve(data, *parts):
    from .npc import _resolve as r
    return r(data, *parts)


def resolve_item(db, key, depth=0):
    """Запис CLOT/ARMO за ключем інвентаря (рівневі списки -> нижчий рівень)."""
    if not key or depth > 8:
        return None, None
    if key in db.get("armor", {}):
        return "armor", db["armor"][key]
    if key in db.get("clothing", {}):
        return "clothing", db["clothing"][key]
    if key in db.get("weapons", {}):
        return "weapon", db["weapons"][key]
    if key in db.get("ammo", {}):
        return "ammo", db["ammo"][key]
    lv = db.get("leveled", {}).get(key)
    if lv and lv["entries"]:
        entry = min(lv["entries"], key=lambda e: e[0])
        return resolve_item(db, entry[1], depth + 1)
    return None, None


TWO_HANDED = ("blade2h", "blunt2h", "staff", "bow")


def _skin_part_of(obj):
    """Частина тіла за текстурою шкіри в матеріалі ('hand', 'foot', 'upperbody',
    'lowerbody') або None."""
    mat = obj.active_material
    if mat is None or not mat.use_nodes:
        return None
    for n in mat.node_tree.nodes:
        if n.bl_idname == "ShaderNodeTexImage" and n.label == "Base" and n.image is not None:
            name = os.path.basename(n.image.filepath_raw or n.image.filepath or n.image.name).lower()
            for key, part in (("hand", "hand"), ("foot", "foot"), ("upperbody", "upperbody"),
                              ("lowerbody", "lowerbody"), ("leg", "lowerbody"), ("groin", "lowerbody")):
                if key in name:
                    return part
    return None


def choose_outfit(db, items, two_handed=False):
    """[(тип, запис)] у порядку вдягання: броня перед одягом, без конфлікту слотів.
    З дворучною зброєю чи луком щит не вдягається."""
    found = []
    for key, _count in items or []:
        kind, rec = resolve_item(db, key)
        if rec and rec.get("slots") and (rec.get("male") or rec.get("female")):
            found.append((kind, rec))
    found.sort(key=lambda kr: 0 if kr[0] == "armor" else 1)
    used, out, rings = set(), [], []
    for kind, rec in found:
        slots = set(rec["slots"]) - {"weapon", "back_weapon", "side_weapon", "quiver", "torch"}
        if slots and slots <= {"ring_r", "ring_l"}:
            rings.append((kind, rec))
            continue
        if not slots or slots & used or (two_handed and "shield" in slots):
            continue
        used |= slots
        out.append((kind, rec))
    # Гра показує лише один перстень і лише на голій руці.
    if rings and "hand" not in used:
        out.append(rings[0])
        used |= set(rings[0][1]["slots"])
    return out, used


SHEATH_BONE = {"blade1h": "SideWeapon", "blunt1h": "SideWeapon", "blade2h": "BackWeapon",
               "blunt2h": "BackWeapon", "staff": "BackWeapon", "bow": "BackWeapon"}


def choose_weapon(db, items):
    for key, _count in items or []:
        kind, rec = resolve_item(db, key)
        if kind == "weapon" and rec.get("model"):
            return rec
    return None


def _attach_rigid(objs, arm, bone, keep_scabbard=False):
    """Ставить жорсткий NIF (зброя, сагайдак) на вузол скелета.

    Частини, вже поставлені за тегом 'Prn', переносяться зі своїм зсувом;
    корені без тегу ставляться як є."""
    from mathutils import Matrix
    from . import importer, armature
    if bone not in arm.data.bones:
        return False
    W = armature.bone_nif_world(arm, bone)
    for o in objs:
        if o.get("nif_prn_local") is not None and o.parent == arm:
            if o.get("nif_prn") == bone or (keep_scabbard and o.get("nif_scabbard")):
                continue
            v = list(o["nif_prn_local"])
            local = Matrix((v[0:4], v[4:8], v[8:12], v[12:16]))
            importer._parent_to_bone(o, arm, bone, W @ local)
            o["nif_prn"] = bone
    for r in [o for o in objs if o.type == "EMPTY" and o.parent is None]:
        importer._parent_to_bone(r, arm, bone, W)
        r.scale = (1, 1, 1)
    return True


def _prn_of(objs):
    return next((o.get("nif_prn") for o in objs if o.get("nif_prn")), None)


def _flip_on_back(objs, arm):
    """Посохи мають той самий 'Prn BackWeapon', що й луки, але змодельовані
    догори ногами: за спиною гра показує їх навершям угору. Повертаємо на
    180° навколо осі X вузла через центр посоха (у руці все правильно)."""
    import math
    from mathutils import Matrix, Vector
    from . import importer, armature
    for o in objs:
        if o.type != "MESH" or o.get("nif_prn_local") is None or o.get("nif_prn") is None:
            continue
        bone = o["nif_prn"]
        v = list(o["nif_prn_local"])
        local = Matrix((v[0:4], v[4:8], v[8:12], v[12:16]))
        verts = o.data.vertices
        if not len(verts):
            continue
        c_obj = sum((p.co for p in verts), Vector()) / len(verts)
        c = local @ c_obj
        flip = Matrix.Translation(c) @ Matrix.Rotation(math.pi, 4, "X") @ Matrix.Translation(-c)
        new_local = flip @ local
        importer._parent_to_bone(o, arm, bone, armature.bone_nif_world(arm, bone) @ new_local)
        o["nif_prn_local"] = [x for row in new_local for x in row]
        o["oblivion_flipped"] = True



def _place_weapon(objs, arm, weapon, mode, warnings):
    """У піхвах: куди каже Prn самого NIF (лук -> BackWeapon, меч -> SideWeapon),
    запасні варіанти за типом зброї, потім рука.
    У руці: клинок на вузол 'Weapon' (права рука), піхви лишаються на місці;
    луки — в ліву руку (вузол 'Torch')."""
    if mode == "DRAWN":
        order = ["Torch", "Bip01 L Hand", "Weapon"] if weapon.get("type") == "bow" else ["Weapon"]
        for bone in order:
            if _attach_rigid(objs, arm, bone, keep_scabbard=True):
                return True
        warnings.append(f"Skeleton has no node for {weapon.get('edid')} ({', '.join(order)})")
        return False
    else:
        prn = _prn_of(objs)
        if prn:                       # уже поставлено імпортером
            if weapon.get("type") == "staff":
                _flip_on_back(objs, arm)
            return True
        order = [SHEATH_BONE.get(weapon.get("type"), "SideWeapon"), "Weapon"]
    for bone in order:
        if _attach_rigid(objs, arm, bone):
            return True
    warnings.append(f"Skeleton has no node for {weapon.get('edid')} ({', '.join(order)})")
    return False


def choose_ammo(db, items):
    for key, _count in items or []:
        kind, rec = resolve_item(db, key)
        if kind == "ammo" and rec.get("model"):
            return rec
    return None


def _import_quiver(data, arm, db, items, warnings):
    ammo = choose_ammo(db or {}, items)
    p = _resolve(data, "meshes", ammo["model"]) if ammo else None
    if not p:
        return []
    q = _import(p, arm, data, warnings)
    for o in q:
        o["oblivion_weapon"] = ammo.get("edid", "")
    # Arrow:0 — верхня стріла сагайдака: її ж лук накладає під час пострілу
    # (див. weapondyn.setup_bow), до того вона лежить у сагайдаку
    if not _prn_of(q):
        _attach_rigid(q, arm, "Quiver")
    from . import weapondyn
    count = sum(int(c or 0) for k, c in (items or []) if resolve_item(db or {}, k)[1] is ammo)
    weapondyn.quiver_count(q, count or 1)
    return q


def _import_weapon(data, arm, db, items, mode, warnings, quiver="ALWAYS"):
    """Зброя і сагайдак. quiver: WITH_BOW (лише з луком), ALWAYS (коли є стріли)
    або NONE. Повертає (запис_зброї, об'єкти)."""
    weapon = choose_weapon(db or {}, items) if mode != "NONE" else None
    out = []
    want_quiver = quiver == "ALWAYS" or (quiver == "WITH_BOW" and weapon and weapon.get("type") == "bow")
    if want_quiver:
        out += _import_quiver(data, arm, db, items, warnings)
    if not weapon:
        return None, out
    path = _resolve(data, "meshes", weapon["model"])
    if not path:
        warnings.append(f"Weapon model not found: meshes\\{weapon['model']}")
        return weapon, []
    n0 = len(warnings)
    objs = _import(path, arm, data, warnings)
    # вузла з Prn зброї може не бути (у гоблінів немає SideWeapon) — див. нижче
    warnings[n0:] = [w for w in warnings[n0:] if not w.startswith("Parent bone '")]
    for o in objs:
        o["oblivion_weapon"] = weapon.get("edid", "")
    from . import weapondyn
    if not weapondyn.make_switchable(objs, arm, weapon, mode, warnings):
        _place_weapon(objs, arm, weapon, mode, warnings)
    if weapon.get("type") == "bow":
        weapondyn.setup_bow(objs, path, arm, out)
    out += objs
    return weapon, out


MAX_SPARE = 16


def _spare_equipment(data, arm, db, items, created, col, name, warnings):
    """Зброя, щити й стріли з інвентаря, які не використовуються."""
    used = {o.get("oblivion_weapon") for o in created} | {o.get("oblivion_outfit") for o in created}
    used.discard(None)
    objs, n, seen = [], 0, set()
    for key, _count in items or []:
        kind, rec = resolve_item(db or {}, key)
        if not rec or rec.get("edid") in used or rec.get("edid") in seen:
            continue
        is_shield = kind == "armor" and "shield" in (rec.get("slots") or [])
        if kind not in ("weapon", "ammo") and not is_shield:
            continue
        model = rec.get("male") if is_shield else rec.get("model")
        path = _resolve(data, "meshes", model) if model else None
        if not path:
            continue
        seen.add(rec.get("edid"))
        w0 = len(warnings)
        got = _import(path, arm, data, warnings)
        warnings[w0:] = [w for w in warnings[w0:] if not w.startswith("Parent bone '")]
        if kind == "weapon":
            _place_weapon(got, arm, rec, "SHEATHED", warnings)
        elif kind == "ammo" and not _prn_of(got):
            _attach_rigid(got, arm, "Quiver")
        for o in got:
            o["oblivion_spare"] = rec.get("edid", "")
        objs += got
        n += 1
        if n >= MAX_SPARE:
            warnings.append(f"Only the first {MAX_SPARE} spare weapons/shields were imported")
            break
    if not objs:
        return
    scol = bpy.data.collections.new(f"Equipment_{name}")
    col.children.link(scol)
    _move_to([o for o in objs if o.name in bpy.data.objects], scol)
    lc = _layer_collection(bpy.context.view_layer.layer_collection, scol)
    if lc is not None:
        lc.exclude = True


def _layer_collection(lc, col):
    if lc.collection == col:
        return lc
    for ch in lc.children:
        hit = _layer_collection(ch, col)
        if hit:
            return hit
    return None


def _collection(name):
    col = bpy.data.collections.new(name)
    bpy.context.scene.collection.children.link(col)
    return col


def _move_to(objs, col):
    for o in objs:
        for c in list(o.users_collection):
            c.objects.unlink(o)
        col.objects.link(o)


def _import(path, arm, data, warnings):
    from . import nif_parser, importer
    try:
        nif = nif_parser.load_nif(path)
        res = importer.import_nif(nif, path, data_folder=data, arm_override=arm)
    except Exception as e:
        logger.exception("import failed: %s", path)
        warnings.append(f"{os.path.basename(path)}: {e}")
        return []
    warnings.extend(res["warnings"])
    return res["objects"]


def race_scale(race, female):
    """Масштаб раси (X, Y, Z) = (вага, вага, зріст): зріст — загальний розмір,
    вага — ширина (вікі CS: «Weight determines how wide your race is»).
    Напр. Wood Elf (Ч) 0.95 x 0.95 x 0.9 — низький і кремезний."""
    i = 1 if female else 0
    try:
        h = float((race or {}).get("height", [1.0, 1.0])[i] or 1.0)
        w = float((race or {}).get("weight", [1.0, 1.0])[i] or 1.0)
    except (TypeError, ValueError, IndexError):
        return (1.0, 1.0, 1.0)
    return (w, w, h)


def apply_race_scale(obj, race, female):
    sx, sy, sz = race_scale(race, female)
    if (sx, sy, sz) != (1.0, 1.0, 1.0) and obj is not None:
        obj.scale = (obj.scale[0] * sx, obj.scale[1] * sy, obj.scale[2] * sz)
        obj["oblivion_race_scale"] = (sx, sy, sz)


def build_character(face, data, db, race=None, name="Character", items=None,
                    skeleton_rel=None, female=False, with_outfit=True, warnings=None,
                    weapons="SHEATHED", quiver="ALWAYS", spare_items=None, spare=True):
    """spare_items: інвентар, з якого беруться невикористані зброя/щити/стріли
    (типово items). Вони йдуть у піхвах у вимкнену колекцію 'Equipment_<ім'я>',
    щоб персонажа можна було переозброїти."""
    from . import armature, nif_parser, npc, fgsystem, head
    warnings = warnings if warnings is not None else []
    col = _collection(name)
    created = []
    race_edid = (race or {}).get("edid", "").lower()

    # скелет
    skel_rel = skeleton_rel or ("Characters\\_Male\\SkeletonBeast.NIF" if race_edid in BEAST_RACES
                                else "Characters\\_Male\\skeleton.nif")
    skel = _resolve(data, "meshes", skel_rel) or _resolve(data, "meshes", "Characters\\_Male\\skeleton.nif")
    if not skel:
        raise ValueError(f"Skeleton not found: meshes\\{skel_rel}")
    arm = armature.build_armature(nif_parser.load_nif(skel), name=f"{name}_skeleton",
                                  source_path=os.path.normcase(os.path.abspath(skel)) + "#" + name)
    created.append(arm)

    # одяг
    w = choose_weapon(db or {}, items) if (with_outfit and weapons != "NONE") else None
    outfit, used = (choose_outfit(db or {}, items, two_handed=bool(w and w.get("type") in TWO_HANDED))
                    if with_outfit else ([], set()))
    for kind, rec in outfit:
        rel = (rec.get("female") if female else "") or rec.get("male")
        path = _resolve(data, "meshes", rel) if rel else None
        if not path:
            warnings.append(f"Outfit model not found: meshes\\{rel} ({rec.get('edid')})")
            continue
        objs = _import(path, arm, data, warnings)
        skin_part = next((sl for sl in ("upperbody", "lowerbody", "hand", "foot")
                          if sl in rec.get("slots", [])), None)
        for o in objs:
            o["oblivion_outfit"] = rec.get("edid", "")
            # голе тіло під одягом (руки з-під мантії, ноги під спідницею)
            if skin_part and o.type == "MESH" and o.active_material \
                    and "skin" in o.active_material.name.lower():
                # костюм на кілька слотів (тіло + руки): частину беремо з власної
                # текстури шкіри в NIF (HandMale.dds -> руки), а не з першого слота
                o["oblivion_skin_part"] = _skin_part_of(o) or skin_part
        created += objs

    # тіло
    body_dir = os.path.dirname(skel)
    textures = ((race or {}).get("body", {}).get("female" if female else "male", {}) or {}).get("textures", {})
    for o in created:
        part = o.get("oblivion_skin_part")
        icon = textures.get(part) if part else None
        tex = _resolve(data, "textures", icon) if icon else None
        if tex:
            head._retexture(o, tex)
    for part, fname in BODY_FILES[bool(female)].items():
        if part in used:
            continue
        from .materials import resolve_ci
        path = resolve_ci(body_dir, fname)
        if not path:
            warnings.append(f"Body part not found: {fname}")
            continue
        objs = _import(path, arm, data, warnings)
        for o in objs:
            if o.type != "MESH":
                continue
            o["oblivion_body_part"] = part
            icon = textures.get(part)
            # білизна / пов'язка лишаються зі своєю текстурою
            if icon and o.active_material and "skin" in o.active_material.name.lower():
                tex = _resolve(data, "textures", icon)
                if tex:
                    head._retexture(o, tex)
        created += objs
    tail = ((race or {}).get("body", {}).get("female" if female else "male", {}) or {}).get("tail")
    if tail and "tail" not in used:
        p = _resolve(data, "meshes", tail)
        if p:
            created += _import(p, arm, data, warnings)

    # голова
    hface = dict(face)
    hface["female"] = female
    res = npc.build(hface, data, arm, race=race, name=f"{name}_head", warnings=warnings)
    ctrl = res["controller"]
    created += res["objects"]
    # шоломи й каптури (слот 'hair') ховають волосся і вуха;
    # закриті шоломи (слот 'head', напр. даедричний) — усю голову
    hidden_hair = [o for o in res["objects"]
                   if o.type == "MESH"
                   and ("head" in used
                        or ("hair" in used and o.get("oblivion_face_part") in ("extra", "ears")))]

    # зброя (+ сагайдак)
    weapon, wobjs = _import_weapon(data, arm, db, items, weapons if with_outfit else "NONE", warnings,
                                   quiver if with_outfit else "NONE")
    created += wobjs

    # FaceGen на тілі та спорядженні
    sex = "female" if female else "male"
    race_word = "human" if race_edid not in BEAST_RACES else race_edid
    from .materials import resolve_ci
    for o in created:
        if o.type != "MESH":
            continue
        part = o.get("oblivion_body_part") or o.get("oblivion_skin_part")
        if part:
            egt = None
            if part == "upperbody":
                egt = resolve_ci(body_dir, f"upperbody{race_word}{sex}.egt")
            egt = egt or resolve_ci(body_dir, "body.egt")
            if egt and o.active_material and "skin" in o.active_material.name.lower():
                o["fg_egt"] = egt
                o["fg_controller"] = ctrl.name
        if o.get("fg_egm") or o.get("fg_egt"):
            o["fg_controller"] = ctrl.name
    fgsystem.update_geometry(ctrl)
    fgsystem.update_texture(ctrl)

    _move_to([o for o in created if o.name in bpy.data.objects], col)

    # Сховане шоломом (волосся, вуха, закрита голова) лишається у вимкненій колекції 'Extras_<ім'я>',
    # щоб його можна було ввімкнути, переодягнувши персонажа.
    if hidden_hair:
        hcol = bpy.data.collections.new(f"Extras_{name}")
        col.children.link(hcol)
        _move_to(hidden_hair, hcol)
        lc = _layer_collection(bpy.context.view_layer.layer_collection, hcol)
        if lc is not None:
            lc.exclude = True
    if spare and with_outfit:
        _spare_equipment(data, arm, db, spare_items if spare_items is not None else items,
                         created, col, name, warnings)
    arm["oblivion_character"] = name
    apply_race_scale(arm, race, female)
    return {"armature": arm, "controller": ctrl, "objects": created, "outfit": outfit, "weapon": weapon,
            "warnings": warnings, "collection": col}


# Істоти (CREA): скелет (MODL) + частини тіла (NIFZ) в одній теці

def build_creature(rec, data, db=None, name=None, warnings=None, weapons="SHEATHED", quiver="ALWAYS"):
    """Збирає істоту як гра: skeleton.nif, потім усі NIF зі списку NIFZ
    (шляхи відносно теки скелета) на цьому ж скелеті. Зброя/щити з
    інвентаря (гобліни, скелети) — як у NPC."""
    from . import armature, nif_parser
    warnings = warnings if warnings is not None else []
    name = name or rec.get("edid") or "Creature"
    col = _collection(name)
    skel = _resolve(data, "meshes", rec["model"]) if rec.get("model") else None
    if not skel:
        raise ValueError(f"Creature skeleton not found: meshes\\{rec.get('model')}")
    arm = armature.build_armature(nif_parser.load_nif(skel), name=f"{name}_skeleton",
                                  source_path=os.path.normcase(os.path.abspath(skel)) + "#" + name)
    created = [arm]
    folder = os.path.dirname(skel)
    from .materials import resolve_ci
    for part in rec.get("parts", []):
        path = resolve_ci(folder, part) or _resolve(data, "meshes", part)
        if not path:
            warnings.append(f"Creature part not found: {part}")
            continue
        objs = _import(path, arm, data, warnings)
        for o in objs:
            o["oblivion_creature_part"] = part
        created += objs
    w = choose_weapon(db or {}, rec.get("items")) if weapons != "NONE" else None
    outfit, _used = choose_outfit(db or {}, rec.get("items"), two_handed=bool(w and w.get("type") in TWO_HANDED))
    for kind, r in outfit:
        p = _resolve(data, "meshes", r.get("male")) if r.get("male") else None
        if p:
            created += _import(p, arm, data, warnings)
    weapon, wobjs = _import_weapon(data, arm, db, rec.get("items"), weapons, warnings, quiver)
    created += wobjs
    _move_to([o for o in created if o.name in bpy.data.objects], col)
    arm["oblivion_creature"] = rec.get("edid", name)
    return {"armature": arm, "objects": created, "weapon": weapon, "warnings": warnings}
