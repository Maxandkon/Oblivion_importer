r"""
Матеріали Blender з властивостей NIF Oblivion.

На кожній фігурі Oblivion зберігає набір властивостей:

    NiTexturingProperty   слоти base / glow / normal (+ домовленості рушія)
    NiMaterialProperty    diffuse, specular, emissive, glossiness, alpha
    NiAlphaProperty       змішування / тест альфи
    NiVertexColorProperty як кольори вершин впливають на освітлення

Як це лягає на Principled BSDF:

    Base Color = базова текстура x колір вершин (у режимі amb/diff); diffuse
                 гра для об'єктів не використовує
    Alpha      = альфа текстури x альфа матеріалу
    Normal     = '<base>_n.dds' (або явний слот нормалей)
    Specular   = альфа-канал карти нормалей (маска дзеркальності Oblivion —
                 це НЕ metalness, металу в Oblivion немає)
    Emission   = базова текстура x текстура світіння (маска) x колір emissive;
                 текстура світіння — слот glow або, як у рушії, '<base>_g.dds'.
                 Без неї ненульовий emissive підсвічує саму базову текстуру
                 (привиди, вогники):
                 Emission = Base Color x emissive.

Покадрові текстури (NiFlipController, напр. вогонь атронаха flame01..16)
стають послідовністю зображень Blender: один кадр текстури на кадр сцени.

Пошук текстур: шляхи NIF відносні до теки Data гри
("textures\weapons\jyggylag\Longsword.dds"). Шукаємо по черзі:
    1. теку ресурсів з налаштувань / діалогу імпорту,
    2. будь-яку батьківську теку .nif, де є 'textures',
    3. теку самого .nif.
Без урахування регістру (Bethesda вільно змішує регістр; це важливо на
Linux/macOS).
"""

import os
import logging
from functools import lru_cache
from typing import Optional, List

import bpy

from .nifmath import decode as _decode

logger = logging.getLogger(__name__)


# Пошук шляхів без урахування регістру

@lru_cache(maxsize=4096)
def _listdir_lower(directory: str):
    try:
        return {name.lower(): name for name in os.listdir(directory)}
    except OSError:
        return {}


def clear_caches():
    _listdir_lower.cache_clear()


def resolve_ci(root: str, rel: str) -> Optional[str]:
    """Поєднує root + rel, підбираючи кожну частину шляху без урахування регістру."""
    if not root:
        return None
    direct = os.path.join(root, rel)
    if os.path.exists(direct):
        return direct
    cur = root
    for part in rel.split(os.sep):
        if not part:
            continue
        hit = _listdir_lower(cur).get(part.lower())
        if hit is None:
            return None
        cur = os.path.join(cur, hit)
    return cur if os.path.exists(cur) else None


def _normalise_rel(nif_relative: str) -> List[str]:
    """Варіанти відносного шляху для перевірки, з роздільником ОС."""
    rel = nif_relative.replace("\\", "/").strip().lstrip("/")
    parts = [p for p in rel.split("/") if p and p != "."]
    if parts and parts[0].lower() == "data":
        parts = parts[1:]
    variants = [os.sep.join(parts)]
    if parts and parts[0].lower() != "textures":
        variants.append(os.sep.join(["textures"] + parts))
    return variants


def texture_roots(nif_filepath: str, data_folder: str = "") -> List[str]:
    """Теки, що слугують коренем Data для пошуку текстур, найкращі першими."""
    roots = []
    if data_folder:
        roots.append(data_folder)
        inner = resolve_ci(data_folder, "Data")
        if inner and os.path.isdir(inner):
            roots.append(inner)
    # Пошук угору від NIF теки, де є 'textures'
    cur = os.path.dirname(os.path.abspath(nif_filepath))
    while True:
        if "textures" in _listdir_lower(cur):
            roots.append(cur)
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    seen, out = set(), []
    for r in roots:
        k = os.path.normcase(os.path.abspath(r))
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def find_texture(nif_relative: str, nif_filepath: str, data_folder: str = "") -> Optional[str]:
    """Знаходить на диску текстуру, на яку посилається NIF (див. опис модуля)."""
    if not nif_relative:
        return None
    variants = _normalise_rel(nif_relative)
    for root in texture_roots(nif_filepath, data_folder):
        for rel in variants:
            hit = resolve_ci(root, rel)
            if hit:
                return hit
    # Залишки шляхів експорту (напр. вуха: 'facegen\\ears\\human\\EarsHuman.dds'):
    # шукаємо назву файлу в теці textures, що віддзеркалює теку meshes NIF
    # (meshes\\characters\\imperial -> textures\\characters\\imperial).
    name = os.path.basename(variants[0])
    nif_dir = os.path.dirname(os.path.abspath(nif_filepath))
    parts = nif_dir.replace("\\", "/").split("/")
    low = [x.lower() for x in parts]
    if "meshes" in low:
        i = len(low) - 1 - low[::-1].index("meshes")
        root = "/".join(parts[:i]) or "/"
        sub = os.sep.join(parts[i + 1:])
        for cand in (os.path.join("textures", sub, name), os.path.join("Textures", sub, name)):
            hit = resolve_ci(root, cand)
            if hit:
                return hit
    # Останній варіант: файл поруч із NIF
    return resolve_ci(nif_dir, name)


def find_sibling(base_texture_abs: str, suffix: str) -> Optional[str]:
    """'<base>_n.dds' / '<base>_g.dds' поруч зі знайденою базовою текстурою."""
    if not base_texture_abs:
        return None
    directory, name = os.path.split(base_texture_abs)
    stem, ext = os.path.splitext(name)
    return resolve_ci(directory, stem + suffix + (ext or ".dds"))


# Лишено для сумісності зі старими викликами
def find_normal_map(base_texture_abs: str) -> Optional[str]:
    return find_sibling(base_texture_abs, "_n")


# Дрібні помічники для вузлів

def _find_property(shape_block, class_name: str):
    for p in shape_block.properties:
        if p is not None and p.__class__.__name__ == class_name:
            return p
    return None


def game_alpha(img):
    """Альфа текстур гри — окремий канал (прозорість, маска), а не множник
    кольору. У режимі Straight Blender множить колір на альфу, і там, де
    альфа мала, колір темніє (сітка UV в альфі хаджитів, волосся з альфою 0.78)."""
    if img is not None:
        try:
            img.alpha_mode = "CHANNEL_PACKED"
        except (TypeError, AttributeError):
            pass
    return img


def _load_image(absolute_path: str, non_color: bool = False):
    if not absolute_path:
        return None
    img = game_alpha(bpy.data.images.load(absolute_path, check_existing=True))
    if non_color:
        img.colorspace_settings.name = "Non-Color"
    return img


def _sock(node, *names):
    """Перший наявний вхід серед варіантів назв у різних версіях Blender."""
    for n in names:
        if n in node.inputs:
            return node.inputs[n]
    return None


def _slot_path(tex_prop, slot: str) -> str:
    if not getattr(tex_prop, f"has_{slot}_texture", False):
        return ""
    td = getattr(tex_prop, f"{slot}_texture", None)
    src = getattr(td, "source", None) if td is not None else None
    if src is None or not getattr(src, "use_external", True):
        return ""
    return _decode(src.file_name)


# Покадрові текстури (NiFlipController: вогонь атронаха, ефекти)

FLIP_SLOTS = {0: "base", 4: "glow"}   # TexType: 0 base, 4 glow


def _flip_controller(tex_prop, slot: str):
    """NiFlipController цієї властивості для слоту 'base' / 'glow' (або None)."""
    c = getattr(tex_prop, "controller", None) if tex_prop is not None else None
    while c is not None:
        if c.__class__.__name__ == "NiFlipController" and FLIP_SLOTS.get(int(c.texture_slot)) == slot:
            return c
        c = getattr(c, "next_controller", None)
    return None


def _split_number(path: str):
    """'.../flame07_g.dds' -> ('.../flame', '07', '_g.dds'): останнє число в назві,
    як його шукає Blender для послідовностей зображень."""
    import re
    d, name = os.path.split(path)
    m = None
    for m in re.finditer(r"\d+", name):
        pass
    if m is None:
        return None
    return os.path.join(d, name[:m.start()]), m.group(), name[m.end():]


def _numbered_run(paths):
    """Перший номер, якщо файли — це послідовність head+NN+tail з номерами
    підряд (саме так Blender читає послідовність), інакше None."""
    parts = [_split_number(p) for p in paths]
    if not parts or any(p is None for p in parts):
        return None
    head, digits, tail = parts[0]
    first = int(digits)
    for k, (h, dg, t) in enumerate(parts):
        if h != head or t != tail or len(dg) != len(digits) or int(dg) != first + k:
            return None
    return first


def flip_frames(tex_prop, slot, nif_filepath, data_folder):
    """Кадри NiFlipController: {'paths', 'first', 'period', 'freq'} або None."""
    ctrl = _flip_controller(tex_prop, slot)
    if ctrl is None:
        return None
    paths = []
    for src in ctrl.sources:
        rel = _decode(src.file_name) if src is not None and getattr(src, "use_external", True) else ""
        p = find_texture(rel, nif_filepath, data_folder) if rel else None
        if p is None:
            return None
        paths.append(p)
    if len(paths) < 2:
        return None
    period = float(ctrl.stop_time) - float(ctrl.start_time)
    if period <= 0:
        period = len(paths) / 30.0
    return {"paths": paths, "first": _numbered_run(paths), "period": period,
            "freq": float(ctrl.frequency) or 1.0}


def _make_sequence(node, first_path, first_num, count):
    """Перетворює вузол зображення на послідовність кадрів: один кадр
    текстури на кадр сцени, по колу (Frames = кількість кадрів)."""
    img = game_alpha(bpy.data.images.load(first_path, check_existing=False))
    img.source = "SEQUENCE"
    img.name = os.path.basename(first_path) + " [flip]"
    node.image = img
    iu = node.image_user
    iu.frame_start = 1
    iu.frame_duration = count
    iu.frame_offset = first_num - 1
    iu.use_cyclic = True
    iu.use_auto_refresh = True
    node["oblivion_flip_frames"] = count


def _flip_node(g, node, frames, warn_list):
    """Анімує вузол, якщо кадри пронумеровані підряд; інакше лишає перший кадр."""
    if frames["first"] is None:
        warn_list.append(f"flip textures not numbered in order, using first frame: {frames['paths'][0]}")
        return
    _make_sequence(node, frames["paths"][0], frames["first"], len(frames["paths"]))


def _is_black(c) -> bool:
    return (c.r + c.g + c.b) <= 0.001


def _is_white(c) -> bool:
    return min(c.r, c.g, c.b) >= 0.999


class _Graph:
    """Маленька обгортка, щоб створення вузлів читалося легше."""

    def __init__(self, mat):
        self.nt = mat.node_tree
        self.nodes, self.links = self.nt.nodes, self.nt.links

    def node(self, kind, x, y, **attrs):
        n = self.nodes.new(kind)
        n.location = (x, y)
        for k, v in attrs.items():
            setattr(n, k, v)
        return n

    def link(self, a, b):
        self.links.new(a, b)

    def mix_multiply(self, a_out, b_out, x, y):
        """Множення RGB, що працює в Blender 3.4+ (ShaderNodeMix)."""
        m = self.node("ShaderNodeMix", x, y, data_type="RGBA", blend_type="MULTIPLY")
        m.inputs[0].default_value = 1.0
        self.link(a_out, m.inputs[6])
        if isinstance(b_out, tuple):
            m.inputs[7].default_value = b_out
        else:
            self.link(b_out, m.inputs[7])
        return m.outputs[2]

    def math(self, op, a, b, x, y):
        m = self.node("ShaderNodeMath", x, y, operation=op)
        for sock, val in ((m.inputs[0], a), (m.inputs[1], b)):
            if isinstance(val, (int, float)):
                sock.default_value = float(val)
            else:
                self.link(val, sock)
        return m.outputs[0]


def _blend_style() -> str:
    try:
        from . import prefs
        return prefs.get_blend_style()
    except Exception:
        return "DITHERED"


def enable_texture_alpha(mat, min_fraction=0.02):
    """Підключає альфу базової текстури, якщо зображення справді прозоре.

    Для частин FaceGen (борода Шеогората): у їхніх NIF немає NiAlphaProperty,
    але гра малює їх з альфою. Повертає True, якщо альфу ввімкнено."""
    import numpy as np
    if mat is None or not mat.use_nodes:
        return False
    nt = mat.node_tree
    bsdf = next((n for n in nt.nodes if n.bl_idname == "ShaderNodeBsdfPrincipled"), None)
    base = next((n for n in nt.nodes if n.bl_idname == "ShaderNodeTexImage" and n.label == "Base"), None)
    if bsdf is None or base is None or base.image is None or bsdf.inputs["Alpha"].is_linked:
        return False
    img = base.image
    w, h = img.size
    if w == 0 or img.channels < 4:
        return False
    px = np.empty(w * h * 4, np.float32)
    img.pixels.foreach_get(px)
    if float((px[3::4] < 0.5).mean()) < min_fraction:
        return False
    nt.links.new(base.outputs["Alpha"], bsdf.inputs["Alpha"])
    _set_render_mode(mat, "BLEND")
    return True


def _set_render_mode(mat, mode: str):
    """mode: OPAQUE / BLEND / CLIP, для EEVEE Legacy (<4.2) і EEVEE Next/5.x.

    BLEND — Alpha Blend або Dithered, за налаштуваннями аддону."""
    transparent = mode != "OPAQUE"
    blended = mode == "BLEND" and _blend_style() == "BLENDED"
    for attr, value in (("surface_render_method", "BLENDED" if blended else "DITHERED"),
                        ("blend_method", {"OPAQUE": "OPAQUE", "CLIP": "CLIP"}.get(mode, "BLEND" if blended else "HASHED")),
                        ("shadow_method", "HASHED" if transparent else "OPAQUE"),
                        ("use_transparent_shadow", transparent)):
        if hasattr(mat, attr):
            try:
                setattr(mat, attr, value)
            except (TypeError, ValueError, AttributeError):
                pass
    mat["oblivion_mode"] = mode
    mat["oblivion_blend"] = blended
    apply_blend_options(mat)


def _blend_options():
    try:
        from . import prefs
        return prefs.get_blend_options()
    except Exception:
        return False, False


def apply_blend_options(mat):
    """Матеріали Alpha Blend: Backface Culling і Show Backface (з Blender 4.2 —
    Transparency Overlap) з налаштувань аддону. Решта матеріалів лишаються
    двосторонніми, як у грі."""
    if mat is None or "oblivion_blend" not in mat:
        return
    culling, show_back = _blend_options() if mat["oblivion_blend"] else (False, True)
    if hasattr(mat, "use_backface_culling"):
        mat.use_backface_culling = culling
    for attr in ("use_transparency_overlap", "show_transparent_back"):
        if hasattr(mat, attr):
            try:
                setattr(mat, attr, show_back)
            except (TypeError, ValueError, AttributeError):
                pass


def refresh_blend_options():
    """Повторно застосовує налаштування прозорості до всіх імпортованих матеріалів."""
    for mat in bpy.data.materials:
        if "oblivion_mode" in mat:
            _set_render_mode(mat, mat["oblivion_mode"])


# Побудова матеріалу

def build_material_for_shape(
    shape_block,
    nif_filepath: str,
    data_folder: str = "",
    has_vertex_colors: bool = False,
) -> bpy.types.Material:
    """Створює матеріал Blender для набору властивостей однієї фігури NIF."""

    mat_prop = _find_property(shape_block, "NiMaterialProperty")
    tex_prop = _find_property(shape_block, "NiTexturingProperty")
    alpha_prop = _find_property(shape_block, "NiAlphaProperty")
    vcol_prop = _find_property(shape_block, "NiVertexColorProperty")

    mat_name = (_decode(mat_prop.name) if mat_prop and mat_prop.name else "") \
        or _decode(shape_block.name) or "OblivionMaterial"
    # 'EnvMap' / 'InnerEmissive' трапляються в багатьох файлах; додаємо назву
    # фігури, щоб матеріали розрізнялися в сцені.
    shape_name = _decode(shape_block.name)
    if shape_name and shape_name not in mat_name:
        mat_name = f"{shape_name}_{mat_name}"

    mat = bpy.data.materials.new(mat_name)
    mat.use_nodes = True
    g = _Graph(mat)
    for n in list(g.nodes):
        g.nodes.remove(n)

    out = g.node("ShaderNodeOutputMaterial", 700, 0)
    bsdf = g.node("ShaderNodeBsdfPrincipled", 350, 0)
    g.link(bsdf.outputs["BSDF"], out.inputs["Surface"])

    missing = []
    missing_notes = []

    # пошук текстур
    base_rel = _slot_path(tex_prop, "base") if tex_prop else ""
    base_abs = find_texture(base_rel, nif_filepath, data_folder) if base_rel else None
    base_flip = flip_frames(tex_prop, "base", nif_filepath, data_folder) if tex_prop else None
    if base_flip and not base_abs:
        base_abs = base_flip["paths"][0]
    if base_rel and not base_abs:
        missing.append(base_rel)

    normal_abs = None
    if tex_prop:
        nrel = _slot_path(tex_prop, "normal") or _slot_path(tex_prop, "bump_map")
        if nrel:
            normal_abs = find_texture(nrel, nif_filepath, data_folder)
    if normal_abs is None and base_abs:
        normal_abs = find_sibling(base_abs, "_n")

    glow_abs = None
    if tex_prop:
        grel = _slot_path(tex_prop, "glow")
        if grel:
            glow_abs = find_texture(grel, nif_filepath, data_folder)
            if glow_abs is None:
                missing.append(grel)
    glow_flip = flip_frames(tex_prop, "glow", nif_filepath, data_folder) if tex_prop else None
    if glow_flip and glow_abs is None:
        glow_abs = glow_flip["paths"][0]
    if glow_abs is None and base_abs:
        glow_abs = find_sibling(base_abs, "_g")
        # покадрова база: '<кадр>_g.dds' для кожного кадру — теж послідовність
        if glow_abs and base_flip and not glow_flip:
            gp = [find_sibling(p, "_g") for p in base_flip["paths"]]
            if all(gp):
                glow_flip = dict(base_flip, paths=gp, first=_numbered_run(gp))

    # ланцюжок базового кольору
    color_out = None   # вихід з кольором освітленої поверхні
    alpha_out = None   # вихід з альфою (None = стала)
    if base_abs:
        n_base = g.node("ShaderNodeTexImage", -700, 250, image=_load_image(base_abs), label="Base")
        if base_flip:
            _flip_node(g, n_base, base_flip, missing_notes)
        color_out, alpha_out = n_base.outputs["Color"], n_base.outputs["Alpha"]
    base_color_out = color_out   # колір текстури (без кольорів вершин / diffuse)

    # Кольори вершин: режим 2 = ambient+diffuse (тонує поверхню),
    # режим 1 = emissive. Без властивості — типово amb/diff, як у Gamebryo.
    vmode = int(vcol_prop.vertex_mode) if vcol_prop is not None else 2
    n_vc = None
    if has_vertex_colors and vmode in (1, 2):
        n_vc = g.node("ShaderNodeVertexColor", -700, -50, layer_name="Col", label="Vertex Colour")
        if vmode == 2:
            color_out = (g.mix_multiply(color_out, n_vc.outputs["Color"], -350, 250)
                         if color_out is not None else n_vc.outputs["Color"])

    # Колір diffuse з NiMaterialProperty шейдери Oblivion не читають (є лише в
    # шейдерах трави й SpeedTree), тож текстуру ним не тонуємо: напр. Mace:1 має
    # чорний diffuse, а в грі звичайна. Лише без текстури — як колір у в'юпорті.
    if mat_prop and color_out is None and not _is_white(mat_prop.diffuse_color):
        d = mat_prop.diffuse_color
        bsdf.inputs["Base Color"].default_value = (d.r, d.g, d.b, 1.0)

    if color_out is not None:
        g.link(color_out, bsdf.inputs["Base Color"])

    # блиск / дзеркальність
    # Oblivion: Blinn-Phong без Френеля — колір specular x маска (_n.a) x (N.H)^glossiness.
    # Наближення в Principled: IOR 1.5 (звичайний діелектрик), Specular IOR Level =
    # маска (1 = вдвічі сильніше за стандарт), відтінок = specular, шорсткість з
    # показника Blinn-Phong: alpha = sqrt(2 / (n + 2)), Roughness = sqrt(alpha).
    ior = _sock(bsdf, "IOR")
    if ior is not None:
        ior.default_value = 1.5
    if mat_prop:
        gloss = max(1.0, min(float(mat_prop.glossiness), 1000.0))
        bsdf.inputs["Roughness"].default_value = (2.0 / (gloss + 2.0)) ** 0.25
        tint = _sock(bsdf, "Specular Tint")
        sc = mat_prop.specular_color
        if tint is not None and tint.type == "RGBA":
            tint.default_value = (float(sc.r), float(sc.g), float(sc.b), 1.0)
    spec = _sock(bsdf, "Specular IOR Level", "Specular")

    # карта нормалей (альфа = маска дзеркальності)
    if normal_abs:
        n_nrm = g.node("ShaderNodeTexImage", -700, -350,
                       image=_load_image(normal_abs, non_color=True), label="Normal (_n)")
        n_map = g.node("ShaderNodeNormalMap", -300, -350)
        g.link(n_nrm.outputs["Color"], n_map.inputs["Color"])
        g.link(n_map.outputs["Normal"], bsdf.inputs["Normal"])
        if spec is not None:
            g.link(n_nrm.outputs["Alpha"], spec)
    elif spec is not None:
        spec.default_value = 0.0      # без _n у грі немає й відблиску

    # світіння
    emis = mat_prop.emissive_color if mat_prop else None
    emit_mult = float(getattr(mat_prop, "emit_multi", 1.0) or 1.0) if mat_prop else 1.0
    emission_color_sock = _sock(bsdf, "Emission Color", "Emission")
    emission_strength = _sock(bsdf, "Emission Strength")
    emission_src = None
    if glow_abs:
        n_glow = g.node("ShaderNodeTexImage", -700, -650, image=_load_image(glow_abs), label="Glow (_g)")
        if glow_flip:
            _flip_node(g, n_glow, glow_flip, missing_notes)
        emission_src = n_glow.outputs["Color"]
        # Карта світіння Oblivion — маска: світиться колір самої текстури
        # (Emission = база x _g x emissive), а не сіра _g.
        if base_color_out is not None:
            emission_src = g.mix_multiply(base_color_out, emission_src, -350, -500)
        if emis is not None and not _is_black(emis) and not _is_white(emis):
            emission_src = g.mix_multiply(emission_src, (emis.r, emis.g, emis.b, 1.0), -350, -650)
    elif emis is not None and not _is_black(emis):
        # Без карти світіння emissive підсвічує сам колір поверхні.
        if color_out is not None:
            emission_src = g.mix_multiply(color_out, (emis.r, emis.g, emis.b, 1.0), 0, -650)
        elif emission_color_sock is not None:
            emission_color_sock.default_value = (emis.r, emis.g, emis.b, 1.0)
            if emission_strength is not None:
                emission_strength.default_value = emit_mult
    if vmode == 1 and n_vc is not None and emission_src is None:
        emission_src = n_vc.outputs["Color"]
    if emission_src is not None and emission_color_sock is not None:
        g.link(emission_src, emission_color_sock)
        if emission_strength is not None:
            emission_strength.default_value = emit_mult

    # альфа
    render_mode = "OPAQUE"
    if alpha_prop is not None:
        aflags = int(alpha_prop.flags)
        blend = bool(aflags & 0x0001)
        test = bool(aflags & 0x0200)
        if blend or test:
            a = alpha_out
            if mat_prop and float(mat_prop.alpha) < 0.999:
                a = g.math("MULTIPLY", a, float(mat_prop.alpha), -150, 0) if a is not None else None
                if a is None:
                    bsdf.inputs["Alpha"].default_value = float(mat_prop.alpha)
            if a is not None and test and not blend:
                thr = float(getattr(alpha_prop, "threshold", 128)) / 255.0
                a = g.math("GREATER_THAN", a, thr, 0, -100)
            if a is not None:
                g.link(a, bsdf.inputs["Alpha"])
            render_mode = "BLEND" if blend else "CLIP"
    elif mat_prop and float(mat_prop.alpha) < 0.999:
        bsdf.inputs["Alpha"].default_value = float(mat_prop.alpha)
        render_mode = "BLEND"
    # Oblivion малює більшість одягу / волосся / привидів з двох боків
    # (матеріали Alpha Blend — за налаштуваннями).
    mat.use_backface_culling = False
    _set_render_mode(mat, render_mode)

    # Запам'ятовуємо знайдене, зручно для налагодження матеріалу
    mat["nif_base"] = base_rel
    mat["nif_resolved"] = {"base": base_abs or "", "normal": normal_abs or "", "glow": glow_abs or ""}
    for note in missing_notes:
        logger.warning("%s (NIF: %s)", note, nif_filepath)
    if missing:
        mat["nif_missing_texture"] = ", ".join(missing)
        for m in missing:
            logger.warning("Texture not found: %s (NIF: %s)", m, nif_filepath)
    return mat
