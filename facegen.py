"""
Формати FaceGen, які використовують голови Oblivion.

FRTRI003 (.tri) — для кожної частини обличчя, порядок вершин як у .nif
    заголовок (64 байти): 'FRTRI003', далі int32: кількість вершин,
        трикутників, чотирикутників, ?, ?, UV, прапорці, морфів,
        модифікаторів, вершин модифікаторів, ? x4
    float3 * вершини, float3 * вершини модифікаторів,
    int32x3 * трикутники, int32x4 * чотирикутники, (UV, якщо є)
    морфи:         int32 довжина назви, назва, float масштаб,
                   int16x3 * вершини (зсув = int16 * масштаб)
    модифікатори:  int32 довжина назви, назва, int32 кількість,
                   індекси вершин; їхні абсолютні позиції — далі по черзі
    Морфи — мова й емоції (Aah, Fear, BlinkLeft...),
    модифікатори — напрямки погляду (LookLeft...).

FREGM002 (.egm) — морфи форми обличчя FaceGen
    заголовок (64 байти): 'FREGM002', int32 вершини, int32 симетричних (50),
        int32 асиметричних (30), uint32 id базису, 40 байтів резерву
    далі (сим + асим) * [ float масштаб, int16x3 * вершини ]
    Обличчя = база + сума(coef_i * масштаб_i * зсув_i); коефіцієнти —
    з записів NPC / RACE (FGGS = 50 симетричних, FGGA = 30 асиметричних).
"""

import struct


class TriFile:
    def __init__(self):
        self.vertices = []        # [(x, y, z)]
        self.triangles = []
        self.quads = []
        self.uvs = []
        self.uv_triangles = []    # індекси UV для кожного трикутника
        self.uv_quads = []
        self.morphs = []          # [(назва, [(dx, dy, dz)] на вершину)]
        self.modifiers = []       # [(назва, [індекс_вершини], [(x, y, z)])]


def _name(buf, off):
    n = struct.unpack_from("<i", buf, off)[0]
    off += 4
    raw = buf[off:off + n]
    return raw.split(b"\0", 1)[0].decode("latin-1"), off + n


def _load_tri(path) -> TriFile:
    with open(path, "rb") as f:
        buf = f.read()
    if buf[:8] != b"FRTRI003":
        raise ValueError(f"Not a FaceGen TRI file (magic {buf[:8]!r})")
    (nv, ntri, nquad, _u2, _u3, nuv, flags, nmorph, nmod, nmodv,
     _u7, _u8, _u9, _u10) = struct.unpack_from("<14i", buf, 8)
    off = 64
    t = TriFile()
    t.vertices = list(struct.iter_unpack("<3f", buf[off:off + 12 * nv]))
    off += 12 * nv
    mod_verts = list(struct.iter_unpack("<3f", buf[off:off + 12 * nmodv]))
    off += 12 * nmodv
    t.triangles = list(struct.iter_unpack("<3i", buf[off:off + 12 * ntri]))
    off += 12 * ntri
    t.quads = list(struct.iter_unpack("<4i", buf[off:off + 16 * nquad]))
    off += 16 * nquad
    if nuv:
        t.uvs = list(struct.iter_unpack("<2f", buf[off:off + 8 * nuv]))
        off += 8 * nuv
        t.uv_triangles = list(struct.iter_unpack("<3i", buf[off:off + 12 * ntri]))
        off += 12 * ntri
        t.uv_quads = list(struct.iter_unpack("<4i", buf[off:off + 16 * nquad]))
        off += 16 * nquad
    for _ in range(nmorph):
        name, off = _name(buf, off)
        scale = struct.unpack_from("<f", buf, off)[0]
        off += 4
        raw = struct.unpack_from(f"<{3 * nv}h", buf, off)
        off += 6 * nv
        t.morphs.append((name, [(raw[i] * scale, raw[i + 1] * scale, raw[i + 2] * scale)
                                for i in range(0, 3 * nv, 3)]))
    mv = 0
    for _ in range(nmod):
        name, off = _name(buf, off)
        cnt = struct.unpack_from("<i", buf, off)[0]
        off += 4
        idx = list(struct.unpack_from(f"<{cnt}i", buf, off))
        off += 4 * cnt
        t.modifiers.append((name, idx, mod_verts[mv:mv + cnt]))
        mv += cnt
    t.trailing = len(buf) - off
    return t


# .egm (геометрія) і .egt (текстура) — numpy, кеш за шляхом

import os
import numpy as np

_CACHE = {}


def _cached(path, loader):
    key = (os.path.normcase(os.path.abspath(path)), os.path.getmtime(path))
    hit = _CACHE.get(key)
    if hit is None:
        hit = _CACHE[key] = loader(path)
    return hit


class EgmFile:
    """sym: (50, nv, 3) float32 зсуви (масштаб уже застосовано); asym: (30, nv, 3).

    Увага: nv — НЕ кількість вершин .nif. headhuman.egm має 1736 вершин =
    1275 вершин сітки + 461 вершина модифікаторів .tri (кліпання/погляд),
    тож вирази повторюють змінену форму. Для _50: 760 + 339 = 1099.
    """
    def __init__(self, num_vertices, sym, asym):
        self.num_vertices, self.sym, self.asym = num_vertices, sym, asym

    def delta(self, sym_coefs, asym_coefs):
        d = np.zeros((self.num_vertices, 3), dtype=np.float32)
        if len(sym_coefs):
            n = min(len(sym_coefs), len(self.sym))
            d += np.tensordot(np.asarray(sym_coefs[:n], np.float32), self.sym[:n], axes=1)
        if len(asym_coefs):
            n = min(len(asym_coefs), len(self.asym))
            d += np.tensordot(np.asarray(asym_coefs[:n], np.float32), self.asym[:n], axes=1)
        return d


def _load_egm(path):
    with open(path, "rb") as f:
        buf = f.read()
    if buf[:8] != b"FREGM002":
        raise ValueError(f"Not a FaceGen EGM file (magic {buf[:8]!r})")
    nv, nsym, nasym = struct.unpack_from("<3i", buf, 8)
    stride = 4 + 6 * nv
    morphs = []
    off = 64
    for _k in range(nsym + nasym):
        scale = struct.unpack_from("<f", buf, off)[0]
        raw = np.frombuffer(buf, dtype="<i2", count=3 * nv, offset=off + 4).reshape(nv, 3)
        morphs.append(raw.astype(np.float32) * scale)
        off += stride
    arr = np.stack(morphs) if morphs else np.zeros((0, nv, 3), np.float32)
    return EgmFile(nv, arr[:nsym], arr[nsym:])


def read_egm(path) -> EgmFile:
    return _cached(path, _load_egm)


# Скільки текстурних мод застосовує гра (Oblivion.exe: min(N, 30), коли кількість не задана)
GAME_TEX_MODES = 30


class EgtFile:
    """Текстурні морфи FaceGen: sym (50, H, W, 3) float32, у одиницях 0..255,
    рядки згори вниз (рядок 0 — верх зображення, тобто V = 1 у Blender).
    raw (50, H, W, 3) int8 і scales (50,) — як у файлі, для точної формули гри."""
    def __init__(self, rows, cols, sym, raw=None, scales=None):
        self.rows, self.cols, self.sym = rows, cols, sym
        self.raw, self.scales = raw, scales

    def delta(self, coefs):
        n = min(len(coefs), len(self.sym))
        if n == 0:
            return np.zeros((self.rows, self.cols, 3), np.float32)
        return np.tensordot(np.asarray(coefs[:n], np.float32), self.sym[:n], axes=1)

    def game_map(self, coefs, max_modes=GAME_TEX_MODES):
        """Зсув кольору так, як його рахує Oblivion.exe (BSFaceGenModel, 0x557e60):

            лише перші 30 мод; c, s -> trunc(x * 256) цілі;
            D = sum(int8 * s_int * c_int) / 65536            (одиниці 0..255)
            байт FaceGenMap0 = trunc((floor(clamp(D, -255, 255)) + 255) * 0.5)
        Повертає те, що додає шейдер шкіри: 2 * (байт / 255 - 0.5), float32 (H, W, 3)."""
        if self.raw is None:
            return self.delta(coefs[:max_modes]) / 255.0
        n = min(len(coefs), len(self.raw), max_modes)
        acc = np.zeros((self.rows, self.cols, 3), np.int64)
        for i in range(n):
            k = int(np.trunc(np.float32(coefs[i]) * 256.0)) * int(np.trunc(np.float32(self.scales[i]) * 256.0))
            if k:
                acc += self.raw[i].astype(np.int64) * k
        d = np.clip(acc.astype(np.float64) / 65536.0, -255.0, 255.0)
        byte = np.trunc((np.floor(d) + 255.0) * 0.5)
        return (2.0 * (byte / 255.0 - 0.5)).astype(np.float32)


def _load_egt(path):
    with open(path, "rb") as f:
        buf = f.read()
    if buf[:8] != b"FREGT003":
        raise ValueError(f"Not a FaceGen EGT file (magic {buf[:8]!r})")
    rows, cols, nsym, nasym = struct.unpack_from("<4i", buf, 8)
    px = rows * cols
    off = 64
    morphs, raws, scales = [], [], []
    for _k in range(nsym):
        scale = struct.unpack_from("<f", buf, off)[0]
        raw = np.frombuffer(buf, dtype=np.int8, count=3 * px, offset=off + 4)
        # площинно: усі R, потім усі G, потім усі B
        r = raw.reshape(3, rows, cols).transpose(1, 2, 0)
        raws.append(r)
        scales.append(scale)
        morphs.append(r.astype(np.float32) * scale)
        off += 4 + 3 * px
    return EgtFile(rows, cols, np.stack(morphs), np.stack(raws), np.array(scales, np.float32))


def read_egt(path) -> EgtFile:
    return _cached(path, _load_egt)


# Обличчя гравця зі збереження (.ess)

def read_save_face(path):
    """Дані FaceGen гравця з .ess Oblivion.

    У стандартному збереженні (v0.125), перед ім'ям гравця в його записі змін:
        float FGGS[50], FGGA[30], FGTS[50]
        iref раса, iref волосся, iref очі   (індекси в таблиці FormID збереження)
        float довжина волосся, uint8 колір волосся[4]
        uint8 0, bzstring ім'я гравця
    irefs розв'язуються через таблицю FormID (Global Data: formIdsOffset);
    старший байт FormID — індекс у списку плагінів збереження.
    """
    with open(path, "rb") as f:
        b = f.read()
    if b[:12] != b"TES4SAVEGAME":
        raise ValueError("Not an Oblivion save (.ess)")
    p = 12 + 2 + 16
    _hver, hsize = struct.unpack_from("<II", b, p)
    p += 8
    hstart = p
    p += 4  # номер збереження
    n = b[p]
    name = b[p + 1:p + n].split(b"\0")[0]
    p = hstart + hsize
    nplug = b[p]
    p += 1
    plugins = []
    for _i in range(nplug):
        n = b[p]
        plugins.append(b[p + 1:p + 1 + n].decode("latin-1"))
        p += 1 + n
    fid_off = struct.unpack_from("<I", b, p)[0]
    cnt = struct.unpack_from("<I", b, fid_off)[0]
    fids = struct.unpack_from(f"<{cnt}I", b, fid_off + 4)

    pattern = bytes([len(name) + 1]) + name + b"\0"
    tail = 12 + 4 + 4 + 1      # irefs + довжина волосся + колір + нульовий байт
    pos = b.find(pattern)
    while pos != -1:
        start = pos - tail - 130 * 4
        if start > 0:
            vals = struct.unpack_from("<130f", b, start)
            if all(abs(v) < 100 for v in vals) and any(abs(v) > 1e-3 for v in vals):
                race, hair, eyes = struct.unpack_from("<3I", b, start + 520)
                hair_len = struct.unpack_from("<f", b, start + 532)[0]
                color = tuple(b[start + 536:start + 539])

                def form(iref):
                    if iref >= len(fids):
                        return None
                    fid = fids[iref]
                    idx = fid >> 24
                    plugin = plugins[idx] if idx < len(plugins) else f"#{idx:02X}"
                    return {"plugin": plugin, "formid": fid & 0xFFFFFF}

                return {
                    "name": name.decode("latin-1"),
                    "fggs": list(vals[:50]), "fgga": list(vals[50:80]), "fgts": list(vals[80:130]),
                    "race": form(race), "hair": form(hair), "eyes": form(eyes),
                    "hair_length": hair_len, "hair_color": color,
                    "plugins": plugins,
                }
        pos = b.find(pattern, pos + 1)
    raise ValueError("Player face data not found in this save")


def read_tri(path) -> TriFile:
    return _cached(path, _load_tri)


# Збереження: стать гравця і вдягнені речі

# Властивості «extra data» предметів у збереженні: прапорець -> розмір даних.
# 0x1B = вдягнено, 0x1C = вдягнено на ліву руку (другий перстень).
# 0x12 (скрипт предмета) змінний: iref скрипта, u16 кількість змінних, по 12 байтів, u8.
# Невідомі прапорці вивчаються на ходу (розмір, з яким обхід триває далі).
_PROP_SIZE = {0x1B: 0, 0x1C: 0, 0x2E: 4, 0x37: 4, 0x55: 1, 0x27: 4, 0x2A: 2, 0x2D: 4}
WORN, WORN_LEFT = 0x1B, 0x1C


def _save_layout(b):
    """Зсуви в .ess: плагіни, таблиця FormID, створені об'єкти, записи змін."""
    p = 12 + 2 + 16
    _hv, hsize = struct.unpack_from("<II", b, p)
    p += 8 + hsize
    nplug = b[p]
    p += 1
    plugins = []
    for _i in range(nplug):
        n = b[p]
        plugins.append(b[p + 1:p + 1 + n].decode("latin-1"))
        p += 1 + n
    fid_off, nrec = struct.unpack_from("<II", b, p)
    p += 24 + 16                                     # глобальні id + pcLocation
    p += 2 + struct.unpack_from("<H", b, p)[0] * 8   # глобальні змінні
    for _i in range(4):                              # tesClass, процеси, specEvent, погода
        p += 2 + struct.unpack_from("<H", b, p)[0]
    p += 4                                           # playerCombatCount
    ncreated = struct.unpack_from("<I", b, p)[0]
    p += 4
    created = []
    for _i in range(ncreated):
        typ = b[p:p + 4]
        size, flags, fid = struct.unpack_from("<III", b, p + 4)
        created.append((typ, flags, fid, b[p + 20:p + 20 + size]))
        p += 20 + size
    for _i in range(4):                              # швидкі клавіші, приціл, інтерфейс, регіони
        p += 2 + struct.unpack_from("<H", b, p)[0]
    cnt = struct.unpack_from("<I", b, fid_off)[0]
    fids = struct.unpack_from(f"<{cnt}I", b, fid_off + 4)
    return plugins, fids, created, p, nrec


def _save_change_records(b, start, nrec):
    p = start
    for _i in range(nrec):
        fid, typ, flags, ver, size = struct.unpack_from("<IBIBH", b, p)
        if ver != 125:
            raise ValueError(f"Unexpected change record version {ver}")
        yield fid, typ, flags, p + 12, size
        p += 12 + size


class _Inventory:
    def __init__(self, d, nfids):
        self.d, self.nfids, self.sizes = d, nfids, dict(_PROP_SIZE)

    def head_ok(self, o):
        if o < 0 or o + 12 > len(self.d):
            return False
        iref, count, nch = struct.unpack_from("<IiI", self.d, o)
        return ((iref < self.nfids or iref >> 24 == 0xFF) and count != 0
                and -100000 < count < 100000 and nch <= max(count, 0) and nch < 4096)

    def item(self, o, learn=True):
        """-> (кінець, iref, кількість, вдягнено) або None"""
        d = self.d
        if not self.head_ok(o):
            return None
        iref, count, nch = struct.unpack_from("<IiI", d, o)
        q, worn = o + 12, False
        for _c in range(nch):
            if q + 2 > len(d):
                return None
            nprops = struct.unpack_from("<H", d, q)[0]
            q += 2
            if nprops > 64:
                return None
            for _p in range(nprops):
                if q >= len(d):
                    return None
                f = d[q]
                if f == 0x12:
                    nv = struct.unpack_from("<H", d, q + 5)[0]
                    q += 1 + 4 + 2 + nv * 12 + 1
                    continue
                if f not in self.sizes:
                    if not learn:
                        return None
                    for sz in range(0, 17):
                        self.sizes[f] = sz
                        nxt = self.item(o, learn=False)
                        if nxt and self.head_ok(nxt[0]) and self.item(nxt[0], learn=False):
                            break
                        del self.sizes[f]
                    else:
                        return None
                    return self.item(o, learn)
                worn |= f in (WORN, WORN_LEFT)
                q += 1 + self.sizes[f]
        return q, iref, count, worn

    def walk(self):
        """Найдовший ланцюжок коректних предметів — це і є інвентар."""
        best = []
        o = 0
        while o < len(self.d) - 12:
            chain, q = [], o
            while True:
                it = self.item(q)
                if not it:
                    break
                chain.append(it)
                q = it[0]
            if len(chain) > len(best):
                best = chain
            o = q + 1 if len(chain) > 3 else o + 1
        return best


def read_save_equipment(path, is_item=None):
    """Стать гравця і вдягнені речі з .ess.

    Повертає {"female": bool|None, "worn": [ключ, ...], "inventory": [ключ, ...],
              "created": {ключ: (тип, запис)}}, де ключі — "Plugin:XXXXXX" і
    "CREATED:FFxxxxxx" для речей, створених у грі (зачаровані тощо); їхні
    записи беруться зі списку створених об'єктів збереження.
    """
    import zlib
    from . import esm
    with open(path, "rb") as f:
        b = f.read()
    plugins, fids, created_raw, start, nrec = _save_layout(b)

    created = {}
    ctx = esm._Ctx(plugins[0] if plugins else "Oblivion.esm", plugins, "cp1252")
    for typ, flags, fid, data in created_raw:
        if typ not in (b"WEAP", b"ARMO", b"CLOT"):
            continue
        if flags & 0x40000:
            data = zlib.decompress(data[4:])
        if typ == b"WEAP":
            created[f"CREATED:{fid:08X}"] = ("weapon", esm._parse_weap(ctx, data))
        else:
            created[f"CREATED:{fid:08X}"] = ("armor" if typ == b"ARMO" else "clothing",
                                             esm._parse_wearable(ctx, data))

    def key(iref):
        if iref >> 24 == 0xFF:
            return f"CREATED:{iref:08X}"
        fid = fids[iref]
        i = fid >> 24
        return f"{plugins[i] if i < len(plugins) else '#%02X' % i}:{fid & 0xFFFFFF:06X}"

    female, achr = None, None
    for fid, typ, flags, off, size in _save_change_records(b, start, nrec):
        if fid == 0x07 and typ == 35 and flags & 0x8:      # NPC_ гравця: змінено ACBS
            o = off + (4 if flags & 0x1 else 0) + (8 if flags & 0x4 else 0)
            female = bool(struct.unpack_from("<I", b, o)[0] & 1)
        elif fid == 0x14 and typ == 50:
            achr = b[off:off + size]
    worn, inventory = [], []
    if achr:
        for _end, iref, count, w in _Inventory(achr, len(fids)).walk():
            if count <= 0:
                continue
            k = key(iref)
            if is_item is None or is_item(k) or k in created:
                inventory.append(k)
                if w:
                    worn.append(k)
    return {"female": female, "worn": list(dict.fromkeys(worn)),
            "inventory": list(dict.fromkeys(inventory)), "created": created}


# si.ctl — іменовані повзунки FaceGen (вкладка «Advanced» у CS)

class CtlFile:
    """Лінійні повзунки FaceGen: {'GS': [(назва, coef[50])], 'GA': [...], 'TS': [...]}.

    FRCTL001: magic, u32 базис геометрії, u32 базис текстури,
    u32 n_gs (50), n_ga (30), n_ts (50), n_ta (0); далі для GS, GA, TS, TA:
    u32 кількість, кількість * [float coef[n], u32 довжина, назва].
    Після них — моделі віку (GS і TS: коефіцієнти + зсув).

    Значення повзунка = dot(coef, coords); встановлення в v зсуває coords на
    (v - поточне) * coef / |coef|^2 (лінійні повзунки FaceGen).
    """
    def __init__(self):
        self.controls = {"GS": [], "GA": [], "TS": [], "TA": []}
        self.age_gs = None      # (coef[n_gs], зсув): вік у роках за формою
        self.age_ts = None      # (coef[n_ts], зсув): вік у роках за текстурою

    def age(self, gs=None, ts=None):
        """(вік за формою, вік за текстурою) у роках (None, якщо невідомо)."""
        out = []
        for model, x in ((self.age_gs, gs), (self.age_ts, ts)):
            if model is None or x is None or len(x) != len(model[0]):
                out.append(None)
            else:
                out.append(float(np.dot(model[0], np.asarray(x, np.float32)) + model[1]))
        return tuple(out)


def _load_ctl(path):
    with open(path, "rb") as f:
        b = f.read()
    if b[:8] != b"FRCTL001":
        raise ValueError(f"Not a FaceGen CTL file (magic {b[:8]!r})")
    _geo, _tex, n_gs, n_ga, n_ts, n_ta = struct.unpack_from("<6I", b, 8)
    off = 32
    ctl = CtlFile()
    for tag, n in (("GS", n_gs), ("GA", n_ga), ("TS", n_ts), ("TA", n_ta)):
        cnt = struct.unpack_from("<I", b, off)[0]
        off += 4
        for _ in range(cnt):
            coef = np.frombuffer(b, "<f4", n, off).astype(np.float32)
            off += 4 * n
            ln = struct.unpack_from("<I", b, off)[0]
            off += 4
            ctl.controls[tag].append((b[off:off + ln].decode("latin-1"), coef))
            off += ln
    # далі моделі віку: GS coef + зсув, потім TS coef + зсув (si.ctl Oblivion)
    try:
        if off + 4 * (n_gs + 1 + n_ts + 1) <= len(b):
            c = np.frombuffer(b, "<f4", n_gs + 1, off).astype(np.float32)
            ctl.age_gs = (c[:n_gs], float(c[n_gs]))
            off2 = off + 4 * (n_gs + 1)
            c = np.frombuffer(b, "<f4", n_ts + 1, off2).astype(np.float32)
            ctl.age_ts = (c[:n_ts], float(c[n_ts]))
            # перевірка: середнє обличчя має бути дорослим
            if not (5.0 < ctl.age_gs[1] < 80.0):
                ctl.age_gs = ctl.age_ts = None
    except Exception:
        ctl.age_gs = ctl.age_ts = None
    return ctl


def read_ctl(path) -> CtlFile:
    return _cached(path, _load_ctl)
