"""Общие геометрические помощники, константы ориентиров, загрузка моделей, русский текст.

Экспортирует API, совместимый с играми (darts/jedi/emotions) и движком жестов.
"""
import math
import sys
import urllib.request
from pathlib import Path

MODEL_PATH = Path(__file__).with_name("hand_landmarker.task")

WRIST, THUMB_TIP, INDEX_TIP, MIDDLE_MCP, MIDDLE_TIP, RING_TIP, PINKY_TIP = 0, 4, 8, 9, 12, 16, 20
FINGERS = {"index": (6, 8), "middle": (10, 12), "ring": (14, 16), "pinky": (18, 20)}
FINGER_JOINTS = {"index": (5, 6, 7, 8), "middle": (9, 10, 11, 12),
                 "ring": (13, 14, 15, 16), "pinky": (17, 18, 19, 20)}
PALM_POINTS = (0, 5, 9, 13, 17)

PINCH_ON, PINCH_OFF = 0.28, 0.40   # 2D-пороги для игр (берутся из калибровки при запуске)

# Связи скелета: Tasks API, если доступен; иначе пусто (игры сами строят линии)
try:
    from mediapipe.tasks.python import vision
    CONNECTIONS = [(c.start, c.end) for c in vision.HandLandmarksConnections.HAND_CONNECTIONS]
except Exception:  # pragma: no cover
    CONNECTIONS = []


def ensure_model():
    if not MODEL_PATH.exists():
        from .config import Config
        print("Скачиваю модель MediaPipe hand_landmarker...")
        urllib.request.urlretrieve(Config.HAND_MODEL_URL, MODEL_PATH)


def dist(a, b):
    return math.hypot(a.x - b.x, a.y - b.y)


def d3(a, b):
    return math.dist(a, b)


def extended(lm, finger):
    """Палец разогнут (2D-проверка, используется в играх)."""
    pip, tip = FINGERS[finger]
    return dist(lm[WRIST], lm[tip]) > dist(lm[WRIST], lm[pip]) * 1.1


def bend(w, finger):
    """Суммарный изгиб двух суставов пальца по 3D-координатам, градусы (0 - прямой)."""
    a, b, c, d = (w[i] for i in FINGER_JOINTS[finger])
    total = 0.0
    for p, q, r in ((a, b, c), (b, c, d)):
        u = [q[k] - p[k] for k in range(3)]
        v = [r[k] - q[k] for k in range(3)]
        nu, nv = math.hypot(*u), math.hypot(*v)
        if nu > 1e-9 and nv > 1e-9:
            cos = sum(u[k] * v[k] for k in range(3)) / (nu * nv)
            total += math.degrees(math.acos(max(-1.0, min(1.0, cos))))
    return total


def straight(w, finger, max_bend):
    return bend(w, finger) < max_bend


def px_per_meter(lm, w, frame_size):
    """Сколько пикселей кадра в одном метре на расстоянии руки: из 3D-размера ладони."""
    fw, fh = frame_size
    img = [(p.x * fw, p.y * fh) for p in lm]
    return max(math.dist(img[0], img[9]) / (d3(w[0], w[9]) or 1e-6),
               math.dist(img[5], img[17]) / (d3(w[5], w[17]) or 1e-6))


def palm_center(lm, aspect=1.0):
    return (sum(lm[i].x for i in PALM_POINTS) / 5 * aspect, sum(lm[i].y for i in PALM_POINTS) / 5)


def palm_size(lm, aspect=1.0):
    return math.hypot((lm[0].x - lm[9].x) * aspect, lm[0].y - lm[9].y)


def quantile(xs, q):
    xs = sorted(xs)
    return xs[int(q * (len(xs) - 1))]


# ---------------- русский текст на кадре (cv2.putText кириллицу не умеет) ----------------

_fonts = {}
_FONT_CANDIDATES = ("segoeui.ttf", "arial.ttf", "DejaVuSans.ttf",
                    "LiberationSans-Regular.ttf", "Roboto-Regular.ttf")


def _font(size):
    from PIL import ImageFont
    if size not in _fonts:
        font = None
        for name in _FONT_CANDIDATES:
            try:
                font = ImageFont.truetype(name, size)
                break
            except OSError:
                continue
        _fonts[size] = font or ImageFont.load_default()
    return _fonts[size]


_sprites = {}


def _sprite(text, size):
    """Маска текста один раз: дальше кадры рисуются только numpy-блендингом.

    PIL-рендер на каждую метку каждый кадр стоил ~15 мс; маска кэшируется по
    (текст, размер), поэтому первая отрисовка платит за растеризацию, а все
    последующие - доли микросекунды.
    """
    import numpy as np
    from PIL import Image, ImageDraw
    key = (text, size)
    sprite = _sprites.get(key)
    if sprite is not None:
        return sprite
    font = _font(size)
    tw = int(font.getlength(text))
    w, h = max(1, tw + 2), size + 12
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).text((0, 2), text, font=font, fill=255)
    alpha = np.asarray(mask, dtype=np.float32)[..., None] / 255.0
    sprite = (alpha, 1.0 - alpha, tw, w, h)
    if len(_sprites) > 512:
        _sprites.clear()
    _sprites[key] = sprite
    return sprite


def draw_label(img, text, pos, size, color, anchor="left"):
    """Русская метка с кэшем масок (без обводки, как у панелей)."""
    import numpy as np
    alpha, inv, tw, w, h = _sprite(text, size)
    x, y = pos
    if anchor == "right":
        x -= tw
    elif anchor == "center":
        x -= tw // 2
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(img.shape[1], x + w), min(img.shape[0], y + h)
    if x1 <= x0 or y1 <= y0:
        return
    a = alpha[y0 - y:y1 - y, x0 - x:x1 - x]
    roi = img[y0:y1, x0:x1]
    col = np.array(color, dtype=np.float32)
    roi[:] = roi.astype(np.float32) * inv[y0 - y:y1 - y, x0 - x:x1 - x] + col * a + 0.5


def put_text(frame, lines, x0=10, y0=None, bottom=35):
    """[(текст, размер, (r, g, b))] -> рисует с переносом; без y0 блок ставится внизу."""
    import numpy as np
    from PIL import Image, ImageDraw
    width = frame.shape[1] - x0 - 10
    wrapped = []
    for text, size, color in lines:
        line = ""
        for word in text.split():
            test = f"{line} {word}".strip()
            if line and _font(size).getlength(test) > width:
                wrapped.append((line, size, color))
                line = word
            else:
                line = test
        wrapped.append((line, size, color))
    height = sum(size + 8 for _, size, _ in wrapped) + 8
    y0 = max(0, min(frame.shape[0] - bottom - height if y0 is None else y0, frame.shape[0] - height))
    region = frame[y0:y0 + height]
    img = Image.fromarray(np.ascontiguousarray(region[:, :, ::-1]))
    draw = ImageDraw.Draw(img)
    y = 4
    for text, size, color in wrapped:
        draw.text((x0, y), text, font=_font(size), fill=color, stroke_width=2, stroke_fill=(0, 0, 0))
        y += size + 8
    frame[y0:y0 + height] = np.array(img)[:, :, ::-1]


def is_windows():
    return sys.platform.startswith("win")
