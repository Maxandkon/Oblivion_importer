r"""Локації: інтер'єрна комірка або зовнішня комірка з сусідами.

Дані беруться з таблиці гри (індекс комірок/світів: кожна комірка пам'ятає,
де в кожному плагіні лежать її дочірні записи) і читаються на вимогу, по
одній комірці, просто з Oblivion.esm / плагінів:

    REFR/ACHR/ACRE  -> екземпляри NIF базового об'єкта (кожен NIF імпортується
                       один раз у приховану колекцію-бібліотеку)
    LIGH            -> точкове / прожекторне світло (+ його модель, якщо є)
    TREE (.spt)     -> заглушка-білборд (схрещені площини розміру BNAM,
                       textures\trees\billboards\<дерево>.dds, якщо є)
    LAND            -> сітка рельєфу 33x33 на комірку: висоти (VHGT), кольори
                       вершин (VCLR), ваги текстур LTEX як атрибути вершин,
                       змішані в одному матеріалі на комірку
    вода            -> площина на висоті води комірки / світу

Зовнішня комірка — 4096 одиниць, 32 x 32 квадрати по 128; позиції
відраховуються від вибраної центральної комірки, усе висить під одним
кореневим Empty з масштабом імпорту.
"""
from __future__ import annotations

import math
import os
import logging

import bpy

from .materials import game_alpha
from mathutils import Euler, Matrix, Vector

logger = logging.getLogger(__name__)

CELL = 4096.0
SQUARE = 128.0


# Допоміжне: індекс

def _plugin_path(db, plugin):
    from .materials import resolve_ci
    data = (db.get("meta") or {}).get("data")
    if not data:
        from . import prefs, npc
        data = npc.find_data_folder(prefs.get_game_folder()) if prefs.get_game_folder() else None
    return resolve_ci(data, plugin) if data else None


def _encoding(db):
    return (db.get("meta") or {}).get("encoding", "cp1252")


def cell_items(db):
    """[(ключ, назва, опис)] для пошуку: інтер'єри та іменовані зовнішні комірки."""
    worlds = db.get("worlds", {})
    out = []
    for k, c in db.get("cells", {}).items():
        if not c.get("sources"):
            continue
        if c.get("interior"):
            label = f"{c.get('name') or c.get('edid')}  [{c.get('edid')}]"
        elif c.get("grid") is not None and not c.get("persistent") and (c.get("edid") or c.get("name")):
            w = worlds.get(c.get("world"), {})
            label = (f"{w.get('edid', '?')}: {c.get('name') or c.get('edid')}  "
                     f"[{c.get('edid')} {c['grid'][0]},{c['grid'][1]}]")
        else:
            continue
        out.append((k, label, k))
    out.sort(key=lambda x: x[1].lower())
    return out


def world_grid(db, world):
    return {tuple(c["grid"]): k for k, c in db.get("cells", {}).items()
            if c.get("world") == world and c.get("grid") is not None and not c.get("persistent")
            and c.get("sources")}


def _untextured(ld):
    return not any(ld.get("base") or []) and not ld.get("layers")


def _land_or_parent(db, world, grid, ld, cache):
    """Світи міст (BravilWorld, AnvilWorld…) — дочірні до Tamriel, і гра
    малює в них рельєф батьківського світу. Власні LAND цих світів — старі
    копії: частина без жодної текстури і з висотами, що не стикуються з
    сусідами. Тому, де в батьківському світі є LAND з тими ж координатами,
    беремо його; свій — лише якщо батьківського немає."""
    parent = (db.get("worlds", {}).get(world) or {}).get("parent")
    if not parent:
        return ld
    key = cache.get(("grid", parent))
    if key is None:
        key = cache[("grid", parent)] = world_grid(db, parent)
    pk = key.get(tuple(grid))
    if not pk:
        return ld
    _r, pl = _read_cell(db, pk, cache)
    return pl if pl is not None else ld


def _read_cell(db, key, cache):
    """Об'єднані посилання (порядок завантаження: пізніші плагіни змінюють / видаляють) і рельєф."""
    from . import esm
    if key in cache:
        return cache[key]
    c = db["cells"][key]
    refs, land = {}, None
    for plugin, offset in c.get("sources", []):
        path = _plugin_path(db, plugin)
        if not path:
            continue
        part = esm.read_cell_children(path, offset, _encoding(db))
        for rk, r in part["refs"].items():
            if r is None:
                refs.pop(rk, None)
            else:
                refs[rk] = r
        if part["land"] is not None:
            land = part["land"]
    cache[key] = (refs, land)
    return refs, land


# Бібліотека моделей (кожен NIF імпортується один раз)

class Library:
    def __init__(self, data_folder, warnings):
        self.data = data_folder
        self.warnings = warnings
        self.cols = {}
        root = bpy.data.collections.get("Oblivion Library")
        if root is None:
            root = bpy.data.collections.new("Oblivion Library")
            locations_collection().children.link(root)
        self.root = root
        lc = _layer_collection(bpy.context.view_layer.layer_collection, root)
        if lc is not None:
            lc.exclude = True
        for ch in root.children:          # моделі з попередніх імпортів використовуються знову
            if ch.get("oblivion_model"):
                self.cols[ch["oblivion_model"]] = ch

    def _new_col(self, name):
        col = bpy.data.collections.new(name[:60])
        self.root.children.link(col)
        return col

    def model(self, rel):
        r"""Колекція з NIF за шляхом meshes\<rel>, або None."""
        from . import importer, nif_parser, prefs
        from .npc import _resolve
        key = rel.lower()
        if key in self.cols:
            return self.cols[key]
        path = _resolve(self.data, "meshes", rel)
        col = None
        if path:
            try:
                prefs._SCALE_OVERRIDE = 1.0
                before = set(bpy.data.objects)
                importer.import_nif(nif_parser.load_nif(path), path, data_folder=self.data)
                new = [o for o in bpy.data.objects if o not in before]
                col = self._new_col(os.path.splitext(os.path.basename(rel))[0])
                col["oblivion_model"] = key
                for o in new:
                    for c in list(o.users_collection):
                        c.objects.unlink(o)
                    col.objects.link(o)
            except Exception as e:
                logger.exception("Library import failed")
                self.warnings.append(f"{rel}: {e}")
                col = None
            finally:
                prefs._SCALE_OVERRIDE = None
        else:
            self.warnings.append(f"Model not found: meshes\\{rel}")
        self.cols[key] = col
        return col

    def tree(self, base):
        """Білборд-заглушка для дерева SpeedTree (.spt)."""
        from .npc import _resolve
        key = "tree:" + base.get("edid", "")
        if key in self.cols:
            return self.cols[key]
        w, h = base.get("billboard") or (300.0, 500.0)
        stem = os.path.splitext(os.path.basename(base.get("model", "")))[0]
        tex = _resolve(self.data, "textures", "trees", "billboards", stem + ".dds") \
            or (_resolve(self.data, "textures", base["icon"]) if base.get("icon") else None)
        me = bpy.data.meshes.new(f"{base.get('edid')}_billboard")
        verts, faces = [], []
        for ang in (0.0, math.pi / 2):
            ca, sa = math.cos(ang), math.sin(ang)
            i = len(verts)
            for x, z in ((-w / 2, 0), (w / 2, 0), (w / 2, h), (-w / 2, h)):
                verts.append((x * ca, x * sa, z))
            faces.append((i, i + 1, i + 2, i + 3))
        me.from_pydata(verts, [], faces)
        uv = me.uv_layers.new(name="UVMap")
        for poly in me.polygons:
            for li, co in zip(poly.loop_indices, ((0, 0), (1, 0), (1, 1), (0, 1))):
                uv.data[li].uv = co
        mat = bpy.data.materials.new(f"{base.get('edid')}_billboard")
        mat.use_nodes = True
        nt = mat.node_tree
        bsdf = nt.nodes.get("Principled BSDF")
        if tex and bsdf is not None:
            t = nt.nodes.new("ShaderNodeTexImage")
            t.image = game_alpha(bpy.data.images.load(tex, check_existing=True))
            nt.links.new(t.outputs["Color"], bsdf.inputs["Base Color"])
            nt.links.new(t.outputs["Alpha"], bsdf.inputs["Alpha"])
        elif bsdf is not None:
            bsdf.inputs["Base Color"].default_value = (0.15, 0.3, 0.1, 1)
        from .materials import _set_render_mode
        _set_render_mode(mat, "CLIP")
        if hasattr(mat, "use_backface_culling"):
            mat.use_backface_culling = False
        me.materials.append(mat)
        obj = bpy.data.objects.new(f"{base.get('edid')}_tree", me)
        obj["oblivion_tree"] = base.get("model", "")
        col = self._new_col(f"tree {base.get('edid')}")
        col["oblivion_model"] = key
        col.objects.link(obj)
        self.cols[key] = col
        return col


def locations_collection():
    """Одна верхня колекція: усі імпортовані локації та спільна бібліотека
    моделей (оригінали в ігровому масштабі, вимкнена) лежать у ній."""
    top = bpy.data.collections.get("Oblivion Locations")
    if top is None:
        top = bpy.data.collections.new("Oblivion Locations")
        bpy.context.scene.collection.children.link(top)
    return top


def _layer_collection(lc, col):
    if lc.collection == col:
        return lc
    for ch in lc.children:
        hit = _layer_collection(ch, col)
        if hit:
            return hit
    return None


# Розміщення

ROT_ORDERS = [
    ("ZYX_NEG", "Z, Y, X (clockwise)", "M = Rx(-x) Ry(-y) Rz(-z): Gamebryo / Construction Set"),
    ("XYZ_NEG", "X, Y, Z (clockwise)", "M = Rz(-z) Ry(-y) Rx(-x)"),
    ("ZYX_POS", "Z, Y, X (counter-clockwise)", "M = Rx(x) Ry(y) Rz(z)"),
    ("XYZ_POS", "X, Y, Z (counter-clockwise)", "M = Rz(z) Ry(y) Rx(x)"),
]


def ref_matrix(r, origin, order="ZYX_NEG"):
    x, y, z = r["rot"]
    sign = -1.0 if order.endswith("NEG") else 1.0
    eu = Euler((sign * x, sign * y, sign * z), "ZYX" if order.startswith("ZYX") else "XYZ")
    loc = Vector(r["pos"]) - origin
    return Matrix.Translation(loc) @ eu.to_matrix().to_4x4() @ Matrix.Scale(r.get("scale") or 1.0, 4)


def _srgb(c):
    c = c / 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _light(name, ldata, scale, energy_k):
    radius = float(ldata.get("radius") or 256) * scale
    flags = int(ldata.get("flags", 0))
    spot = bool(flags & 0x400)
    lt = bpy.data.lights.new(name, "SPOT" if spot else "POINT")
    lt.color = tuple(_srgb(c) for c in ldata.get("color", [255, 255, 255]))
    lt.energy = energy_k * radius * radius
    if hasattr(lt, "use_custom_distance"):
        lt.use_custom_distance = True
        lt.cutoff_distance = radius
    lt.shadow_soft_size = max(radius * 0.02, 0.01)
    if spot:
        lt.spot_size = math.radians(max(1.0, min(float(ldata.get("fov", 90)), 180.0)))
    if flags & 0x4:              # негативне світло
        lt.energy = 0.0
    return lt


# Рельєф

def _quads_of(x, y):
    qs = []
    for qx in ((0,) if x < 16 else (1,) if x > 16 else (0, 1)):
        for qy in ((0,) if y < 16 else (1,) if y > 16 else (0, 1)):
            qs.append(qx + 2 * qy)
    return qs


def _group_socket(ng, name, in_out, kind):
    if hasattr(ng, "interface"):               # 4.0+
        return ng.interface.new_socket(name, in_out=in_out, socket_type=kind)
    return (ng.inputs if in_out == "INPUT" else ng.outputs).new(kind, name)


def _land_texture_path(lt, data_folder, suffix=""):
    """Шлях текстури LTEX (або Default.dds гри, коли текстури немає)."""
    from .npc import _resolve
    icon = (lt or {}).get("icon") or "Default.dds"
    if suffix:
        icon = os.path.splitext(icon)[0] + suffix + ".dds"
    return _resolve(data_folder, "textures", "landscape", icon)


def _land_group(name, entries, slots, land, ltex, data_folder, tiling, warnings):
    """Уся схема рельєфу в одній групі вузлів: текстури LTEX і їхні _n,
    змішані вагами шарів, колір вершин. Назовні — лише Color і Normal."""
    from .materials import _load_image
    ng = bpy.data.node_groups.new(f"{name} Terrain", "ShaderNodeTree")
    _group_socket(ng, "Tiling", "INPUT", "NodeSocketFloat")
    _group_socket(ng, "Color", "OUTPUT", "NodeSocketColor")
    _group_socket(ng, "Normal", "OUTPUT", "NodeSocketVector")
    N, L = ng.nodes, ng.links
    gi = N.new("NodeGroupInput"); gi.location = (-1700, 0)
    go = N.new("NodeGroupOutput"); go.location = (600, 0)
    uvn = N.new("ShaderNodeUVMap"); uvn.location = (-1500, 200); uvn.uv_map = "UVMap"
    xyz = N.new("ShaderNodeCombineXYZ"); xyz.location = (-1500, 0)
    xyz.inputs[2].default_value = 1.0
    L.new(gi.outputs["Tiling"], xyz.inputs[0]); L.new(gi.outputs["Tiling"], xyz.inputs[1])
    mapn = N.new("ShaderNodeMapping"); mapn.location = (-1300, 100)
    mapn.label = "Tiling (per cell)"
    L.new(uvn.outputs[0], mapn.inputs["Vector"]); L.new(xyz.outputs[0], mapn.inputs["Scale"])

    tex = {}
    # Семплерів текстур у шейдері обмаль (EEVEE 4.1 — близько 16 на матеріал):
    # кольорові текстури потрібні всі, карти _n — скільки влізе, від основних.
    MAX_IMAGES = 16
    keys = list(dict.fromkeys(k for _kind, k in entries))
    with_normals = set(keys[:max(0, MAX_IMAGES - len(keys))])

    def tex_nodes(k, y):
        # одна текстура — один вузол, навіть якщо вона і основна, і шар
        if k in tex:
            return tex[k]
        lt = ltex.get(k) if k != "default" else None
        if k != "default" and lt is None:
            warnings.append(f"Land texture record not found: {k} (game default used)")
        path = _land_texture_path(lt, data_folder)
        if not path and lt and lt.get("icon"):
            warnings.append(f"Land texture not found: textures\\landscape\\{lt['icon']} (game default used)")
            path = _land_texture_path(None, data_folder)
        label = (lt or {}).get("edid", "Default")
        if path:
            c = N.new("ShaderNodeTexImage"); c.image = game_alpha(bpy.data.images.load(path, check_existing=True))
            L.new(mapn.outputs[0], c.inputs[0])
        else:                    # немає навіть Default.dds: нейтральний земляний колір
            c = N.new("ShaderNodeRGB"); c.outputs[0].default_value = (0.18, 0.15, 0.1, 1.0)
            label += " (missing)"
        c.location = (-950, y); c.label = label
        npath = _land_texture_path(lt, data_folder, "_n") if path and k in with_normals else None
        if npath:
            n = N.new("ShaderNodeTexImage"); n.image = _load_image(npath, non_color=True)
            L.new(mapn.outputs[0], n.inputs[0])
        else:                    # без _n — рівна нормаль
            n = N.new("ShaderNodeRGB"); n.outputs[0].default_value = (0.5, 0.5, 1.0, 1.0)
        n.location = (-700, y); n.label = label + " _n"
        tex[k] = (c.outputs[0], n.outputs[0])
        return tex[k]

    attrs = {}

    def weight(an, ch, y):
        if an not in attrs:
            a = N.new("ShaderNodeAttribute"); a.attribute_name = an; a.location = (-1300, y)
            sep = N.new("ShaderNodeSeparateColor"); sep.location = (-1100, y)
            L.new(a.outputs["Color"], sep.inputs[0])
            attrs[an] = (a, sep)
        a, sep = attrs[an]
        return a.outputs["Alpha"] if ch == 3 else sep.outputs[ch]

    def mix(fac, a, b, x, y, blend="MIX"):
        m = N.new("ShaderNodeMix"); m.data_type, m.blend_type = "RGBA", blend
        m.location = (x, y)
        if isinstance(fac, float):
            m.inputs[0].default_value = fac
        else:
            L.new(fac, m.inputs[0])
        L.new(a, m.inputs[6]); L.new(b, m.inputs[7])
        return m.outputs[2]

    col = nrm = None
    y = 600
    for i, (kind, k) in enumerate(entries):
        c, n = tex_nodes(k, y)
        if col is None:
            col, nrm = c, n
        else:
            an, ch = slots[i - 1]
            w = weight(an, ch, y)
            col = mix(w, col, c, -400, y)
            nrm = mix(w, nrm, n, -200, y)
        y -= 300
    if land.get("colors"):
        vc = N.new("ShaderNodeVertexColor"); vc.layer_name = "LandColor"; vc.location = (-200, 800)
        col = mix(1.0, col, vc.outputs["Color"], 100, 600, "MULTIPLY")
    nm = N.new("ShaderNodeNormalMap"); nm.uv_map = "UVMap"; nm.location = (300, -200)
    L.new(nrm, nm.inputs["Color"])
    L.new(col, go.inputs["Color"]); L.new(nm.outputs["Normal"], go.inputs["Normal"])
    return ng


def build_land(name, land, grid, origin, ltex, data_folder, tiling, warnings):
    """Сітка рельєфу однієї зовнішньої комірки, відносно початку координат."""
    from .npc import _resolve
    hs = land.get("heights")
    if not hs:
        return None
    gx, gy = grid
    verts = [(gx * CELL + x * SQUARE - origin.x, gy * CELL + y * SQUARE - origin.y, hs[y][x] - origin.z)
             for y in range(33) for x in range(33)]
    faces = [(y * 33 + x, y * 33 + x + 1, (y + 1) * 33 + x + 1, (y + 1) * 33 + x)
             for y in range(32) for x in range(32)]
    me = bpy.data.meshes.new(name)
    me.from_pydata(verts, [], faces)
    me.shade_smooth() if hasattr(me, "shade_smooth") else None
    uv = me.uv_layers.new(name="UVMap")
    for poly in me.polygons:
        for li, vi in zip(poly.loop_indices, poly.vertices):
            uv.data[li].uv = ((vi % 33) / 32.0, (vi // 33) / 32.0)
    if land.get("colors"):
        c = land["colors"]
        attr = me.color_attributes.new("LandColor", "BYTE_COLOR", "POINT")
        for i in range(33 * 33):
            attr.data[i].color = (c[i * 3] / 255.0, c[i * 3 + 1] / 255.0, c[i * 3 + 2] / 255.0, 1.0)

    # ваги текстур для кожної LTEX
    base_w, layer_w, layer_order = {}, {}, {}
    for y in range(33):
        for x in range(33):
            qs = _quads_of(x, y)
            for q in qs:
                k = land["base"][q] or "default"
                base_w.setdefault(k, [0.0] * 1089)[y * 33 + x] += 1.0 / len(qs)
    for lay in land.get("layers", []):
        k = lay.get("ltex") or "default"
        q = lay["quad"]
        ox, oy = 16 * (q % 2), 16 * (q // 2)
        arr = layer_w.setdefault(k, [0.0] * 1089)
        layer_order[k] = min(layer_order.get(k, 99), lay["layer"])
        for p, a in lay["alpha"]:
            lx, ly = p % 17, p // 17
            i = (oy + ly) * 33 + ox + lx
            arr[i] = max(arr[i], float(a))
    # Порядок шарів: основні текстури, далі шари за номером. Вага першого не
    # потрібна (він — підкладка). Ваги пакуємо по 4 в атрибути кольору: окремий
    # атрибут на кожну текстуру швидко вичерпує ліміт атрибутів GPU, і тоді
    # EEVEE малює клітинку рожевою або читає замість ваг сміття (нормалі —
    # синє, сіре/біле).
    entries = [("b", k) for k in base_w] + sorted((("l", k) for k in layer_w), key=lambda e: layer_order[e[1]])
    arrays = [(base_w if kind == "b" else layer_w)[k] for kind, k in entries[1:]]
    slots = []                                   # (атрибут, канал 0..3) для entries[1:]
    for g in range(0, len(arrays), 4):
        chunk = arrays[g:g + 4]
        an = f"LandW{g // 4}"
        at = me.color_attributes.new(an, "FLOAT_COLOR", "POINT")
        flat = []
        for i in range(1089):
            v = [arr[i] for arr in chunk] + [0.0] * (4 - len(chunk))
            flat += v
        at.data.foreach_set("color", flat)
        slots += [(an, c) for c in range(len(chunk))]

    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    bsdf.inputs["Roughness"].default_value = 0.9
    spec = bsdf.inputs.get("Specular IOR Level") or bsdf.inputs.get("Specular")
    if spec is not None:
        spec.default_value = 0.0
    ng = _land_group(name, entries, slots, land, ltex, data_folder, tiling, warnings)
    gn = mat.node_tree.nodes.new("ShaderNodeGroup")
    gn.node_tree = ng
    gn.location = (-350, 0)
    gn.label = "Terrain"
    gn.inputs["Tiling"].default_value = tiling
    mat.node_tree.links.new(gn.outputs["Color"], bsdf.inputs["Base Color"])
    mat.node_tree.links.new(gn.outputs["Normal"], bsdf.inputs["Normal"])
    me.materials.append(mat)
    obj = bpy.data.objects.new(name, me)
    obj["oblivion_land"] = list(grid)
    return obj


# Вода: типи WATR (вбудовані waters.json для офіційних плагінів або таблиця гри)

_BAKED_WATERS = None


def _baked_waters():
    global _BAKED_WATERS
    if _BAKED_WATERS is None:
        import json
        p = os.path.join(os.path.dirname(__file__), "waters.json")
        try:
            with open(p, encoding="utf-8") as f:
                _BAKED_WATERS = json.load(f)
        except (OSError, ValueError):
            _BAKED_WATERS = {}
    return _BAKED_WATERS


def water_type(db, cell_key=None, world_key=None):
    """Запис WATR для комірки (XCWT) чи світу (NAM2): спершу таблиця гри, потім
    вбудовані дані; інакше 'DefaultWater'. None — даних про воду немає."""
    baked = _baked_waters()
    waters = dict(baked.get("waters") or {})
    waters.update(db.get("waters") or {})
    if not waters:
        return None
    key = None
    if cell_key:
        key = ((db.get("cells") or {}).get(cell_key) or {}).get("water_type") \
            or ((baked.get("cells") or {}).get(cell_key) or {}).get("water_type")
    if not key and world_key:
        key = ((db.get("worlds") or {}).get(world_key) or {}).get("water_type") \
            or ((baked.get("worlds") or {}).get(world_key) or {}).get("water_type")
    if key and key in waters:
        return waters[key]
    return next((w for w in waters.values() if w.get("edid", "").lower() == "defaultwater"), None)


def _lin(c):
    return tuple(_srgb(v) for v in c[:3]) + (1.0,)


WATER_MAT = "Oblivion Water"
LAVA_MAT = "Oblivion Lava"


def _is_lava(w):
    return w is not None and "lava" in ((w.get("edid") or "") + " " + (w.get("texture") or "")).lower()


def _scroll_mapping(N, L, w, x=-900, y=0, scale=1 / 1024.0):
    """Координати Object з прокруткою Scroll X/Y запису WATR (одиниць за секунду)."""
    tc = N.new("ShaderNodeTexCoord"); tc.location = (x - 200, y)
    mp = N.new("ShaderNodeMapping"); mp.location = (x, y)
    mp.inputs["Scale"].default_value = (scale, scale, scale)
    L.new(tc.outputs["Object"], mp.inputs["Vector"])
    for i, sp in enumerate((float((w or {}).get("scroll_x") or 0.0), float((w or {}).get("scroll_y") or 0.0))):
        if not sp:
            continue
        fc = mp.inputs["Location"].driver_add("default_value", i)
        d = fc.driver
        d.type = "SCRIPTED"
        v = d.variables.new(); v.name = "fps"
        v.targets[0].id_type = "SCENE"; v.targets[0].id = bpy.context.scene
        v.targets[0].data_path = "render.fps"
        d.expression = f"frame / fps * {sp:.6g}"
    return mp.outputs["Vector"]


def _lava_material(w, data_folder):
    """Лава: лише емісія — текстура лави (або колір запису) з прокруткою.
    Один матеріал на всю лаву, щоб його було легко правити."""
    mat = bpy.data.materials.get(LAVA_MAT)
    if mat is not None:
        return mat
    from .materials import find_texture
    mat = bpy.data.materials.new(LAVA_MAT)
    mat.use_nodes = True
    N, L = mat.node_tree.nodes, mat.node_tree.links
    N.remove(N.get("Principled BSDF"))
    out = N.get("Material Output"); out.location = (300, 0)
    em = N.new("ShaderNodeEmission"); em.location = (100, 0)
    em.inputs["Strength"].default_value = 1.0
    tex = find_texture("textures\\" + w["texture"], "", data_folder) if w.get("texture") else None
    if tex:
        img = N.new("ShaderNodeTexImage"); img.location = (-250, 0)
        img.image = game_alpha(bpy.data.images.load(tex, check_existing=True))
        L.new(_scroll_mapping(N, L, w, -500, 0), img.inputs["Vector"])
        L.new(img.outputs["Color"], em.inputs["Color"])
    else:
        em.inputs["Color"].default_value = _lin(w.get("shallow") or (255, 90, 20))
    L.new(em.outputs[0], out.inputs["Surface"])
    mat["oblivion_water"] = "lava"
    return mat


def _water_material(w, data_folder):
    """Вода: простий Principled — колір Shallow -> Deep за кутом, хвилі шумом
    з прокруткою; без прозорості й без зміни IOR. Один матеріал на всю воду."""
    if _is_lava(w):
        return _lava_material(w, data_folder)
    mat = bpy.data.materials.get(WATER_MAT)
    if mat is not None:
        return mat
    w = w or {}
    mat = bpy.data.materials.new(WATER_MAT)
    mat.use_nodes = True
    N, L = mat.node_tree.nodes, mat.node_tree.links
    b = N.get("Principled BSDF")
    b.inputs["Roughness"].default_value = 0.05
    lw = N.new("ShaderNodeLayerWeight"); lw.location = (-500, 300)
    lw.inputs["Blend"].default_value = 0.5
    mx = N.new("ShaderNodeMix"); mx.data_type = "RGBA"; mx.location = (-250, 300)
    L.new(lw.outputs["Facing"], mx.inputs["Factor"])
    mx.inputs[6].default_value = _lin(w.get("shallow") or (30, 60, 70))
    mx.inputs[7].default_value = _lin(w.get("deep") or (5, 20, 30))
    L.new(mx.outputs[2], b.inputs["Base Color"])
    noise = N.new("ShaderNodeTexNoise"); noise.location = (-500, -250)
    noise.inputs["Scale"].default_value = 6.0 * max(0.25, float(w.get("wave_frequency") or 1.0))
    noise.inputs["Detail"].default_value = 6.0
    L.new(_scroll_mapping(N, L, w, -750, -250), noise.inputs["Vector"])
    bump = N.new("ShaderNodeBump"); bump.location = (-250, -250)
    bump.inputs["Strength"].default_value = min(1.0, 0.1 + 0.3 * float(w.get("wave_amplitude") or 0.5))
    L.new(noise.outputs["Fac"], bump.inputs["Height"])
    L.new(bump.outputs["Normal"], b.inputs["Normal"])
    mat["oblivion_water"] = "water"
    return mat


def _water_plane(name, x0, y0, size, z, w=None, data_folder=""):
    me = bpy.data.meshes.new(name)
    me.from_pydata([(x0, y0, z), (x0 + size, y0, z), (x0 + size, y0 + size, z), (x0, y0 + size, z)], [],
                   [(0, 1, 2, 3)])
    mat = _water_material(w, data_folder)
    me.materials.append(mat)
    obj = bpy.data.objects.new(name, me)
    obj["oblivion_water"] = True
    return obj


# Побудова

def build_location(db, cell_key, data_folder, radius=0, rot_order="ZYX_NEG", objects=True,
                   land=True, lights=True, trees=True, actors=True, water=True,
                   skip_disabled=True, tiling=6.0, light_k=3.0, warnings=None):
    from . import prefs
    warnings = warnings if warnings is not None else []
    cells = db.get("cells", {})
    c = cells[cell_key]
    title = c.get("name") or c.get("edid") or cell_key
    cache = {}

    if c.get("interior"):
        keys = [cell_key]
        origin = Vector((0, 0, 0))
        world = None
    else:
        world = c.get("world")
        grid = world_grid(db, world)
        cx, cy = c["grid"]
        keys = [grid[(x, y)] for x in range(cx - radius, cx + radius + 1)
                for y in range(cy - radius, cy + radius + 1) if (x, y) in grid]
        origin = Vector(((cx + 0.5) * CELL, (cy + 0.5) * CELL, 0.0))

    col = bpy.data.collections.new(f"Location {title}"[:60])
    locations_collection().children.link(col)
    k = prefs.get_import_scale()
    root = bpy.data.objects.new(f"OBL {title}", None)
    root.empty_display_type = "ARROWS"
    root.scale = (k, k, k)
    root["oblivion_location"] = cell_key
    root["oblivion_origin"] = list(origin)
    col.objects.link(root)
    lib = Library(data_folder, warnings)

    # посилання (комірки + постійні посилання світу, що потрапляють у них)
    refs = {}
    for ck in keys:
        r, _l = _read_cell(db, ck, cache)
        refs.update(r)
    if world:
        pkey = (db.get("worlds", {}).get(world) or {}).get("persistent")
        if pkey and pkey in cells:
            pr, _l = _read_cell(db, pkey, cache)
            wanted = {tuple(cells[ck]["grid"]) for ck in keys}
            for rk, r in pr.items():
                g = (math.floor(r["pos"][0] / CELL), math.floor(r["pos"][1] / CELL))
                if g in wanted:
                    refs[rk] = r

    def link(obj, parent=root):
        col.objects.link(obj)
        obj.parent = parent
        return obj

    bases = db.get("bases", {})
    n_inst = 0
    for rk, r in refs.items():
        if skip_disabled and r.get("disabled"):
            continue
        base = bases.get(r.get("base"))
        mw = ref_matrix(r, origin, rot_order)
        kind = r.get("kind")
        name = (r.get("edid") or (base or {}).get("edid") or rk)[:50]
        if kind in ("ACHR", "ACRE"):
            if actors:
                who = db.get("npcs", {}).get(r.get("base")) or db.get("creatures", {}).get(r.get("base")) or {}
                e = bpy.data.objects.new(f"{who.get('edid', name)}", None)
                e.empty_display_type = "SINGLE_ARROW"
                e.empty_display_size = 64
                e["oblivion_actor"] = r.get("base")
                e.matrix_basis = mw
                link(e)
            continue
        model, t = None, None
        if base is not None:
            t = base.get("type")
            model = base.get("model") or None
        else:
            for table in ("weapons", "ammo"):
                rec = db.get(table, {}).get(r.get("base"))
                if rec:
                    model = rec.get("model")
            for table in ("armor", "clothing"):
                rec = db.get(table, {}).get(r.get("base"))
                if rec:
                    model = (rec.get("worlds") or [None, None])[0] or rec.get("male")
        if t == "LIGH" and lights and base.get("light"):
            lo = bpy.data.objects.new(name, _light(name, base["light"], 1.0, light_k * k * k))
            lo.matrix_basis = mw
            lo.data.energy = light_k * (float(base["light"].get("radius") or 256) * k) ** 2
            if hasattr(lo.data, "cutoff_distance"):
                lo.data.cutoff_distance = float(base["light"].get("radius") or 256) * k
            link(lo)
        if t == "TREE":
            if trees:
                tc = lib.tree(base)
                inst = bpy.data.objects.new(name, None)
                inst.instance_type, inst.instance_collection = "COLLECTION", tc
                inst.matrix_basis = mw
                link(inst)
                n_inst += 1
            continue
        if not objects or not model:
            continue
        mc = lib.model(model)
        if mc is None:
            continue
        inst = bpy.data.objects.new(name, None)
        inst.instance_type, inst.instance_collection = "COLLECTION", mc
        inst.empty_display_size = 16
        inst.matrix_basis = mw
        inst["oblivion_ref"] = rk
        link(inst)
        n_inst += 1

    # рельєф і вода
    if world:
        wdata = db.get("worlds", {}).get(world) or {}
        if land and not any("parent" in w for w in db.get("worlds", {}).values()):
            warnings.append("Game table is from an older addon version: press Rebuild Table, "
                            "otherwise city worlds (BravilWorld…) use their own unfinished terrain")
        for ck in keys:
            cc = cells[ck]
            _r, ld = _read_cell(db, ck, cache)
            if land:
                ld = _land_or_parent(db, world, cc["grid"], ld, cache)
            if land and ld:
                lo = build_land(f"Land {cc['grid'][0]},{cc['grid'][1]}", ld, cc["grid"], origin,
                                db.get("ltex", {}), data_folder, tiling, warnings)
                if lo:
                    link(lo)
            if water and cc.get("has_water"):
                wz = cc.get("water", wdata.get("water_height", 0.0))
                if wz is not None and abs(wz) < 1e6:
                    link(_water_plane(f"Water {cc['grid'][0]},{cc['grid'][1]}",
                                      cc["grid"][0] * CELL - origin.x, cc["grid"][1] * CELL - origin.y, CELL,
                                      wz - origin.z, water_type(db, ck, world), data_folder))
    else:
        if water and c.get("has_water") and c.get("water") is not None and abs(c["water"]) < 1e6:
            link(_water_plane("Water", -8 * CELL, -8 * CELL, 16 * CELL, c["water"],
                              water_type(db, cell_key, None), data_folder))
        li = c.get("light")
        if li and lights:
            w = bpy.data.worlds.new(f"OBL {title}")
            w.use_nodes = True
            w.node_tree.nodes["Background"].inputs[0].default_value = \
                tuple(_srgb(v) for v in li["ambient"]) + (1.0,)
            bpy.context.scene.world = w
            sun = bpy.data.lights.new(f"{title} directional", "SUN")
            sun.color = tuple(_srgb(v) for v in li["directional"])
            sun.energy = 1.0
            so = bpy.data.objects.new(sun.name, sun)
            rx, rz = (math.radians(a) for a in li.get("rot", [0, 0]))
            so.rotation_euler = (rx, 0.0, rz)
            link(so)
    return {"root": root, "collection": col, "instances": n_inst, "cells": len(keys),
            "models": sum(1 for v in lib.cols.values() if v), "warnings": warnings}


# Оператор

_ITEMS = []


def _items(self, context):
    global _ITEMS
    from . import npc
    db = npc.get_db()
    if db and not _ITEMS:
        _ITEMS = cell_items(db)
    return _ITEMS or [("NONE", "No cells in the table (rebuild the table in the addon preferences)", "")]


def reset_items():
    global _ITEMS
    _ITEMS = []


class OBLIVION_OT_import_location(bpy.types.Operator):
    """Import an interior cell, or an exterior cell and its neighbours, from the game data"""
    bl_idname = "oblivion.import_location"
    bl_label = "Import Location"
    bl_options = {"REGISTER", "UNDO"}
    bl_property = "cell"
    cell: bpy.props.EnumProperty(name="Cell", items=_items)  # type: ignore

    def invoke(self, context, event):
        from . import npc
        db = npc.get_db()
        if not db or not db.get("cells"):
            self.report({"ERROR"}, "The game table has no cells: rebuild it in the addon preferences")
            return {"CANCELLED"}
        context.window_manager.invoke_search_popup(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        from . import npc, prefs
        db = npc.get_db()
        sc = context.scene
        if not db or self.cell not in db.get("cells", {}):
            self.report({"ERROR"}, "Unknown cell")
            return {"CANCELLED"}
        data = prefs.get_data_folder()
        if not data:
            self.report({"ERROR"}, "Set the Assets folder in the addon preferences")
            return {"CANCELLED"}
        try:
            res = build_location(
                db, self.cell, data, radius=sc.oblivion_loc_radius, rot_order=sc.oblivion_loc_rot,
                objects=sc.oblivion_loc_objects, land=sc.oblivion_loc_land, lights=sc.oblivion_loc_lights,
                trees=sc.oblivion_loc_trees, actors=sc.oblivion_loc_actors, water=sc.oblivion_loc_water,
                skip_disabled=sc.oblivion_loc_skip_disabled, tiling=sc.oblivion_loc_tiling)
        except Exception as e:
            logger.exception("Location import failed")
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        for w in res["warnings"][:20]:
            self.report({"WARNING"}, w)
        self.report({"INFO"}, f"{res['cells']} cell(s), {res['instances']} objects, {res['models']} models")
        return {"FINISHED"}


def register_props():
    S = bpy.types.Scene
    P = bpy.props
    S.oblivion_loc_radius = P.IntProperty(name="Radius", default=0, min=0, max=6,
                                          description="Exterior: neighbouring cells on each side (1 = 3x3)")
    S.oblivion_loc_rot = P.EnumProperty(name="Rotation", items=ROT_ORDERS, default="ZYX_NEG",
                                        description="How REFR rotations are applied (switch if tilted objects look wrong)")
    S.oblivion_loc_objects = P.BoolProperty(name="Objects", default=True)
    S.oblivion_loc_land = P.BoolProperty(name="Terrain", default=True)
    S.oblivion_loc_lights = P.BoolProperty(name="Lights", default=True)
    S.oblivion_loc_trees = P.BoolProperty(name="Trees", default=True)
    S.oblivion_loc_actors = P.BoolProperty(name="Actor markers", default=True)
    S.oblivion_loc_water = P.BoolProperty(name="Water", default=True)
    S.oblivion_loc_skip_disabled = P.BoolProperty(name="Skip initially disabled", default=True)
    S.oblivion_loc_tiling = P.FloatProperty(name="Land tiling", default=6.0, min=0.25, max=64.0,
                                            description="Land texture repeats per cell")


def unregister_props():
    for k in ("oblivion_loc_radius", "oblivion_loc_rot", "oblivion_loc_objects", "oblivion_loc_land",
              "oblivion_loc_lights", "oblivion_loc_trees", "oblivion_loc_actors", "oblivion_loc_water",
              "oblivion_loc_skip_disabled", "oblivion_loc_tiling"):
        if hasattr(bpy.types.Scene, k):
            delattr(bpy.types.Scene, k)


classes = (OBLIVION_OT_import_location,)
