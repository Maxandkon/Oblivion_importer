"""
Читання .esm/.esp Oblivion: раси, NPC, волосся, очі, одяг, броня, зброя,
істоти, розміщувані об'єкти, комірки й світи.

Працює і в Blender (кнопка Build Table у налаштуваннях), і як окремий
скрипт без Blender:

    python esm.py "C:/Games/Oblivion/Data/Oblivion.esm" [інші.esp ...] -o oblivion_faces.json

Файл читається потоком: потрібні групи розбираються (стиснуті записи
розпаковуються по одному), решта пропускається. Результат — JSON-таблиця,
яку аддон завантажує миттєво. Вміст комірок читається пізніше, на вимогу.

Формат TES4 (заголовки по 20 байтів):
    запис:    type[4] data_size:u32 flags:u32 formid:u32 vc:u32 (+ дані)
              flags & 0x00040000 -> дані = u32 розмір + потік zlib
    GRUP:     'GRUP' group_size:u32 (із заголовком) label[4] type:i32 stamp:u32
    підзапис: type[4] size:u16 (+ дані); 'XXXX' u32 задає наступний розмір

FormID зберігаються як "Plugin.esm:XXXXXX", щоб дані різних плагінів і
збережень (зі своїм порядком завантаження) збігалися.

Частини обличчя раси (після NAM0): INDX 0 голова, 1 вуха (ч), 2 вуха (ж),
3 рот, 4 нижні зуби, 5 верхні зуби, 6 язик, 7 ліве око, 8 праве око;
кожна з MODL (модель) і ICON (текстура шкіри раси).
"""

import json
import os
import struct
import sys
import zlib

WANTED = (b"RACE", b"NPC_", b"HAIR", b"EYES", b"CLOT", b"ARMO", b"LVLI", b"WEAP", b"CREA", b"AMMO", b"WATR")
# розміщувані об'єкти (NAME у REFR) -> таблиця "bases"
BASE_TYPES = (b"STAT", b"DOOR", b"CONT", b"FURN", b"ACTI", b"LIGH", b"MISC", b"FLOR", b"TREE",
              b"BOOK", b"INGR", b"ALCH", b"KEYM", b"APPA", b"SGST", b"SLGM", b"SBSP")
COMPRESSED = 0x00040000
BODY_PART_NAMES = {0: "upperbody", 1: "lowerbody", 2: "hand", 3: "foot", 4: "tail"}
# Слоти тіла (біти BMDT)
BIPED_SLOTS = ["head", "hair", "upperbody", "lowerbody", "hand", "foot", "ring_r", "ring_l",
               "amulet", "weapon", "back_weapon", "side_weapon", "quiver", "shield", "torch", "tail"]
RACE_PART_NAMES = {0: "head", 1: "ears", 2: "ears_female", 3: "mouth", 4: "teethlower",
                   5: "teethupper", 6: "tongue", 7: "eyeleft", 8: "eyeright"}

# Стандартні ігрові раси (коли таблиця не завантажена; FormID з Oblivion.esm)
VANILLA_RACES = {
    0x000907: "Imperial", 0x000D43: "Redguard", 0x0224FD: "Nord", 0x0224FC: "Breton",
    0x0223C7: "Khajiit", 0x0223C8: "WoodElf", 0x023FE9: "Argonian", 0x019204: "HighElf",
    0x0191C1: "DarkElf", 0x0191C0: "Orc",
}


def _subrecords(data):
    off, n, big = 0, len(data), None
    while off + 6 <= n:
        typ = data[off:off + 4]
        size = struct.unpack_from("<H", data, off + 4)[0]
        off += 6
        if typ == b"XXXX":
            big = struct.unpack_from("<I", data, off)[0]
            off += size
            continue
        if big is not None:
            size, big = big, None
        yield typ, data[off:off + size]
        off += size


class _Ctx:
    def __init__(self, plugin, masters, encoding):
        self.plugin, self.masters, self.encoding = plugin, masters, encoding

    def key(self, fid):
        idx = fid >> 24
        owner = self.masters[idx] if idx < len(self.masters) else self.plugin
        return f"{owner}:{fid & 0xFFFFFF:06X}"

    def s(self, raw):
        raw = raw.split(b"\0", 1)[0]
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw.decode(self.encoding, errors="replace")


def _floats(raw):
    return list(struct.unpack(f"<{len(raw) // 4}f", raw[:len(raw) // 4 * 4]))


def _fids(raw):
    return list(struct.unpack(f"<{len(raw) // 4}I", raw[:len(raw) // 4 * 4]))


def _parse_race(ctx, data):
    r = {"edid": "", "name": "", "parts": {}, "icons": {}, "fggs": [], "fgga": [], "fgts": [],
         "eyes": [], "hairs": [], "default_hair": [],
         "body": {"male": {"tail": "", "textures": {}}, "female": {"tail": "", "textures": {}}},
         "playable": False}
    section, idx, sex = None, None, None
    for typ, d in _subrecords(data):
        if typ == b"EDID":
            r["edid"] = ctx.s(d)
        elif typ == b"FULL":
            r["name"] = ctx.s(d)
        elif typ == b"NAM0":
            section = "face"
        elif typ == b"NAM1":
            section, idx = "body", None
        elif typ == b"MNAM" and section == "body":
            sex, idx = "male", None
        elif typ == b"FNAM" and section == "body":
            sex, idx = "female", None
        elif typ == b"MODL" and section == "body" and sex and idx is None:
            r["body"][sex]["tail"] = ctx.s(d)
        elif typ == b"ICON" and section == "body" and sex and idx is not None:
            r["body"][sex]["textures"][BODY_PART_NAMES.get(idx, str(idx))] = ctx.s(d)
        elif typ == b"DATA" and len(d) >= 36:
            r["playable"] = bool(struct.unpack_from("<I", d, len(d) - 4)[0] & 1)
            # 7 бонусів навичок (14 байт) + 2 байти, далі зріст Ч/Ж і вага Ч/Ж
            mh, fh, mw, fw = struct.unpack_from("<4f", d, 16)
            r["height"] = [round(mh, 4), round(fh, 4)]
            r["weight"] = [round(mw, 4), round(fw, 4)]
        elif typ == b"INDX":
            idx = struct.unpack_from("<I", d)[0]
            if section == "body" and sex is None:
                sex = "male"
        elif typ == b"MODL" and section == "face" and idx is not None:
            r["parts"][RACE_PART_NAMES.get(idx, str(idx))] = ctx.s(d)
        elif typ == b"ICON" and section == "face" and idx is not None:
            # текстура шкіри раси для цієї частини (відносно Data\Textures)
            r["icons"][RACE_PART_NAMES.get(idx, str(idx))] = ctx.s(d)
        elif typ == b"FGGS":
            r["fggs"] = _floats(d)
        elif typ == b"FGGA":
            r["fgga"] = _floats(d)
        elif typ == b"FGTS":
            r["fgts"] = _floats(d)
        elif typ == b"ENAM":
            r["eyes"] = [ctx.key(f) for f in _fids(d)]
        elif typ == b"HNAM":
            r["hairs"] = [ctx.key(f) for f in _fids(d)]
        elif typ == b"DNAM":
            r["default_hair"] = [ctx.key(f) for f in _fids(d)]
    return r


def _parse_npc(ctx, data):
    n = {"edid": "", "name": "", "female": False, "race": None, "hair": None, "eyes": None,
         "hair_length": 0.0, "hair_color": [128, 128, 128], "fggs": [], "fgga": [], "fgts": [],
         "items": [], "model": ""}
    for typ, d in _subrecords(data):
        if typ == b"EDID":
            n["edid"] = ctx.s(d)
        elif typ == b"FULL":
            n["name"] = ctx.s(d)
        elif typ == b"MODL":
            n["model"] = ctx.s(d)          # скелет, напр. Characters\\_Male\\SkeletonBeast.NIF
        elif typ == b"ACBS" and len(d) >= 4:
            n["female"] = bool(struct.unpack_from("<I", d)[0] & 1)
        elif typ == b"RNAM" and len(d) >= 4:
            n["race"] = ctx.key(struct.unpack_from("<I", d)[0])
        elif typ == b"HNAM" and len(d) >= 4:
            n["hair"] = ctx.key(struct.unpack_from("<I", d)[0])
        elif typ == b"ENAM" and len(d) >= 4:
            n["eyes"] = ctx.key(struct.unpack_from("<I", d)[0])
        elif typ == b"LNAM" and len(d) >= 4:
            n["hair_length"] = struct.unpack_from("<f", d)[0]
        elif typ == b"HCLR" and len(d) >= 3:
            n["hair_color"] = list(d[:3])
        elif typ == b"FGGS":
            n["fggs"] = _floats(d)
        elif typ == b"FGGA":
            n["fgga"] = _floats(d)
        elif typ == b"FGTS":
            n["fgts"] = _floats(d)
        elif typ == b"CNTO" and len(d) >= 8:
            fid, count = struct.unpack_from("<Ii", d)
            n["items"].append([ctx.key(fid), count])   # інвентар
    return n


def _parse_simple(ctx, data):
    h = {"edid": "", "name": "", "model": "", "icon": ""}
    for typ, d in _subrecords(data):
        if typ == b"EDID":
            h["edid"] = ctx.s(d)
        elif typ == b"FULL":
            h["name"] = ctx.s(d)
        elif typ == b"MODL":
            h["model"] = ctx.s(d)
        elif typ == b"ICON":
            h["icon"] = ctx.s(d)
    return h


def _parse_wearable(ctx, data):
    w = {"edid": "", "name": "", "slots": [], "flags": 0, "male": "", "female": "",
         "male_world": "", "female_world": "", "icon": "", "icon_female": ""}
    for typ, d in _subrecords(data):
        if typ == b"EDID":
            w["edid"] = ctx.s(d)
        elif typ == b"FULL":
            w["name"] = ctx.s(d)
        elif typ == b"BMDT" and len(d) >= 2:
            bits = struct.unpack_from("<H", d)[0]
            w["slots"] = [BIPED_SLOTS[i] for i in range(16) if bits & (1 << i)]
            w["flags"] = d[2] if len(d) > 2 else 0
        elif typ == b"MODL":
            w["male"] = ctx.s(d)            # модель на тілі (чоловік)
        elif typ == b"MOD2":
            w["male_world"] = ctx.s(d)
        elif typ == b"MOD3":
            w["female"] = ctx.s(d)          # модель на тілі (жінка; порожньо = чоловіча)
        elif typ == b"MOD4":
            w["female_world"] = ctx.s(d)
        elif typ == b"ICON":
            w["icon"] = ctx.s(d)
        elif typ == b"ICO2":
            w["icon_female"] = ctx.s(d)
    return w


WEAPON_TYPES = ["blade1h", "blade2h", "blunt1h", "blunt2h", "staff", "bow"]


def _parse_weap(ctx, data):
    w = {"edid": "", "name": "", "model": "", "type": ""}
    for typ, d in _subrecords(data):
        if typ == b"EDID":
            w["edid"] = ctx.s(d)
        elif typ == b"FULL":
            w["name"] = ctx.s(d)
        elif typ == b"MODL":
            w["model"] = ctx.s(d)
        elif typ == b"DATA" and len(d) >= 4:
            t = struct.unpack_from("<I", d)[0]
            w["type"] = WEAPON_TYPES[t] if t < len(WEAPON_TYPES) else str(t)
    return w


def _parse_crea(ctx, data):
    """Істота: скелет (MODL), частини тіла (NIFZ, відносно теки скелета),
    анімації (KFFZ), інвентар (CNTO)."""
    c = {"edid": "", "name": "", "model": "", "parts": [], "anims": [], "items": []}
    for typ, d in _subrecords(data):
        if typ == b"EDID":
            c["edid"] = ctx.s(d)
        elif typ == b"FULL":
            c["name"] = ctx.s(d)
        elif typ == b"MODL":
            c["model"] = ctx.s(d)
        elif typ == b"NIFZ":
            c["parts"] = [ctx.s(x) for x in d.split(b"\0") if x]
        elif typ == b"KFFZ":
            c["anims"] = [ctx.s(x) for x in d.split(b"\0") if x]
        elif typ == b"CNTO" and len(d) >= 8:
            fid, cnt = struct.unpack_from("<Ii", d)
            c["items"].append([ctx.key(fid), cnt])
    return c


def _parse_base(ctx, data, typ=b""):
    """Розміщуваний об'єкт: модель, а також дані світла / дерева."""
    b = {"type": typ.decode(), "edid": "", "model": ""}
    for t, d in _subrecords(data):
        if t == b"EDID":
            b["edid"] = ctx.s(d)
        elif t == b"MODL":
            b["model"] = ctx.s(d)
        elif t == b"ICON":
            b["icon"] = ctx.s(d)
        elif t == b"DATA" and typ == b"LIGH" and len(d) >= 24:
            _time, radius = struct.unpack_from("<iI", d)
            r, g, bl = d[8], d[9], d[10]
            flags = struct.unpack_from("<I", d, 12)[0]
            falloff, fov = struct.unpack_from("<ff", d, 16)
            b["light"] = {"radius": radius, "color": [r, g, bl], "flags": flags,
                          "falloff": falloff, "fov": fov}
        elif t == b"BNAM" and typ == b"TREE" and len(d) >= 8:
            b["billboard"] = list(struct.unpack_from("<ff", d))
    return b


def _parse_ltex(ctx, data):
    lt = {"edid": "", "icon": ""}
    for t, d in _subrecords(data):
        if t == b"EDID":
            lt["edid"] = ctx.s(d)
        elif t == b"ICON":
            lt["icon"] = ctx.s(d)
    return lt


def _parse_cell_header(ctx, data):
    c = {"edid": "", "name": "", "interior": False, "grid": None}
    for t, d in _subrecords(data):
        if t == b"EDID":
            c["edid"] = ctx.s(d)
        elif t == b"FULL":
            c["name"] = ctx.s(d)
        elif t == b"DATA" and d:
            c["interior"] = bool(d[0] & 1)
            c["has_water"] = bool(d[0] & 2)
        elif t == b"XCLC" and len(d) >= 8:
            c["grid"] = list(struct.unpack_from("<ii", d))
        elif t == b"XCLW" and len(d) >= 4:
            c["water"] = struct.unpack_from("<f", d)[0]
        elif t == b"XCWT" and len(d) >= 4:
            c["water_type"] = ctx.key(struct.unpack_from("<I", d)[0])
        elif t == b"XCLL" and len(d) >= 36:
            c["light"] = {"ambient": list(d[0:3]), "directional": list(d[4:7]), "fog": list(d[8:11]),
                          "fog_near": struct.unpack_from("<f", d, 12)[0],
                          "fog_far": struct.unpack_from("<f", d, 16)[0],
                          "rot": list(struct.unpack_from("<ii", d, 20))}
    return c


def _parse_lvli(ctx, data):
    l = {"edid": "", "chance_none": 0, "flags": 0, "entries": []}
    for typ, d in _subrecords(data):
        if typ == b"EDID":
            l["edid"] = ctx.s(d)
        elif typ == b"LVLD" and d:
            l["chance_none"] = d[0]
        elif typ == b"LVLF" and d:
            l["flags"] = d[0]
        elif typ == b"LVLO" and len(d) >= 8:
            level = struct.unpack_from("<h", d)[0]
            fid = struct.unpack_from("<I", d, 4)[0]
            count = struct.unpack_from("<h", d, 8)[0] if len(d) >= 10 else 1
            l["entries"].append([level, ctx.key(fid), count])
    return l


def _parse_watr(ctx, data):
    """Тип води (WATR): текстура-деталь, прозорість, кольори й параметри шейдера.
    DATA (102 байти): 11 float (вітер, хвилі, Sun power, Reflectivity, Fresnel,
    прокрутка X/Y, туман), кольори Shallow/Deep/Reflection (RGBA байти),
    Texture blend (байт), 10 float (дощ / зміщення), uint16 шкода."""
    w = {"edid": "", "texture": "", "opacity": 255, "flags": 0}
    for t, d in _subrecords(data):
        if t == b"EDID":
            w["edid"] = ctx.s(d)
        elif t == b"TNAM":
            w["texture"] = ctx.s(d)
        elif t == b"ANAM" and d:
            w["opacity"] = d[0]
        elif t == b"FNAM" and d:
            w["flags"] = d[0]                      # 1 шкодить, 2 відбиває
        elif t == b"DATA" and len(d) >= 60:
            f = [round(x, 5) for x in struct.unpack_from("<11f", d, 0)]
            (w["wind_velocity"], w["wind_direction"], w["wave_amplitude"], w["wave_frequency"],
             w["sun_power"], w["reflectivity"], w["fresnel"], w["scroll_x"], w["scroll_y"],
             w["fog_near"], w["fog_far"]) = f
            w["shallow"] = list(d[44:47])
            w["deep"] = list(d[48:51])
            w["reflection"] = list(d[52:55])
            w["texture_blend"] = d[56]
            if len(d) >= 102:
                w["damage"] = struct.unpack_from("<H", d, 100)[0]
        elif t == b"DATA" and len(d) >= 2:
            w["damage"] = struct.unpack_from("<H", d, len(d) - 2)[0]
        elif t == b"GNAM" and len(d) >= 12:
            w["variants"] = [ctx.key(x) if x else None for x in struct.unpack_from("<3I", d)]  # день, ніч, під водою
    return w


_PARSERS = {b"CLOT": ("clothing", _parse_wearable), b"ARMO": ("armor", _parse_wearable),
            b"LVLI": ("leveled", _parse_lvli), b"WEAP": ("weapons", _parse_weap), b"CREA": ("creatures", _parse_crea), b"AMMO": ("ammo", _parse_weap),
            b"LTEX": ("ltex", _parse_ltex),b"RACE": ("races", _parse_race), b"NPC_": ("npcs", _parse_npc),
            b"HAIR": ("hairs", _parse_simple), b"EYES": ("eyes", _parse_simple),
            b"WATR": ("waters", _parse_watr)}


def read_plugin(path, db=None, encoding="cp1252", progress=None):
    """Додає записи одного плагіна до таблиці db і повертає її."""
    db = db if db is not None else {}
    for k in ("races", "npcs", "hairs", "eyes", "clothing", "armor", "leveled", "weapons", "creatures",
              "ammo", "bases", "ltex", "cells", "worlds", "waters"):
        db.setdefault(k, {})
    db.setdefault("plugins", [])
    plugin = os.path.basename(path)
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        hdr = f.read(20)
        if hdr[:4] != b"TES4":
            raise ValueError(f"{plugin}: not a TES4 plugin")
        dsize = struct.unpack_from("<I", hdr, 4)[0]
        masters = [s.split(b"\0")[0].decode("latin-1")
                   for t, s in _subrecords(f.read(dsize)) if t == b"MAST"]
        ctx = _Ctx(plugin, masters, encoding)
        db["plugins"].append(plugin)

        def read_group_records(end):
            while f.tell() < end:
                h = f.read(20)
                if len(h) < 20:
                    return
                typ = h[:4]
                if typ == b"GRUP":
                    gsize = struct.unpack_from("<I", h, 4)[0]
                    read_group_records(f.tell() - 20 + gsize)   # вкладені групи (у цих типах не використовуються)
                    continue
                dsz, flags, fid = struct.unpack_from("<III", h, 4)
                data = f.read(dsz)
                if flags & 0x20:            # видалений запис
                    continue
                if flags & COMPRESSED:
                    data = zlib.decompress(data[4:])
                if typ in BASE_TYPES:
                    rec = _parse_base(ctx, data, typ)
                    rec["plugin"] = plugin
                    db["bases"][ctx.key(fid)] = rec
                    continue
                table, parser = _PARSERS[typ]
                rec = parser(ctx, data)
                rec["plugin"] = plugin
                db[table][ctx.key(fid)] = rec

        while True:
            h = f.read(20)
            if len(h) < 20:
                break
            if h[:4] != b"GRUP":
                raise ValueError(f"{plugin}: unexpected top-level {h[:4]!r} at {f.tell() - 20}")
            gsize = struct.unpack_from("<I", h, 4)[0]
            label = h[8:12]
            start = f.tell() - 20
            if label in WANTED or label in BASE_TYPES or label == b"LTEX":
                read_group_records(start + gsize)
            elif label in (b"CELL", b"WRLD"):
                _index_cells(f, ctx, db, plugin, start + 20, start + gsize, None)
            f.seek(start + gsize)
            if progress:
                progress(f.tell() / size)
    return db


def _rec_data(f, h):
    dsz, flags, _fid = struct.unpack_from("<III", h, 4)
    data = f.read(dsz)
    if flags & COMPRESSED:
        data = zlib.decompress(data[4:])
    return data, flags


def _index_cells(f, ctx, db, plugin, start, end, world, top=False):
    """Індексує лише заголовки CELL / WRLD; дочірні групи запам'ятовуються
    за зсувом у файлі (читаються пізніше, по одній комірці).

    top: безпосередньо в дочірній групі світу. CELL там (поза блоками
    зовнішніх комірок) — постійна комірка світу; вона теж має XCLC 0,0,
    тож за сіткою її не відрізнити від справжньої комірки 0,0."""
    pos, last = start, None
    while pos < end:
        f.seek(pos)
        h = f.read(20)
        if len(h) < 20:
            return
        typ = h[:4]
        if typ == b"GRUP":
            gsize, label, gtype = struct.unpack_from("<I4si", h, 4)
            if gtype == 6:                                            # дочірні записи комірки
                # власник групи — у її мітці (FormID комірки), а не «попередній
                # CELL»: інакше група видаленої / пропущеної комірки дістається сусідові
                owner = db["cells"].get(ctx.key(struct.unpack_from("<I", label)[0]))
                owner = owner if owner is not None else last
                if owner is not None:
                    owner.setdefault("sources", []).append([plugin, pos])
            elif gtype == 1:                                          # дочірні записи світу
                wkey = ctx.key(struct.unpack_from("<I", label)[0])
                _index_cells(f, ctx, db, plugin, pos + 20, pos + gsize, wkey, top=True)
                last = None
            elif gtype in (2, 3, 4, 5):
                _index_cells(f, ctx, db, plugin, pos + 20, pos + gsize, world, top=False)
            pos += gsize
            continue
        dsz, flags, fid = struct.unpack_from("<III", h, 4)
        if typ in (b"CELL", b"WRLD") and not flags & 0x20:
            data, _fl = _rec_data(f, h)
            key = ctx.key(fid)
            if typ == b"WRLD":
                w = db["worlds"].setdefault(key, {})
                w.setdefault("parent", None)        # ключ є і без WNAM: ознака нової таблиці
                for t, d in _subrecords(data):
                    if t == b"EDID":
                        w["edid"] = ctx.s(d)
                    elif t == b"FULL":
                        w["name"] = ctx.s(d)
                    elif t == b"DNAM" and len(d) >= 8:
                        w["land_height"], w["water_height"] = struct.unpack_from("<ff", d)
                    elif t == b"NAM2" and len(d) >= 4:
                        w["water_type"] = ctx.key(struct.unpack_from("<I", d)[0])
                    elif t == b"WNAM" and len(d) >= 4:          # батьківський світ (міста -> Tamriel)
                        w["parent"] = ctx.key(struct.unpack_from("<I", d)[0])
                w["plugin"] = plugin
                last = None
            else:
                c = db["cells"].setdefault(key, {"sources": []})
                hdr = _parse_cell_header(ctx, data)
                for k, v in hdr.items():
                    if v not in (None, "") or k not in c:
                        c[k] = v
                c["world"] = world
                c["plugin"] = plugin
                if world and top and not c.get("interior"):
                    c["persistent"] = True
                    db["worlds"].setdefault(world, {})["persistent"] = key
                last = c
        pos += 20 + dsz


REF_TYPES = (b"REFR", b"ACHR", b"ACRE")


def _parse_ref(ctx, data, typ):
    r = {"kind": typ.decode(), "base": None, "pos": [0, 0, 0], "rot": [0, 0, 0], "scale": 1.0}
    for t, d in _subrecords(data):
        if t == b"NAME" and len(d) >= 4:
            r["base"] = ctx.key(struct.unpack_from("<I", d)[0])
        elif t == b"DATA" and len(d) >= 24:
            v = struct.unpack_from("<6f", d)
            r["pos"], r["rot"] = list(v[:3]), list(v[3:])
        elif t == b"XSCL" and len(d) >= 4:
            r["scale"] = struct.unpack_from("<f", d)[0]
        elif t == b"EDID":
            r["edid"] = ctx.s(d)
        elif t == b"XTEL" and len(d) >= 4:
            r["teleport"] = ctx.key(struct.unpack_from("<I", d)[0])
    return r


def _parse_land(ctx, data):
    """Висоти (33x33, ігрові одиниці), кольори вершин, шари текстур."""
    land = {"heights": None, "colors": None, "base": [None] * 4, "layers": []}
    cur = None
    for t, d in _subrecords(data):
        if t == b"VHGT" and len(d) >= 4 + 33 * 33:
            off = struct.unpack_from("<f", d)[0]
            deltas = struct.unpack_from("<1089b", d, 4)
            h = []
            row = off
            for y in range(33):
                row += deltas[y * 33]
                v = row
                line = [v * 8.0]
                for x in range(1, 33):
                    v += deltas[y * 33 + x]
                    line.append(v * 8.0)
                h.append(line)
            land["heights"] = h
        elif t == b"VCLR" and len(d) >= 33 * 33 * 3:
            land["colors"] = list(d[:33 * 33 * 3])
        elif t == b"BTXT" and len(d) >= 8:
            fid, quad = struct.unpack_from("<IB", d)
            if quad < 4:
                land["base"][quad] = ctx.key(fid) if fid else None
        elif t == b"ATXT" and len(d) >= 8:
            fid, quad, _u, layer = struct.unpack_from("<IBBh", d)
            cur = {"ltex": ctx.key(fid) if fid else None, "quad": quad, "layer": layer, "alpha": []}
            land["layers"].append(cur)
        elif t == b"VTXT" and cur is not None:
            for i in range(len(d) // 8):
                p, _u, a = struct.unpack_from("<HHf", d, i * 8)
                cur["alpha"].append([p, a])
    return land


def read_cell_children(path, offset, encoding="cp1252", masters=None):
    """REFR/ACHR/ACRE і LAND однієї групи дочірніх записів комірки (зсув з
    індексу). Повертає {"refs": {ключ: посилання}, "land": land|None}."""
    plugin = os.path.basename(path)
    out = {"refs": {}, "land": None}
    with open(path, "rb") as f:
        hdr = f.read(20)
        dsize = struct.unpack_from("<I", hdr, 4)[0]
        if masters is None:
            masters = [s.split(b"\0")[0].decode("latin-1")
                       for t, s in _subrecords(f.read(dsize)) if t == b"MAST"]
        ctx = _Ctx(plugin, masters, encoding)
        f.seek(offset)
        h = f.read(20)
        if h[:4] != b"GRUP":
            raise ValueError(f"{plugin}: no group at {offset}")
        end = offset + struct.unpack_from("<I", h, 4)[0]

        def walk(pos, end):
            while pos < end:
                f.seek(pos)
                h = f.read(20)
                typ = h[:4]
                if typ == b"GRUP":
                    gsize = struct.unpack_from("<I", h, 4)[0]
                    walk(pos + 20, pos + gsize)
                    pos += gsize
                    continue
                dsz, flags, fid = struct.unpack_from("<III", h, 4)
                if typ in REF_TYPES or typ == b"LAND":
                    data, _fl = _rec_data(f, h)
                    key = ctx.key(fid)
                    if flags & 0x20:
                        out["refs"][key] = None          # видалено цим плагіном
                    elif typ == b"LAND":
                        out["land"] = _parse_land(ctx, data)
                    else:
                        r = _parse_ref(ctx, data, typ)
                        r["disabled"] = bool(flags & 0x800)
                        r["vwd"] = bool(flags & 0x8000)
                        out["refs"][key] = r
                pos += 20 + dsz
        walk(offset + 20, end)
    return out


# Польські літери, що в cp1250 стоять там, де в cp1252 символи, яких
# немає в західних текстах: ą (0xB9, "¹") і ł (0xB3, "³").
_POLISH_MARKERS = (0xB9, 0xB3)


def detect_encoding(path, sample=64 << 20):
    """'cp1250' для польського видання (CD Projekt), інакше 'cp1252' —
    офіційні англійське, французьке, німецьке, італійське й іспанське.
    Рахує дві літери-ознаки в підзаписах FULL (назвах) на початку файлу."""
    import re
    with open(path, "rb") as f:
        b = f.read(sample)
    hits = total = 0
    for m in re.finditer(rb"FULL(..)", b):
        n = int.from_bytes(m.group(1), "little")
        if not 1 < n < 256:
            continue
        txt = b[m.end():m.end() + n]
        total += 1
        hits += sum(txt.count(bytes([c])) for c in _POLISH_MARKERS)
    return "cp1250" if total and hits >= max(20, total // 100) else "cp1252"


def read_plugins(paths, encoding="auto", progress=None):
    """encoding 'auto': визначається за першим плагіном (Oblivion.esm)."""
    if encoding == "auto":
        encoding = detect_encoding(paths[0]) if paths else "cp1252"
    db = None
    for p in paths:
        db = read_plugin(p, db, encoding, progress)
    db["encoding"] = encoding
    return db


def save_json(db, path):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False)


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def form_key(plugin, formid):
    return f"{plugin}:{formid & 0xFFFFFF:06X}"


def land_report(plugins, world_edid, coords):
    """Друкує все про рельєф вказаних комірок: звідки береться LAND, його
    висоти, текстури та стики з сусідами (для пошуку зіпсованих комірок)."""
    db = read_plugins(plugins, "auto")
    paths = {os.path.basename(p): p for p in plugins}
    wk = [k for k, w in db["worlds"].items() if (w.get("edid") or "").lower() == world_edid.lower()]
    if not wk:
        print("world not found:", world_edid, "| worlds:", sorted(w.get("edid", "") for w in db["worlds"].values()))
        return
    wk = wk[0]
    grid = {}
    dup = []
    for k, c in db["cells"].items():
        if c.get("world") == wk and c.get("grid") is not None and not c.get("persistent"):
            g = tuple(c["grid"])
            if g in grid:
                dup.append((g, grid[g], k))
            grid[g] = k
    print(f"world {world_edid} = {wk}, parent {db['worlds'][wk].get('parent')}, "
          f"{len(grid)} cells, duplicate grid cells: {dup[:10]}")

    def land_of(g):
        k = grid.get(g)
        if not k:
            return None, []
        info, land = [], None
        for plugin, off in db["cells"][k].get("sources", []):
            with open(paths[plugin], "rb") as f:
                f.seek(off)
                h = f.read(20)
                lab = struct.unpack_from("<I", h, 8)[0]
            part = read_cell_children(paths[plugin], off)
            info.append((plugin, off, f"group label {lab:08X}", "LAND" if part["land"] else "no LAND"))
            if part["land"] is not None:
                land = part["land"]
        return land, info

    def edge(h, side):
        if side == "W":
            return [h[y][0] for y in range(33)]
        if side == "E":
            return [h[y][32] for y in range(33)]
        if side == "S":
            return list(h[0])
        return list(h[32])

    for i in range(0, len(coords) - 1, 2):
        g = (coords[i], coords[i + 1])
        k = grid.get(g)
        c = db["cells"].get(k, {})
        print(f"\n== cell {g}: key {k} edid {c.get('edid', '')!r} plugin {c.get('plugin')}")
        land, info = land_of(g)
        for row in info:
            print("   source", *row)
        if land is None:
            print("   no LAND")
            continue
        hs = land.get("heights")
        if hs:
            flat = [v for r in hs for v in r]
            print(f"   heights min {min(flat):.0f} max {max(flat):.0f}")
        print("   base textures (BTXT per quad):", land["base"])
        print("   layers:", [(l["quad"], l["layer"], l["ltex"], len(l["alpha"])) for l in land["layers"]])
        missing = [l["ltex"] for l in land["layers"] if l["ltex"] and l["ltex"] not in db.get("ltex", {})]
        missing += [b for b in land["base"] if b and b not in db.get("ltex", {})]
        print("   LTEX not in table:", missing, "| vertex colours:", bool(land.get("colors")))
        for side, dg, other in (("W", (-1, 0), "E"), ("E", (1, 0), "W"), ("S", (0, -1), "N"), ("N", (0, 1), "S")):
            nl, _ = land_of((g[0] + dg[0], g[1] + dg[1]))
            if hs and nl and nl.get("heights"):
                d = max(abs(a - b) for a, b in zip(edge(hs, side), edge(nl["heights"], other)))
                print(f"   seam {side}: max height gap {d:.0f}")


def main(argv):
    import argparse
    ap = argparse.ArgumentParser(description="Dump Oblivion RACE/NPC_/HAIR/EYES face data to JSON")
    ap.add_argument("plugins", nargs="+", help="Oblivion.esm first, then .esp files in load order")
    ap.add_argument("-o", "--output", default="oblivion_faces.json")
    ap.add_argument("--waters", action="store_true",
                    help="Write only water types (WATR) and which cells / worlds use them")
    ap.add_argument("--land", nargs="+", metavar="ARG",
                    help="Diagnose terrain: WORLD X Y [X Y ...] (world EDID, e.g. BravilWorld 16 -11)")
    a = ap.parse_args(argv)
    missing = [p for p in a.plugins if not os.path.isfile(p)]
    for p in missing:
        print(f"skipped (no such file): {p}", file=sys.stderr)
    a.plugins = [p for p in a.plugins if os.path.isfile(p)]
    if not a.plugins:
        return
    if a.land:
        return land_report(a.plugins, a.land[0], [int(v) for v in a.land[1:]])
    db = read_plugins(a.plugins, "auto",
                      progress=lambda x: print(f"\r{x * 100:5.1f}%", end="", file=sys.stderr))
    print(file=sys.stderr)
    first = os.path.abspath(a.plugins[0])
    db["meta"] = {"data": os.path.dirname(first), "encoding": db.get("encoding", "cp1252"), "include_mods": False,
                  "plugins": [[os.path.basename(p), int(os.path.getmtime(p)), os.path.getsize(p)] for p in a.plugins]}
    if a.waters:
        out = {"waters": db["waters"],
               "cells": {k: {"edid": c.get("edid", ""), "water_type": c["water_type"]}
                         for k, c in db["cells"].items() if c.get("water_type")},
               "worlds": {k: {"edid": w.get("edid", ""), "water_type": w["water_type"]}
                          for k, w in db["worlds"].items() if w.get("water_type")},
               "plugins": db["plugins"]}
        save_json(out, a.output)
        print(f"{a.output}: {len(out['waters'])} water types, {len(out['cells'])} cells, "
              f"{len(out['worlds'])} worlds")
        return
    save_json(db, a.output)
    print(f"{a.output}: {len(db['races'])} races, {len(db['npcs'])} NPCs, "
          f"{len(db['hairs'])} hairs, {len(db['eyes'])} eyes, {len(db['clothing'])} clothing, "
          f"{len(db['armor'])} armour, {len(db['weapons'])} weapons, {len(db['creatures'])} creatures, "
          f"{len(db['leveled'])} leveled lists, {len(db['bases'])} placeable objects, "
          f"{len(db['cells'])} cells in {len(db['worlds'])} worlds")


if __name__ == "__main__":
    main(sys.argv[1:])
