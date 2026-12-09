"""
FaceGen у Blender: повзунки в Properties > Object Data, один ключ форми "FaceGen".

Хто зберігає значення
    Зібрана голова — її Empty-контролер; кожна частина посилається на нього
    через part["fg_controller"]. Окремо імпортована частина має свої значення.

Що робить повзунок (геометрія, наживо)
    D = сума(FGGS_i * egm.sym_i) + сума(FGGA_j * egm.asym_j)   (numpy)
    ключ "FaceGen" = Basis + D[:вершини_сітки]
    ключі модифікаторів .tri (кліпання / погляд / прижмурення) перебудовуються
    з цілей D[вершини_сітки:], тож повіки закриваються і на зміненому обличчі.
    Ключі виразів (морфи .tri) лишаються звичайними відносними ключами.

Текстура (.egt, на вимогу: "Update Face Texture")
    обличчя = базова текстура (sRGB) + сума(FGTS_i * egt_i) / 255; зсув 256x256
    масштабується до розміру бази, результат замінює Base у матеріалі.
"""

import os
import logging

import bpy

from .materials import game_alpha
import math

import numpy as np
from bpy.props import (FloatProperty, BoolProperty, CollectionProperty,
                       PointerProperty, StringProperty)

from . import facegen

logger = logging.getLogger(__name__)

N_SYM, N_ASYM, N_TEX = 50, 30, 50
FACEGEN_KEY = "FaceGen"
_suspend = False


# Групи властивостей

def _geo_changed(self, context):
    if _suspend:
        return
    owner = self.id_data
    update_geometry(owner)


def _tex_changed(self, context):
    if _suspend:
        return
    owner = self.id_data
    if owner.oblivion_facegen.live_texture:
        update_texture(owner)


class OblivionFGGeo(bpy.types.PropertyGroup):
    value: FloatProperty(name="Value", default=0.0, soft_min=-5.0, soft_max=5.0,
                         min=-20.0, max=20.0, update=_geo_changed)  # type: ignore


class OblivionFGTex(bpy.types.PropertyGroup):
    value: FloatProperty(name="Value", default=0.0, soft_min=-5.0, soft_max=5.0,
                         min=-20.0, max=20.0, update=_tex_changed)  # type: ignore


# іменовані повзунки з si.ctl

_KIND_COLL = {"GS": "sym", "GA": "asym", "TS": "tex"}


def find_ctl(owner):
    r"""facegen\si.ctl у теці ресурсів, інакше пошук угору від .egm будь-якої частини."""
    from . import prefs
    from .materials import resolve_ci
    p = prefs.get_ctl_path() if hasattr(prefs, "get_ctl_path") else ""
    if p and os.path.exists(p):
        return p
    data = prefs.get_data_folder()
    if data:
        hit = resolve_ci(data, os.path.join("facegen", "si.ctl"))
        if hit:
            return hit
    for t in targets_of(owner):
        cur = os.path.dirname(t.get("fg_egm") or t.get("fg_egt") or "")
        while cur and os.path.dirname(cur) != cur:
            hit = resolve_ci(cur, os.path.join("facegen", "si.ctl"))
            if hit:
                return hit
            cur = os.path.dirname(cur)
    return None


def face_age(owner):
    """(вік за формою, вік за текстурою) з моделей віку si.ctl, або (None, None)."""
    path = find_ctl(owner)
    if not path:
        return None, None
    ctl = facegen.read_ctl(path)
    gs, _ga, ts = values(owner)
    return ctl.age(gs, ts)


def auto_detail(owner):
    """Вибирає вікову маску й нормаль (headhuman{m|f}{NN}) так, як гра:
    вік за формою з si.ctl, округлений униз, і найближча молодша наявна маска."""
    variants = detail_variants(owner)
    if not variants:
        return None
    age_gs, age_ts = face_age(owner)
    age = age_gs if age_gs is not None else age_ts
    if age is None:
        return None
    owner["fg_age"] = round(age, 1)
    sex = "f" if owner.get("oblivion_female") else "m"
    have = {t for t, _p in variants}
    # Як Oblivion.exe (0x551a00): вік = floor(вік FaceGen); спершу точний файл
    # headhuman{M|F}{вік}.dds, інакше вік до десятків униз і далі -10, доки не знайдеться.
    a = int(math.floor(age))
    tag = None
    if 0 <= a <= 100:
        if f"{sex}{a}" in have:
            tag = f"{sex}{a}"
        else:
            d = (a // 10) * 10
            while d >= 0 and tag is None:
                if f"{sex}{d}" in have:
                    tag = f"{sex}{d}"
                d -= 10
    owner.oblivion_facegen.detail_set = tag or "DEFAULT"
    return tag


def _named_ctl(item):
    path = item.id_data.oblivion_facegen.ctl_path
    if not path or not os.path.exists(path):
        return None
    return facegen.read_ctl(path).controls[item.kind][item.index][1]


def _named_get(self):
    c = _named_ctl(self)
    if c is None:
        return 0.0
    coll = getattr(self.id_data.oblivion_facegen, _KIND_COLL[self.kind])
    x = np.array([i.value for i in coll], np.float32)
    return float(c[:len(x)] @ x[:len(c)])


def _named_set(self, v):
    global _suspend
    c = _named_ctl(self)
    if c is None:
        return
    owner = self.id_data
    coll = getattr(owner.oblivion_facegen, _KIND_COLL[self.kind])
    x = np.array([i.value for i in coll], np.float32)
    n = min(len(x), len(c))
    cur = float(c[:n] @ x[:n])
    norm = float(c[:n] @ c[:n]) or 1.0
    x[:n] += (v - cur) * c[:n] / norm
    _suspend = True
    try:
        for i, item in enumerate(coll):
            item.value = float(x[i])
    finally:
        _suspend = False
    if self.kind == "TS":
        if owner.oblivion_facegen.live_texture:
            update_texture(owner)
    else:
        update_geometry(owner)


class OblivionFGNamed(bpy.types.PropertyGroup):
    kind: StringProperty()  # type: ignore
    index: bpy.props.IntProperty()  # type: ignore
    label: StringProperty()  # type: ignore
    value: FloatProperty(name="Value", get=_named_get, set=_named_set,
                         soft_min=-10.0, soft_max=10.0)  # type: ignore


def ensure_named(owner):
    """Заповнює список іменованих повзунків з si.ctl (один раз). True, якщо є."""
    fg = owner.oblivion_facegen
    if fg.named and fg.ctl_path and os.path.exists(fg.ctl_path):
        return True
    path = find_ctl(owner)
    if not path:
        return False
    fg.ctl_path = path
    fg.named.clear()
    for kind in ("GS", "GA", "TS"):
        for i, (label, _c) in enumerate(facegen.read_ctl(path).controls[kind]):
            it = fg.named.add()
            it.kind, it.index, it.label = kind, i, label
    return True


# нормалі віку / статі (headhuman{m|f}{NN}_n.dds)

def _head_base_texture(owner):
    for t in targets_of(owner):
        if t.get("oblivion_face_part") == "head" or t.get("fg_egt"):
            img = None
            name = t.get("fg_base_image")
            if name and name in bpy.data.images:
                img = bpy.data.images[name]          # оригінал до запікання FaceGen
            else:
                node = _base_node(t)
                img = node.image if node is not None else None
            if img is not None and (img.filepath_raw or img.filepath):
                return t, bpy.path.abspath(img.filepath_raw or img.filepath)
    return None, None


def detail_variants(owner):
    """[(тег, шлях)], напр. ('m30', '.../headhumanm30_n.dds'), відсортовано."""
    import re
    _t, base = _head_base_texture(owner)
    if not base:
        return []
    d, n = os.path.split(base)
    stem = os.path.splitext(n)[0].lower()
    if stem.endswith("_facegen"):
        return []
    out = []
    try:
        for f in os.listdir(d):
            m = re.fullmatch(re.escape(stem) + r"([mf])(\d+)_n\.dds", f.lower())
            if m:
                out.append((m.group(1) + m.group(2), os.path.join(d, f)))
    except OSError:
        pass
    return sorted(out, key=lambda x: (x[0][0], int(x[0][1:])))


def detail_color_path(owner, base_path):
    """Карта деталей віку для кольору: headhuman{m|f}{NN}.dds поруч з базою
    (те саме NN, що й у вибраної нормалі). '' — якщо віку не вибрано / файлу немає."""
    tag = owner.oblivion_facegen.detail_set if owner is not None else "DEFAULT"
    if not base_path or not tag or tag == "DEFAULT":
        return ""
    d, n = os.path.split(base_path)
    want = (os.path.splitext(n)[0] + tag + ".dds").lower()
    try:
        for f in os.listdir(d):
            if f.lower() == want:
                return os.path.join(d, f)
    except OSError:
        pass
    return ""


def _load_rgb(path, w, h):
    """RGB зображення як масив (h, w, 3), рядки знизу вгору (як pixels у Blender)."""
    img = game_alpha(bpy.data.images.load(path, check_existing=True))
    iw, ih = img.size
    if iw == 0:
        return None
    px = np.empty(iw * ih * 4, np.float32)
    img.pixels.foreach_get(px)
    return _resize_bilinear(px.reshape(ih, iw, 4), h, w)[..., :3]


_DETAIL_ITEMS = []


def _detail_items(self, context):
    global _DETAIL_ITEMS
    owner = self.id_data
    items = [("DEFAULT", "Default (_n)", "Race normal map")]
    for tag, _p in detail_variants(owner):
        sex = "Male" if tag[0] == "m" else "Female"
        items.append((tag, f"{sex} {tag[1:]}", f"{tag}_n normal map"))
    _DETAIL_ITEMS = items
    return items


def _detail_changed(self, context):
    owner = self.id_data
    t, base = _head_base_texture(owner)
    if t is None:
        return
    path = None
    if self.detail_set != "DEFAULT":
        path = dict(detail_variants(owner)).get(self.detail_set)
    else:
        from .materials import find_sibling
        path = find_sibling(base, "_n")
    if not path:
        return
    mat = t.active_material
    for n in mat.node_tree.nodes:
        if n.bl_idname == "ShaderNodeTexImage" and n.label == "Normal (_n)":
            img = game_alpha(bpy.data.images.load(path, check_existing=True))
            img.colorspace_settings.name = "Non-Color"
            n.image = img
    # той самий вік і для кольору (headhuman{m|f}{NN}.dds) — перезапікаємо
    if owner.oblivion_facegen.enabled:
        try:
            update_texture(owner)
        except Exception:
            logger.exception("FaceGen texture update failed")


class OBLIVION_OT_fg_auto_detail(bpy.types.Operator):
    """Choose the age normal map from the face's age (si.ctl age model)"""
    bl_idname = "oblivion.fg_auto_detail"
    bl_label = "Age Map from Face"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        from .panel import get_face
        owner = get_face(context) or owner_of(context.object)
        tag = auto_detail(owner) if owner else None
        if not tag:
            self.report({"WARNING"}, "No age maps or no si.ctl age model")
            return {"CANCELLED"}
        self.report({"INFO"}, f"Age ≈ {owner['fg_age']:.0f} → {tag}")
        return {"FINISHED"}


class OblivionFaceGen(bpy.types.PropertyGroup):
    enabled: BoolProperty(default=False)  # type: ignore
    sym: CollectionProperty(type=OblivionFGGeo)  # type: ignore
    asym: CollectionProperty(type=OblivionFGGeo)  # type: ignore
    tex: CollectionProperty(type=OblivionFGTex)  # type: ignore
    live_texture: BoolProperty(
        name="Live texture", default=False,
        description="Regenerate the face texture on every texture slider change (slower)")  # type: ignore
    show_sym: BoolProperty(name="Symmetric shape", default=False)  # type: ignore
    show_asym: BoolProperty(name="Asymmetric shape", default=False)  # type: ignore
    show_tex: BoolProperty(name="Texture", default=False)  # type: ignore
    source: StringProperty(name="Source", default="")  # type: ignore
    named: CollectionProperty(type=OblivionFGNamed)  # type: ignore
    ctl_path: StringProperty(default="")  # type: ignore
    show_named_gs: BoolProperty(name="Shape", default=True)  # type: ignore
    show_named_ga: BoolProperty(name="Asymmetry", default=False)  # type: ignore
    show_named_ts: BoolProperty(name="Colour", default=False)  # type: ignore
    show_raw: BoolProperty(name="Raw coefficients", default=False)  # type: ignore
    filter: StringProperty(name="Filter", default="", options={"TEXTEDIT_UPDATE"})  # type: ignore
    detail_set: bpy.props.EnumProperty(
        name="Age / sex normal map", items=_detail_items, update=_detail_changed,
        description="headhuman{m|f}{age}_n.dds variants found next to the head texture")  # type: ignore


def ensure_enabled(owner):
    fg = owner.oblivion_facegen
    for coll, n in ((fg.sym, N_SYM), (fg.asym, N_ASYM), (fg.tex, N_TEX)):
        while len(coll) < n:
            coll.add()
    fg.enabled = True
    try:
        if not fg.named:
            ensure_named(owner)
    except Exception:
        logger.exception("si.ctl load failed")
    return fg


# Власник значень

def owner_of(obj):
    if obj is None:
        return None
    name = obj.get("fg_controller")
    if name and name in bpy.data.objects:
        return bpy.data.objects[name]
    o = obj
    while o is not None:
        if "oblivion_face" in o:
            return o
        o = o.parent
    return obj if (obj.get("fg_egm") or obj.get("fg_egt")) else None


def targets_of(owner):
    out = []
    for o in bpy.data.objects:
        if o.type != "MESH" or not (o.get("fg_egm") or o.get("fg_egt")):
            continue
        if o == owner or o.get("fg_controller") == owner.name:
            out.append(o)
    return out


def values(owner):
    fg = owner.oblivion_facegen
    return ([c.value for c in fg.sym], [c.value for c in fg.asym], [c.value for c in fg.tex])


def set_values(owner, sym=None, asym=None, tex=None, source=""):
    global _suspend
    fg = ensure_enabled(owner)
    _suspend = True
    try:
        for coll, vals in ((fg.sym, sym), (fg.asym, asym), (fg.tex, tex)):
            if vals is None:
                continue
            for i, item in enumerate(coll):
                item.value = float(vals[i]) if i < len(vals) else 0.0
        if source:
            fg.source = source
    finally:
        _suspend = False
    update_geometry(owner)
    if tex is not None:
        update_texture(owner)


# Підключення файлів FaceGen до сітки

def _sibling(path, ext):
    from .materials import resolve_ci
    d, n = os.path.split(path)
    return resolve_ci(d, os.path.splitext(n)[0] + ext)


def attach(obj, nif_path, owner=None, rotation=None, warnings=None, use_tri=True, use_egm=True):
    """Підключає сусідні .tri / .egm / .egt файлу `nif_path` до `obj`.

    rotation: 3x3 (mathutils) для зсувів, коли сітку запечено в інший простір
    (голова зі скіном на скелеті). Повертає список підключеного.
    """
    from . import head
    done = []
    nv = len(obj.data.vertices)
    tri_path, egm_path, egt_path = (_sibling(nif_path, e) for e in (".tri", ".egm", ".egt"))
    if not use_tri:
        tri_path = None
    if not use_egm:
        egm_path = egt_path = None
    tri = None
    if tri_path:
        tri = facegen.read_tri(tri_path)
        if len(tri.vertices) == nv:
            obj["fg_tri"] = tri_path
            head.apply_tri(obj, tri, [rotation.to_4x4()] * nv if rotation is not None else None, warnings)
            done.append("tri")
        else:
            tri = None
            if warnings is not None:
                warnings.append(f"'{obj.name}': {os.path.basename(tri_path)} has another vertex count — skipped")
    if egm_path:
        egm = facegen.read_egm(egm_path)
        n_mod = sum(len(i) for _n, i, _p in tri.modifiers) if tri else 0
        if egm.num_vertices in (nv, nv + n_mod):
            obj["fg_egm"] = egm_path
            done.append("egm")
        elif warnings is not None:
            warnings.append(f"'{obj.name}': {os.path.basename(egm_path)} has {egm.num_vertices} vertices "
                            f"(mesh {nv}, +{n_mod} tri targets) — skipped")
    if egt_path:
        obj["fg_egt"] = egt_path
        done.append("egt")
    if not done:
        return done
    if rotation is not None:
        obj["fg_rot"] = [v for row in rotation for v in row]
    if owner is not None and owner != obj:
        obj["fg_controller"] = owner.name
    own = owner or obj
    ensure_enabled(own)
    if "egm" in done:
        _ensure_key(obj)
    return done


def _ensure_key(obj):
    from .head import _ensure_basis
    _ensure_basis(obj)
    kbs = obj.data.shape_keys.key_blocks
    kb = kbs.get(FACEGEN_KEY) or obj.shape_key_add(name=FACEGEN_KEY, from_mix=False)
    kb.value = 1.0
    kb.slider_min, kb.slider_max = 0.0, 1.0
    return kb


def _rot(obj):
    r = obj.get("fg_rot")
    if r is None or len(r) != 9:
        return None
    return np.array(r, dtype=np.float32).reshape(3, 3)


# Оновлення геометрії

def update_geometry(owner):
    if owner is None or not owner.oblivion_facegen.enabled:
        return
    sym, asym, _tex = values(owner)
    for obj in targets_of(owner):
        try:
            _update_mesh(obj, sym, asym)
        except Exception:
            logger.exception("FaceGen update failed for %s", obj.name)


def _update_mesh(obj, sym, asym):
    egm_path = obj.get("fg_egm")
    if not egm_path or not os.path.exists(egm_path):
        return
    egm = facegen.read_egm(egm_path)
    mesh = obj.data
    nv = len(mesh.vertices)
    D = egm.delta(sym, asym)            # простір голови, усі вершини egm
    R = _rot(obj)
    Dm = D[:nv] @ R.T if R is not None else D[:nv]
    kb_fg = _ensure_key(obj)
    kbs = mesh.shape_keys.key_blocks
    basis = np.empty(nv * 3, np.float32)
    kbs[0].data.foreach_get("co", basis)
    basis = basis.reshape(nv, 3)
    kb_fg.data.foreach_set("co", (basis + Dm).ravel())

    # модифікатори .tri (кліпання/погляд/прижмурення) йдуть за зміненим обличчям:
    #   зсув = (ціль + D[ціль]) - (вершина + D[вершина])
    tri_path = obj.get("fg_tri")
    if tri_path and egm.num_vertices > nv and os.path.exists(tri_path):
        tri = facegen.read_tri(tri_path)
        base = np.asarray(tri.vertices, np.float32)
        off = nv
        for name, idx, pos in tri.modifiers:
            n = len(idx)
            kb = kbs.get(name)
            if kb is not None and off + n <= egm.num_vertices:
                idx_a = np.asarray(idx, np.int64)
                delta = (np.asarray(pos, np.float32) + D[off:off + n]) - (base[idx_a] + D[idx_a])
                if R is not None:
                    delta = delta @ R.T
                co = basis.copy()
                co[idx_a] += delta
                kb.data.foreach_set("co", co.ravel())
            off += n
    mesh.update()


# Оновлення текстури

def _base_node(obj):
    mat = obj.active_material
    if mat is None or not mat.use_nodes:
        return None
    for n in mat.node_tree.nodes:
        if n.bl_idname == "ShaderNodeTexImage" and n.label == "Base":
            return n
    return None


def _resize_bilinear(img, h, w):
    H, W, C = img.shape
    if (H, W) == (h, w):
        return img
    ys = np.linspace(0, H - 1, h)
    xs = np.linspace(0, W - 1, w)
    y0 = np.floor(ys).astype(int); y1 = np.minimum(y0 + 1, H - 1); fy = (ys - y0)[:, None, None]
    x0 = np.floor(xs).astype(int); x1 = np.minimum(x0 + 1, W - 1); fx = (xs - x0)[None, :, None]
    a = img[y0][:, x0]; b = img[y0][:, x1]; c = img[y1][:, x0]; d = img[y1][:, x1]
    return (a * (1 - fx) + b * fx) * (1 - fy) + (c * (1 - fx) + d * fx) * fy


def _skin_no_specular(obj):
    """У шейдері шкіри обличчя відблиску немає (альфа _n не читається)."""
    mat = obj.active_material
    if mat is None or not mat.use_nodes:
        return
    for n in mat.node_tree.nodes:
        if n.bl_idname == "ShaderNodeBsdfPrincipled":
            sock = n.inputs.get("Specular IOR Level") or n.inputs.get("Specular")
            if sock is not None:
                for l in list(sock.links):
                    mat.node_tree.links.remove(l)
                sock.default_value = 0.0


def update_texture(owner):
    if owner is None or not owner.oblivion_facegen.enabled:
        return []
    _s, _a, tex = values(owner)
    made = []
    for obj in targets_of(owner):
        egt_path = obj.get("fg_egt")
        if not egt_path or not os.path.exists(egt_path):
            continue
        node = _base_node(obj)
        egt = facegen.read_egt(egt_path)
        delta = egt.game_map(tex)                           # як Oblivion.exe; рядки знизу вгору, як у Blender
        base_img = None
        base_name = obj.get("fg_base_image")
        if base_name and base_name in bpy.data.images:
            base_img = bpy.data.images[base_name]
        elif node is not None and node.image is not None:
            base_img = node.image
            obj["fg_base_image"] = base_img.name
        if base_img is not None and base_img.size[0] > 0:
            bw, bh = base_img.size
            px = np.empty(bw * bh * 4, np.float32)
            base_img.pixels.foreach_get(px)
            px = px.reshape(bh, bw, 4)
            # стандартні бази 128x128, а .egt 256x256: працюємо в більшому розмірі
            h, w = max(bh, egt.rows), max(bw, egt.cols)
            px = _resize_bilinear(px, h, w)
        else:
            w = h = egt.rows
            px = np.full((h, w, 4), 0.5, np.float32)
            px[..., 3] = 1.0
        d = _resize_bilinear(delta, h, w)
        out = px.copy()
        # FaceGenMap0 — як у Oblivion.exe (facegen.EgtFile.game_map: 30 мод, ціла
        # арифметика, байт навколо 0.5). Шейдер шкіри гри (SKIN2000-2003.pso):
        #   колір = (BaseMap + 2*(FaceGenMap0 - 0.5)) * FaceGenMap1 * 4
        # FaceGenMap0 — зсуви .egt навколо 0.5, FaceGenMap1 — карта деталей віку
        # headhuman{m|f}{NN}.dds (0.25 = без змін).
        col = px[..., :3] + d
        det_path = detail_color_path(owner, bpy.path.abspath(base_img.filepath_raw or base_img.filepath)
                                     if base_img is not None else "")
        det = _load_rgb(det_path, h, w) if det_path else None
        if det is not None:
            col = col * det * 4.0
        out[..., :3] = np.clip(col, 0.0, 1.0)
        obj["fg_detail_color"] = os.path.basename(det_path) if det is not None else ""
        _skin_no_specular(obj)
        name = f"{obj.name}_FaceGen"
        img = bpy.data.images.get(name)
        if img is None or tuple(img.size) != (w, h):
            if img is not None:
                bpy.data.images.remove(img)
            img = bpy.data.images.new(name, w, h, alpha=True)
        game_alpha(img)
        img.pixels.foreach_set(out.astype(np.float32).ravel())
        img.update()
        img.pack()
        if node is None:
            node = _ensure_base_node(obj, img)
        else:
            node.image = img
        made.append(img)
    return made


def _ensure_base_node(obj, img):
    """Матеріал без базової текстури (текстуру не знайдено): додаємо її."""
    mat = obj.active_material
    if mat is None:
        mat = bpy.data.materials.new(obj.name)
        mat.use_nodes = True
        obj.data.materials.append(mat)
    nt = mat.node_tree
    bsdf = next((n for n in nt.nodes if n.bl_idname == "ShaderNodeBsdfPrincipled"), None)
    node = nt.nodes.new("ShaderNodeTexImage")
    node.label = "Base"
    node.image = img
    node.location = (-700, 250)
    if bsdf is not None:
        nt.links.new(node.outputs["Color"], bsdf.inputs["Base Color"])
    return node


# Інтерфейс

class OBLIVION_OT_fg_reset(bpy.types.Operator):
    """Reset FaceGen values to 0 (neutral face)"""
    bl_idname = "oblivion.fg_reset"
    bl_label = "Reset FaceGen"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        owner = owner_of(context.object)
        if owner is None:
            return {"CANCELLED"}
        set_values(owner, [0] * N_SYM, [0] * N_ASYM, [0] * N_TEX, source="")
        return {"FINISHED"}


class OBLIVION_OT_fg_paste(bpy.types.Operator):
    """Paste FaceGen numbers: 50 FGGS, then 30 FGGA, then 50 FGTS (spaces/commas)"""
    bl_idname = "oblivion.fg_paste"
    bl_label = "Paste FaceGen Values"
    bl_options = {"REGISTER", "UNDO"}
    text: StringProperty(name="Values")  # type: ignore

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=520)

    def execute(self, context):
        import re
        owner = owner_of(context.object)
        if owner is None:
            return {"CANCELLED"}
        try:
            v = [float(x) for x in re.split(r"[\s,;]+", self.text.strip()) if x]
        except ValueError as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        set_values(owner, v[:50], v[50:80], v[80:130] if len(v) > 80 else None, source="pasted")
        return {"FINISHED"}


class OBLIVION_OT_fg_from_save(bpy.types.Operator):
    """Load the player's face (FaceGen shape + texture values) from an Oblivion save"""
    bl_idname = "oblivion.fg_from_save"
    bl_label = "Load Player Face from Save"
    bl_options = {"REGISTER", "UNDO"}
    filepath: StringProperty(subtype="FILE_PATH")  # type: ignore
    filter_glob: StringProperty(default="*.ess", options={"HIDDEN"})  # type: ignore

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        owner = owner_of(context.object)
        if owner is None:
            self.report({"ERROR"}, "Select a head (or a part with FaceGen data)")
            return {"CANCELLED"}
        try:
            f = facegen.read_save_face(self.filepath)
        except Exception as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        set_values(owner, f["fggs"], f["fgga"], f["fgts"], source=f"save: {f['name']}")
        self.report({"INFO"}, f"Face of '{f['name']}' (race {f['race']})")
        return {"FINISHED"}


class OBLIVION_OT_fg_texture(bpy.types.Operator):
    """Generate the FaceGen face texture (.egt) from the texture sliders"""
    bl_idname = "oblivion.fg_texture"
    bl_label = "Update Face Texture"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        made = update_texture(owner_of(context.object))
        if not made:
            self.report({"WARNING"}, "No part with a .egt file")
            return {"CANCELLED"}
        self.report({"INFO"}, f"Generated {len(made)} texture(s)")
        return {"FINISHED"}


class DATA_PT_oblivion_facegen(bpy.types.Panel):
    bl_label = "Oblivion FaceGen"
    bl_space_type = "PROPERTIES"
    bl_region_type = "WINDOW"
    bl_context = "data"

    @classmethod
    def poll(cls, context):
        o = owner_of(context.object)
        return o is not None and o.oblivion_facegen.enabled

    def draw(self, context):
        layout = self.layout
        owner = owner_of(context.object)
        fg = owner.oblivion_facegen
        if owner != context.object:
            layout.label(text=f"Shared by head '{owner.name}'", icon="LINKED")
        if fg.source:
            layout.label(text=fg.source, icon="INFO")
        row = layout.row(align=True)
        row.operator("oblivion.fg_from_save", icon="FILE")
        row.operator("oblivion.fg_paste", text="", icon="PASTEDOWN")
        row.operator("oblivion.fg_reset", text="", icon="LOOP_BACK")
        row = layout.row(align=True)
        row.operator("oblivion.fg_texture", icon="IMAGE_DATA")
        row.prop(fg, "live_texture", text="Live")
        if detail_variants(owner):
            row = layout.row(align=True)
            row.prop(fg, "detail_set")
            row.operator("oblivion.fg_auto_detail", text="", icon="TIME")
            if owner.get("fg_age") is not None:
                layout.label(text=f"Face age ≈ {owner['fg_age']:.0f}", icon="INFO")

        if ensure_named_safe(owner):
            layout.prop(fg, "filter", text="", icon="VIEWZOOM")
            flt = fg.filter.lower().strip()
            for kind, flag, title in (("GS", "show_named_gs", "Shape (si.ctl)"),
                                      ("GA", "show_named_ga", "Asymmetry (si.ctl)"),
                                      ("TS", "show_named_ts", "Colour (si.ctl)")):
                items = [it for it in fg.named if it.kind == kind and (not flt or flt in it.label.lower())]
                if not items:
                    continue
                box = layout.box()
                open_ = getattr(fg, flag) or bool(flt)
                box.prop(fg, flag, text=f"{title} — {len(items)}",
                         icon="TRIA_DOWN" if open_ else "TRIA_RIGHT", emboss=False)
                if open_:
                    col = box.column(align=True)
                    for it in items:
                        col.prop(it, "value", text=it.label, slider=False)
        else:
            layout.label(text="Put Data\\facegen\\si.ctl in place for named sliders", icon="INFO")

        box = layout.box()
        box.prop(fg, "show_raw", icon="TRIA_DOWN" if fg.show_raw else "TRIA_RIGHT", emboss=False)
        if fg.show_raw:
            for flag, coll, label in (("show_sym", fg.sym, "FGGS (50)"),
                                      ("show_asym", fg.asym, "FGGA (30)"),
                                      ("show_tex", fg.tex, "FGTS (50)")):
                sub = box.box()
                sub.prop(fg, flag, text=label, icon="TRIA_DOWN" if getattr(fg, flag) else "TRIA_RIGHT",
                         emboss=False)
                if getattr(fg, flag):
                    grid = sub.grid_flow(columns=2, align=True)
                    for i, item in enumerate(coll):
                        grid.prop(item, "value", text=f"{i:02d}")


def ensure_named_safe(owner):
    """Малювання не може змінювати дані: тут лише повідомляємо, чи доступно."""
    fg = owner.oblivion_facegen
    return bool(fg.named) and bool(fg.ctl_path) and os.path.exists(fg.ctl_path)


classes = (OblivionFGGeo, OblivionFGTex, OblivionFGNamed, OblivionFaceGen,
           OBLIVION_OT_fg_reset, OBLIVION_OT_fg_paste, OBLIVION_OT_fg_from_save,
           OBLIVION_OT_fg_texture, OBLIVION_OT_fg_auto_detail, DATA_PT_oblivion_facegen)


def register_props():
    bpy.types.Object.oblivion_facegen = PointerProperty(type=OblivionFaceGen)


def unregister_props():
    if hasattr(bpy.types.Object, "oblivion_facegen"):
        del bpy.types.Object.oblivion_facegen
