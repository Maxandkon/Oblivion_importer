"""
Обгортка для читання NIF.

Розбирає PyFFI, вбудований у теку `vendor/pyffi/` аддону, тож нічого
встановлювати в Python Blender не треба.

PyFFI писався для Python 2 і викликає `time.clock()`, якого немає з Python 3.8;
підміняємо його під час імпорту.
"""

import os
import sys
import time
import warnings

# Латка time.clock — ДО імпорту pyffi:
# pyffi викликає його вже під час завантаження модуля.
if not hasattr(time, "clock"):
    time.clock = time.perf_counter

# Додаємо вбудований pyffi на початок sys.path, щоб наша копія мала
# перевагу над системною. Шлях відносний до цього файлу.
_VENDOR_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor")
if _VENDOR_DIR not in sys.path:
    sys.path.insert(0, _VENDOR_DIR)

# Docstring PyFFI містять «\ », на що Python 3.12 видає SyntaxWarning.
# Це нешкідливо, тож приглушуємо лише на час імпорту.
with warnings.catch_warnings():
    warnings.simplefilter("ignore", SyntaxWarning)
    try:
        from pyffi.formats.nif import NifFormat
    except ImportError as e:
        raise ImportError(
            f"Failed to load vendored PyFFI from {_VENDOR_DIR}.\n"
            f"This addon ships PyFFI inside vendor/pyffi/ — if that folder is\n"
            f"missing, the addon zip wasn't extracted correctly.\n"
            f"Underlying error: {e}"
        ) from e


# Підписи файлів Oblivion:
# - 0x14000004 = NIF 20.0.0.4 — більшість моделей Oblivion
# - 0x14000005 = NIF 20.0.0.5 — головний skeleton.nif і деякі інші
# user_version 11 відрізняє Oblivion від інших ігор Gamebryo
# з тією ж версією NIF.
SUPPORTED_VERSIONS = (0x14000004, 0x14000005)
OBLIVION_USER_VERSION = 11
# Частини обличчя з FaceGen (вуха, очі, рот, зуби, язик) — старіші
# файли NetImmerse/Gamebryo 10.x з user_version 0 або 10.
LEGACY_VERSIONS = (0x0A000100, 0x0A000102, 0x0A010000, 0x0A01006A, 0x0A020000)


def load_nif(filepath: str):
    """Читає NIF з диска. Повертає об'єкт Data pyffi.

    ValueError, якщо файл не є NIF Oblivion.
    """
    data = NifFormat.Data()
    with open(filepath, "rb") as f:
        data.read(f)

    if data.version in LEGACY_VERSIONS:
        return data
    if data.version not in SUPPORTED_VERSIONS:
        accepted = ", ".join(hex(v) for v in SUPPORTED_VERSIONS + LEGACY_VERSIONS)
        raise ValueError(
            f"NIF version {hex(data.version)} not supported. "
            f"This addon handles Oblivion NIFs only ({accepted})."
        )
    if data.user_version not in (OBLIVION_USER_VERSION, 10):
        raise ValueError(
            f"NIF user_version {data.user_version} not supported. "
            f"Expected {OBLIVION_USER_VERSION} (Oblivion). "
            f"Skyrim/Fallout files have user_version 12 or 34."
        )
    return data


def is_static_mesh(data) -> bool:
    """Евристика: True, якщо в NIF немає скіну й незнайомих контролерів."""
    for block in data.blocks:
        cls = block.__class__.__name__
        if cls == "NiSkinInstance":
            return False
        if cls in ("NiKeyframeController", "NiGeomMorpherController"):
            return False
    return True


def classify(data) -> str:
    """Класифікує NIF за вмістом.

    Повертає одне з:
    - "skeleton"   — лише кістки (skeleton.nif тощо)
    - "static"     — сітки без скіну / анімації / морфів
    - "skinned"    — є NiSkinInstance
    - "animated"   — NiKeyframeController без скіну
    - "morphed"    — NiGeomMorpherController (ключі форми)
    - "complex"    — кілька з наведених
    """
    has_shapes = False
    has_skin = False
    has_keyframes = False
    has_morphs = False
    for block in data.blocks:
        cls = block.__class__.__name__
        if cls in ("NiTriShape", "NiTriStrips"):
            has_shapes = True
        elif cls == "NiSkinInstance":
            has_skin = True
        elif cls == "NiKeyframeController":
            has_keyframes = True
        elif cls == "NiGeomMorpherController":
            has_morphs = True

    if not has_shapes:
        return "skeleton"
    flags = sum([has_skin, has_keyframes, has_morphs])
    if flags == 0:
        return "static"
    if flags > 1:
        return "complex"
    if has_skin:
        return "skinned"
    if has_keyframes:
        return "animated"
    return "morphed"


def iter_shapes(data):
    """Усі блоки NiTriShape і NiTriStrips файлу в порядку блоків; кожен стає окремою сіткою."""
    for block in data.blocks:
        cls = block.__class__.__name__
        if cls in ("NiTriShape", "NiTriStrips"):
            yield block


def load_kf(filepath: str):
    """Читає анімацію .kf (той самий контейнер, що й .nif).

    .kf Oblivion — 20.0.0.4 / user_version 10 або 11; відкидаємо лише файли
    явно з іншого покоління ігор.
    """
    data = NifFormat.Data()
    with open(filepath, "rb") as f:
        data.read(f)
    if data.version not in SUPPORTED_VERSIONS:
        raise ValueError(
            f"KF version {hex(data.version)} not supported (Oblivion uses "
            f"{', '.join(hex(v) for v in SUPPORTED_VERSIONS)}).")
    return data
