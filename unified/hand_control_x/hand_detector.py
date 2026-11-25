"""Детектор рук: MediaPipe Tasks API (Windows-движок) + аналитика кисти (macOS HandData).

Tasks API даёт world-landmarks в метрах - без них невозможна DPI-семантика курсора.
HandData вычисляет составной масштаб ладони, анатомический центроид (5 пястных суставов,
неподвижных при щипках) и состояние разогнутости пальцев.
"""
import math
from typing import List, Optional, Tuple

import cv2
import mediapipe as mp

from .common import ensure_model, MODEL_PATH
from .config import Config

BaseOptions = mp.tasks.BaseOptions
vision = mp.tasks.vision


class HandData:
    """Вычисленные параметры одной руки."""

    def __init__(self, landmarks_px, landmarks_norm, handedness: str, lm=None, wlm=None):
        self.landmarks_px = landmarks_px          # [(x, y), ...] в пикселях кадра (сглаженные)
        self.landmarks_norm = landmarks_norm      # [(x, y, z), ...] нормализованные (сглаженные)
        self.handedness = handedness              # "Right" / "Left"
        self.lm = lm                              # сырые ориентиры MediaPipe (объекты с .x/.y/.z)
        self.wlm = wlm                            # сырые world-ориентиры в метрах (для DPI-семантики)
        self.is_cached = False                    # True = кадр удержания после потери руки

        p0, p9, p5, p17 = (landmarks_px[0], landmarks_px[9], landmarks_px[5], landmarks_px[17])
        height_scale = math.hypot(p9[0] - p0[0], p9[1] - p0[1])
        width_scale = math.hypot(p17[0] - p5[0], p17[1] - p5[1])
        # Комбинация высоты и ширины ладони: устойчиво к наклону руки от/к камере
        self.palm_scale = max(5.0, 0.60 * height_scale + 0.40 * width_scale)

        mcp_indices = [0, 5, 9, 13, 17]
        self.palm_center = (int(sum(landmarks_px[i][0] for i in mcp_indices) / 5.0),
                            int(sum(landmarks_px[i][1] for i in mcp_indices) / 5.0))
        self.palm_center_norm = (sum(landmarks_norm[i][0] for i in mcp_indices) / 5.0,
                                 sum(landmarks_norm[i][1] for i in mcp_indices) / 5.0)

        self.fingers_up = self._detect_fingers_up()

        xs = [p[0] for p in landmarks_px]
        ys = [p[1] for p in landmarks_px]
        self.bbox = (min(xs), min(ys), max(xs), max(ys))

    def get_norm_distance(self, idx1: int, idx2: int) -> float:
        """3D-взвешенное нормализованное расстояние между точками: учитывает глубину (z)."""
        p1, p2 = self.landmarks_px[idx1], self.landmarks_px[idx2]
        dx, dy = p1[0] - p2[0], p1[1] - p2[1]
        dz = (self.landmarks_norm[idx1][2] - self.landmarks_norm[idx2][2]) * self.palm_scale * 1.2
        return math.sqrt(dx * dx + dy * dy + dz * dz) / self.palm_scale

    def _detect_fingers_up(self) -> List[bool]:
        """Радиальное расстояние запястье->кончик против запястье->PIP. Инвариантно к наклону."""
        w0 = self.landmarks_px[0]
        up = []

        dist_tip = math.hypot(self.landmarks_px[4][0] - self.landmarks_px[17][0],
                              self.landmarks_px[4][1] - self.landmarks_px[17][1])
        dist_ip = math.hypot(self.landmarks_px[3][0] - self.landmarks_px[17][0],
                             self.landmarks_px[3][1] - self.landmarks_px[17][1])
        up.append(dist_tip > dist_ip * 1.1)

        for tip_idx, pip_idx in ((8, 6), (12, 10), (16, 14), (20, 18)):
            dist_tip = math.hypot(self.landmarks_px[tip_idx][0] - w0[0], self.landmarks_px[tip_idx][1] - w0[1])
            dist_pip = math.hypot(self.landmarks_px[pip_idx][0] - w0[0], self.landmarks_px[pip_idx][1] - w0[1])
            up.append(dist_tip > dist_pip * 1.08)

        return up


class HandDetector:
    """Tasks API + временное сглаживание + буфер удержания при смазе движения."""

    def __init__(self,
                 max_hands: int = Config.NUM_HANDS,
                 detection_conf: float = Config.MIN_DETECTION_CONF,
                 presence_conf: float = Config.MIN_PRESENCE_CONF,
                 tracking_conf: float = Config.MIN_TRACKING_CONF):
        ensure_model()
        options = vision.HandLandmarkerOptions(
            # буфер вместо пути: MediaPipe не всегда открывает файлы по путям с кириллицей
            base_options=BaseOptions(model_asset_buffer=MODEL_PATH.read_bytes()),
            running_mode=vision.RunningMode.VIDEO,
            num_hands=max_hands,
            min_hand_detection_confidence=detection_conf,
            min_hand_presence_confidence=presence_conf,
            min_tracking_confidence=tracking_conf,
        )
        self.landmarker = vision.HandLandmarker.create_from_options(options)
        self.last_timestamp_ms = -1

        self.prev_landmarks_px: Optional[List[Tuple[float, float]]] = None
        self.prev_landmarks_norm: Optional[List[Tuple[float, float, float]]] = None

        self.last_valid_hand: Optional[HandData] = None
        self.lost_frames_count = 0

    def process_frame(self, frame_bgr, timestamp_ms: int) -> List[HandData]:
        img_h, img_w, _ = frame_bgr.shape
        frame_rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
        mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=frame_rgb)

        result = self.landmarker.detect_for_video(mp_image, timestamp_ms)
        detected_hands = []

        if result.hand_landmarks:
            self.lost_frames_count = 0
            world_lms = result.hand_world_landmarks or [None] * len(result.hand_landmarks)
            for i, hand_lms in enumerate(result.hand_landmarks):
                handedness = "Right"
                if result.handedness and i < len(result.handedness):
                    handedness = result.handedness[i][0].category_name

                curr_px = [(lm.x * img_w, lm.y * img_h) for lm in hand_lms]
                curr_norm = [(lm.x, lm.y, lm.z) for lm in hand_lms]
                wlm = world_lms[i]

                alpha = Config.LANDMARK_SMOOTHING
                if self.prev_landmarks_px is not None and len(self.prev_landmarks_px) == 21:
                    smooth_px = [(int(alpha * cx + (1.0 - alpha) * px), int(alpha * cy + (1.0 - alpha) * py))
                                 for (cx, cy), (px, py) in zip(curr_px, self.prev_landmarks_px)]
                    smooth_norm = [(alpha * cx + (1.0 - alpha) * px, alpha * cy + (1.0 - alpha) * py,
                                    alpha * cz + (1.0 - alpha) * pz)
                                   for (cx, cy, cz), (px, py, pz) in zip(curr_norm, self.prev_landmarks_norm)]
                    self.prev_landmarks_px = [(p[0], p[1]) for p in smooth_px]
                    self.prev_landmarks_norm = smooth_norm
                    hand_data = HandData(smooth_px, smooth_norm, handedness, hand_lms, wlm)
                else:
                    self.prev_landmarks_px = [(p[0], p[1]) for p in curr_px]
                    self.prev_landmarks_norm = curr_norm
                    hand_data = HandData([(int(p[0]), int(p[1])) for p in curr_px], curr_norm, handedness,
                                         hand_lms, wlm)

                self.last_valid_hand = hand_data
                detected_hands.append(hand_data)
        else:
            self.lost_frames_count += 1
            if self.last_valid_hand is not None and self.lost_frames_count <= Config.HAND_LOST_GRACE_FRAMES:
                self.last_valid_hand.is_cached = True
                detected_hands.append(self.last_valid_hand)
            else:
                self.prev_landmarks_px = None
                self.prev_landmarks_norm = None
                self.last_valid_hand = None

        return detected_hands

    def close(self):
        try:
            self.landmarker.close()
        except Exception:
            pass
