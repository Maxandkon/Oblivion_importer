"""
Імпорт анімацій .kf (NiControllerSequence -> Action Blender).

Підтримувані інтерполятори (усе, що використовують стандартні .kf Oblivion):

  NiTransformInterpolator + NiTransformData
      кватерніони           (лінійні / квадратичні / TBC -> slerp)
      повороти XYZ          (rotation_type 4, Euler 'XYZ', окремі ключі на вісь)
      переміщення           (лінійні / квадратичні (Ерміт) / TBC (Кочанек-Бартелс))
      масштаб
      інтерполятори лише з позою (без даних: стале перетворення)
  NiBSplineCompTransformInterpolator / NiBSplineTransformInterpolator
      затиснутий рівномірний кубічний B-сплайн за контрольними точками
      (PyFFI дає лише точки, сплайн рахуємо самі).

Кожна анімована кістка СЕМПЛЮЄТЬСЯ раз на кадр сцени: це точно відтворює
криві NIF і не потребує перерахунку дотичних між просторами кісток.

Перетворення простору кістки:

    pose_bone.matrix_basis = C @ L_rest^-1 @ L_anim @ C^-1

де C — збережена поправка осей арматури, L_rest — локальна матриця спокою
кістки в NIF, L_anim — анімована локальна матриця NIF.
"""

import bisect
import logging
import math
import os

import bpy
from mathutils import Matrix, Quaternion, Vector, Euler

from .nifmath import decode, quat_from_nif, is_valid_float

logger = logging.getLogger(__name__)

KEY_LINEAR, KEY_QUADRATIC, KEY_TBC, KEY_XYZ, KEY_CONST = 1, 2, 3, 4, 5


# Інтерполяція скалярних / векторних ключів

def _hermite(p0, p1, m0, m1, s):
    s2, s3 = s * s, s * s * s
    return ((2 * s3 - 3 * s2 + 1) * p0 + (s3 - 2 * s2 + s) * m0
            + (-2 * s3 + 3 * s2) * p1 + (s3 - s2) * m1)


class KeyTrack:
    """Ключі float або Vector з інтерполяцією Gamebryo."""

    def __init__(self, keys, interpolation, to_value):
        self.times = [float(k.time) for k in keys]
        self.values = [to_value(k.value) for k in keys]
        self.interp = int(interpolation)
        self.out_t, self.in_t = [], []
        n = len(keys)
        if self.interp == KEY_QUADRATIC:
            self.out_t = [to_value(k.forward) for k in keys]
            self.in_t = [to_value(k.backward) for k in keys]
        elif self.interp == KEY_TBC and n > 1:
            for i, k in enumerate(keys):
                t, b, c = (k.tbc.t, k.tbc.b, k.tbc.c) if getattr(k, "tbc", None) is not None else (0, 0, 0)
                p = self.values[i]
                prev = self.values[i - 1] if i > 0 else p
                nxt = self.values[i + 1] if i < n - 1 else p
                d_in, d_out = p - prev, nxt - p
                self.in_t.append(((1 - t) * (1 - c) * (1 + b)) / 2 * d_in + ((1 - t) * (1 + c) * (1 - b)) / 2 * d_out)
                self.out_t.append(((1 - t) * (1 + c) * (1 + b)) / 2 * d_in + ((1 - t) * (1 - c) * (1 - b)) / 2 * d_out)

    def __bool__(self):
        return bool(self.times)

    def eval(self, t):
        ts, vs = self.times, self.values
        if t <= ts[0]:
            return vs[0]
        if t >= ts[-1]:
            return vs[-1]
        i = bisect.bisect_right(ts, t) - 1
        t0, t1 = ts[i], ts[i + 1]
        s = (t - t0) / (t1 - t0) if t1 > t0 else 0.0
        if self.interp == KEY_CONST:
            return vs[i]
        if self.interp in (KEY_QUADRATIC, KEY_TBC) and self.out_t:
            return _hermite(vs[i], vs[i + 1], self.out_t[i], self.in_t[i + 1], s)
        return vs[i] + (vs[i + 1] - vs[i]) * s


def _vec(v):
    return Vector((v.x, v.y, v.z))


def _flt(v):
    return float(v)


class QuatTrack:
    def __init__(self, keys):
        self.times = [float(k.time) for k in keys]
        self.values = []
        prev = None
        for k in keys:
            q = quat_from_nif(k.value)
            if prev is not None and prev.dot(q) < 0:
                q.negate()
            self.values.append(q)
            prev = q

    def __bool__(self):
        return bool(self.times)

    def eval(self, t):
        ts, vs = self.times, self.values
        if t <= ts[0]:
            return vs[0].copy()
        if t >= ts[-1]:
            return vs[-1].copy()
        i = bisect.bisect_right(ts, t) - 1
        s = (t - ts[i]) / (ts[i + 1] - ts[i]) if ts[i + 1] > ts[i] else 0.0
        return vs[i].slerp(vs[i + 1], s)


class EulerTrack:
    def __init__(self, groups):
        self.axes = [KeyTrack(g.keys, g.interpolation, _flt) if g.num_keys else None for g in groups]

    def __bool__(self):
        return any(self.axes)

    def eval(self, t):
        ang = [a.eval(t) if a else 0.0 for a in self.axes]
        return Euler(ang, "XYZ").to_quaternion()


# B-сплайн

def _deboor(cps, u_norm, degree=3):
    """Обчислення затиснутого рівномірного B-сплайна (точки — список кортежів).

    NiBSplineBasis у Gamebryo — відкритий рівномірний вектор вузлів (кінцеві
    точки інтерполюються): у циклічного ідла перша й остання точки
    збігаються, як і потрібно для затиснутого сплайна.
    """
    n = len(cps)
    if n == 0:
        return None
    if n == 1:
        return list(cps[0])
    p = min(degree, n - 1)
    span_count = n - p
    knots = [0.0] * (p + 1) + [float(i) for i in range(1, span_count)] + [float(span_count)] * (p + 1)
    u = max(0.0, min(1.0, u_norm)) * span_count
    k = min(int(u), span_count - 1) + p  # індекс проміжку вузлів
    dim = len(cps[0])
    d = [list(cps[j + k - p]) for j in range(p + 1)]
    for r in range(1, p + 1):
        for j in range(p, r - 1, -1):
            i = j + k - p
            denom = knots[i + p + 1 - r] - knots[i]
            a = (u - knots[i]) / denom if denom != 0 else 0.0
            d[j] = [(1 - a) * d[j - 1][c] + a * d[j][c] for c in range(dim)]
    return d[p]


class BSplineChannel:
    def __init__(self, cps, start, stop):
        self.cps, self.start, self.stop = cps, float(start), float(stop)

    def __bool__(self):
        return bool(self.cps)

    def eval_raw(self, t):
        u = (t - self.start) / (self.stop - self.start) if self.stop > self.start else 0.0
        return _deboor(self.cps, u)


# Набір каналів кістки

class BoneChannels:
    """Функції переміщення / повороту / масштабу для одного керованого блоку."""

    def __init__(self):
        self.trans = None      # функція t -> Vector, або None
        self.rot = None        # функція t -> Quaternion
        self.scale = None      # функція t -> float
        self.static_t = None
        self.static_r = None
        self.static_s = None

    @property
    def animated(self):
        return any((self.trans, self.rot, self.scale))

    def local(self, t, rest_local: Matrix) -> Matrix:
        rt, rr, rs = rest_local.decompose()
        tr = self.trans(t) if self.trans else (self.static_t if self.static_t is not None else rt)
        ro = self.rot(t) if self.rot else (self.static_r if self.static_r is not None else rr)
        sc = self.scale(t) if self.scale else (self.static_s if self.static_s is not None else rs.x)
        return Matrix.LocRotScale(tr, ro, Vector((sc, sc, sc)))


def _static_from(ip, ch: BoneChannels):
    t = getattr(ip, "translation", None)
    if t is not None and is_valid_float(t.x):
        ch.static_t = Vector((t.x, t.y, t.z))
    r = getattr(ip, "rotation", None)
    if r is not None and is_valid_float(r.w) and is_valid_float(r.x):
        ch.static_r = quat_from_nif(r)
    s = getattr(ip, "scale", None)
    if s is not None and is_valid_float(s):
        ch.static_s = float(s)


def channels_for_interpolator(ip) -> BoneChannels:
    ch = BoneChannels()
    if ip is None:
        return ch
    cls = ip.__class__.__name__
    _static_from(ip, ch)

    if cls == "NiTransformInterpolator":
        td = ip.data
        if td is None:
            return ch
        if td.num_rotation_keys:
            if int(td.rotation_type) == KEY_XYZ:
                et = EulerTrack(td.xyz_rotations)
                if et:
                    ch.rot = et.eval
            else:
                qt = QuatTrack(td.quaternion_keys)
                if qt:
                    ch.rot = qt.eval
        if td.translations.num_keys:
            tt = KeyTrack(td.translations.keys, td.translations.interpolation, _vec)
            ch.trans = tt.eval
        if td.scales.num_keys:
            st = KeyTrack(td.scales.keys, td.scales.interpolation, _flt)
            ch.scale = st.eval

    elif cls in ("NiBSplineCompTransformInterpolator", "NiBSplineTransformInterpolator"):
        start, stop = ip.start_time, ip.stop_time
        tr = list(ip.get_translations() or [])
        ro = list(ip.get_rotations() or [])
        sc = list(ip.get_scales() or [])
        if tr:
            bt = BSplineChannel(tr, start, stop)
            ch.trans = lambda t, bt=bt: Vector(bt.eval_raw(t))
        if ro:
            br = BSplineChannel(ro, start, stop)
            ch.rot = lambda t, br=br: Quaternion(br.eval_raw(t)).normalized()
        if sc:
            bs = BSplineChannel([(x,) for x in sc], start, stop)
            ch.scale = lambda t, bs=bs: bs.eval_raw(t)[0]
    return ch


# Запис F-кривих (старі дії < 4.4 і дії зі слотами 4.4+ / 5.x)

class _FCurveSink:
    """Створює F-криві у старих діях (< 4.4) або в діях зі слотами (4.4+/5.x)."""

    def __init__(self, action, arm_obj):
        self.action = action
        self.bag = None
        try:
            from bpy_extras.anim_utils import action_ensure_channelbag_for_slot  # 4.4+
        except ImportError:
            action_ensure_channelbag_for_slot = None
        ad = arm_obj.animation_data or arm_obj.animation_data_create()
        ad.action = action
        if hasattr(action, "slots") and action_ensure_channelbag_for_slot is not None:
            slot = ad.action_slot
            if slot is None:
                slot = action.slots.new(id_type="OBJECT", name=arm_obj.name)
                ad.action_slot = slot
            self.bag = action_ensure_channelbag_for_slot(action, slot)

    def new(self, data_path, index, group):
        if self.bag is not None:
            grp = self.bag.groups.get(group) or self.bag.groups.new(group)
            fc = self.bag.fcurves.new(data_path, index=index)
            fc.group = grp
            return fc
        return self.action.fcurves.new(data_path, index=index, action_group=group)


def _all_fcurves(action):
    """F-криві дії в будь-якій версії Blender (зі слотами чи без)."""
    out = []
    for layer in getattr(action, "layers", []) or []:
        for strip in layer.strips:
            for bag in getattr(strip, "channelbags", []) or []:
                out += list(bag.fcurves)
    if not out and hasattr(action, "fcurves"):
        try:
            out = list(action.fcurves)
        except Exception:
            pass
    return out


def _write_curve(sink, data_path, index, group, frames, values):
    fc = sink.new(data_path, index, group)
    fc.keyframe_points.add(len(frames))
    flat = []
    for f, v in zip(frames, values):
        flat += (f, v)
    fc.keyframe_points.foreach_set("co", flat)
    for kp in fc.keyframe_points:
        kp.interpolation = "LINEAR"
    fc.update()


# Публічні функції

def _rest_locals(arm_obj):
    """{кістка: локальна матриця спокою NIF}, відновлена зі збереженого nif_world."""
    from .armature import bone_nif_world
    out = {}
    for b in arm_obj.data.bones:
        W = bone_nif_world(arm_obj, b.name)
        if b.parent is not None:
            Wp = bone_nif_world(arm_obj, b.parent.name)
            out[b.name] = Wp.inverted_safe() @ W
        else:
            out[b.name] = W
    return out


def load_sequences(filepath):
    from . import nif_parser
    data = nif_parser.load_kf(filepath)
    seqs = [r for r in data.roots if r.__class__.__name__ == "NiControllerSequence"]
    if not seqs:
        seqs = [b for b in data.blocks if b.__class__.__name__ == "NiControllerSequence"]
    if not seqs:
        raise ValueError("No NiControllerSequence found — not an animation file?")
    return seqs


def import_sequence(seq, arm_obj, warnings, in_place=False, frame_offset=1.0):
    """Створює Action Blender на arm_obj з однієї NiControllerSequence."""
    from .armature import get_correction

    scene = bpy.context.scene
    fps = scene.render.fps / scene.render.fps_base
    C = get_correction(arm_obj)
    C_inv = C.inverted_safe()
    rest_local = _rest_locals(arm_obj)

    name = decode(seq.name) or "Sequence"
    start, stop = float(seq.start_time), float(seq.stop_time)
    if not (stop > start):
        stop = start + 1.0 / fps
    accum = decode(getattr(seq, "target_name", b"")) or "Bip01"

    bones, missing = [], []
    arrow_bone, morphs, morph_n = None, [], {}
    from . import weapondyn
    for cb in seq.controlled_blocks:
        node = decode(cb.get_node_name()) if hasattr(cb, "get_node_name") else decode(cb.node_name)
        ctype = decode(cb.get_controller_type()) if hasattr(cb, "get_controller_type") else ""
        if ctype == "NiGeomMorpherController":
            # ваги морфів зброї (натяг лука): у KF без назв — за порядком блоків
            i = morph_n.get(node, 0)
            morph_n[node] = i + 1
            morphs.append((node, i, cb.interpolator))
            continue
        if ctype and ctype != "NiTransformController":
            continue
        if node == "ArrowBone" and node not in arm_obj.data.bones:
            arrow_bone = channels_for_interpolator(cb.interpolator)   # вузол лука, не скелета
            continue
        if node not in arm_obj.data.bones:
            if node.startswith("ArrowHelper"):            # допоміжні вузли лука
                continue
            if node.startswith("Bip01 Tail") and "Bip01 TailRoot" not in arm_obj.data.bones:
                continue      # спільні анімації мають хвіст для звіролюдей; людям він не потрібен
            missing.append(node)
            continue
        bones.append((node, channels_for_interpolator(cb.interpolator)))

    n_frames = int(math.floor((stop - start) * fps + 1e-6)) + 1
    times = [start + i / fps for i in range(n_frames)]
    if times[-1] < stop - 1e-6:
        times.append(stop)
    frames = [frame_offset + (t - start) * fps for t in times]

    action = bpy.data.actions.new(name)
    action.use_fake_user = True
    sink = _FCurveSink(action, arm_obj)

    for bone_name, ch in bones:
        L_rest = rest_local[bone_name]
        L_rest_inv = L_rest.inverted_safe()
        locs, rots, scales = [], [], []
        prev_q = None
        for t in times:
            L = ch.local(t, L_rest)
            if in_place and bone_name == accum:
                tr = L.to_translation()
                L = Matrix.Translation((L_rest.to_translation().x, L_rest.to_translation().y, tr.z)) @ L.to_3x3().to_4x4()
            basis = C @ L_rest_inv @ L @ C_inv
            loc, q, s = basis.decompose()
            if prev_q is not None and prev_q.dot(q) < 0:
                q.negate()
            prev_q = q
            locs.append(loc)
            rots.append(q)
            scales.append(s)

        pb = arm_obj.pose.bones[bone_name]
        pb.rotation_mode = "QUATERNION"
        base = f'pose.bones["{bone_name}"]'
        moves = max((l.length for l in locs), default=0) > 1e-4 or ch.trans is not None
        if moves:
            for i in range(3):
                _write_curve(sink, base + ".location", i, bone_name, frames, [l[i] for l in locs])
        for i in range(4):
            _write_curve(sink, base + ".rotation_quaternion", i, bone_name, frames, [q[i] for q in rots])
        if any(abs(s.x - 1) > 1e-4 for s in scales):
            for i in range(3):
                _write_curve(sink, base + ".scale", i, bone_name, frames, [s[i] for s in scales])

    # Лук: ArrowBone і ваги морфів — у властивості скелета (див. weapondyn)
    if arrow_bone is not None and arm_obj.get(weapondyn.ARROW_REST) is not None:
        r = list(arm_obj[weapondyn.ARROW_REST])
        L_rest = Matrix.Translation(r[0:3]) @ Quaternion(r[3:7]).to_matrix().to_4x4()
        locs, rots, prev_q = [], [], None
        for t in times:
            loc, q, _s = arrow_bone.local(t, L_rest).decompose()
            if prev_q is not None and prev_q.dot(q) < 0:
                q.negate()
            prev_q = q
            locs.append(loc)
            rots.append(q)
        for i in range(3):
            _write_curve(sink, f'["{weapondyn.ARROW_LOC}"]', i, "Bow", frames, [l[i] for l in locs])
        for i in range(4):
            _write_curve(sink, f'["{weapondyn.ARROW_ROT}"]', i, "Bow", frames, [q[i] for q in rots])
    for node, i, ip in morphs:
        prop = weapondyn.morph_prop(node, i)
        if prop not in arm_obj:
            continue
        data = getattr(ip, "data", None) if ip is not None else None
        keys = list(getattr(getattr(data, "data", None), "keys", None) or []) if data is not None else []
        if keys:
            _write_curve(sink, f'["{prop}"]', 0, "Bow",
                         [frame_offset + (float(k.time) - start) * fps for k in keys],
                         [float(k.value) for k in keys])
    # стріла в руці: між Attach і Release
    tk0 = getattr(seq, "text_keys", None)
    if tk0 is not None and weapondyn.NOCK_PROP in arm_obj:
        marks = {decode(k.value).strip().lower(): float(k.time) for k in tk0.text_keys}
        if "attach" in marks and "release" in marks and arrow_bone is not None:
            f = lambda t: frame_offset + (t - start) * fps
            fc = sink.new(f'["{weapondyn.NOCK_PROP}"]', 0, "Bow")
            pts = [(frames[0], 0.0), (f(marks["attach"]), 1.0), (f(marks["release"]), 0.0)]
            fc.keyframe_points.add(len(pts))
            for kp, (fr, v) in zip(fc.keyframe_points, pts):
                kp.co = (fr, v)
                kp.interpolation = "CONSTANT"
            fc.update()

    # Текстові ключі -> маркери пози ("start", "Enum: Left", "end", звуки/удари)
    tk = getattr(seq, "text_keys", None)
    if tk is not None and hasattr(action, "pose_markers"):
        for k in tk.text_keys:
            m = action.pose_markers.new(decode(k.value).strip())
            m.frame = int(round(frame_offset + (float(k.time) - start) * fps))

    if hasattr(action, "use_frame_range"):
        action.use_frame_range = True
        action.frame_start, action.frame_end = frames[0], frames[-1]
    action.use_cyclic = int(getattr(seq, "cycle_type", 2)) == 0
    action["nif_sequence"] = decode(seq.name)
    action["nif_cycle_type"] = int(getattr(seq, "cycle_type", 2))
    action["nif_priority"] = int(seq.controlled_blocks[0].priority) if seq.controlled_blocks else 0

    if missing:
        warnings.append(f"{name}: {len(missing)} animated node(s) not in '{arm_obj.name}': "
                        f"{', '.join(missing[:6])}{'...' if len(missing) > 6 else ''}")
    return action, (frames[0], frames[-1])


def import_kf_file(filepath, arm_obj, warnings, in_place=False):
    actions = []
    for seq in load_sequences(filepath):
        actions.append(import_sequence(seq, arm_obj, warnings, in_place=in_place))
    return actions


def kf_bone_names(filepath):
    names = []
    for seq in load_sequences(filepath):
        for cb in seq.controlled_blocks:
            names.append(decode(cb.get_node_name()) if hasattr(cb, "get_node_name") else decode(cb.node_name))
    return names
