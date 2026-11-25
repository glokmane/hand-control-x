"""Движок глубины (из macOS-версии): расстояние до руки, 3D-поза, Z-Push, радар.

1. Pinhole-масштаб ладони + cv2.solvePnP по 5 анатомическим суставам (0,5,9,13,17)
2. 1-Euro фильтры координат X/Y/Z
3. Воздушный клик Z-Push: скорость по Z <= -40 см/с (толчок к камере)
4. Зоны глубины close/optimal/far и автокомпенсация DPI по глубине
5. 3D-голографический радар (изометрический wireframe-фрустум)
"""
import math
import time
from typing import List, Optional, Tuple

import cv2
import numpy as np

from .filter import OneEuroFilter1D


class HandDepthData:
    """Пространственные данные глубины руки."""

    def __init__(self, z_cm: float, x_cm: float, y_cm: float, z_velocity: float,
                 is_z_push: bool, depth_zone: str, z_comp_multiplier: float,
                 rvec: Optional[np.ndarray] = None, tvec: Optional[np.ndarray] = None):
        self.z_cm = z_cm
        self.x_cm = x_cm
        self.y_cm = y_cm
        self.z_velocity = z_velocity
        self.is_z_push = is_z_push
        self.depth_zone = depth_zone          # 'close' | 'optimal' | 'far'
        self.z_comp_multiplier = z_comp_multiplier
        self.rvec = rvec
        self.tvec = tvec


class DepthEngine:
    def __init__(self, frame_w: int = 640, frame_h: int = 480,
                 reference_depth_cm: float = 50.0,
                 z_push_threshold: float = -40.0,
                 optimal_min: float = 32.0, optimal_max: float = 78.0):
        self.frame_w = frame_w
        self.frame_h = frame_h
        self.REFERENCE_DEPTH_CM = reference_depth_cm
        self.Z_PUSH_VEL_THRESHOLD = z_push_threshold
        self.DEPTH_OPTIMAL_MIN = optimal_min
        self.DEPTH_OPTIMAL_MAX = optimal_max

        # Анатомическая 3D-модель ладони в сантиметрах:
        # запястье + основания пальцев (указательный, средний, безымянный, мизинец)
        self.model_points_3d = np.array([
            [0.0, 0.0, 0.0],
            [-3.5, 9.5, 0.0],
            [-1.2, 10.2, 0.0],
            [1.2, 9.6, 0.0],
            [3.4, 8.5, 0.0],
        ], dtype=np.float64)
        self.mcp_indices = [0, 5, 9, 13, 17]

        # Матрица внутренних параметров камеры (FOV веб-камеры ~65 градусов)
        fx = 0.82 * frame_w
        self.camera_matrix = np.array([
            [fx, 0.0, frame_w / 2.0],
            [0.0, fx, frame_h / 2.0],
            [0.0, 0.0, 1.0],
        ], dtype=np.float64)
        self.dist_coeffs = np.zeros((4, 1), dtype=np.float64)
        self.filter_z = OneEuroFilter1D(min_cutoff=1.0, beta=0.03)
        self.filter_x = OneEuroFilter1D(min_cutoff=1.0, beta=0.03)
        self.filter_y = OneEuroFilter1D(min_cutoff=1.0, beta=0.03)

        self.prev_z = 50.0
        self.prev_time = time.time()
        self.z_velocity = 0.0
        self.z_push_cooldown_until = 0.0

        self.auto_dpi_depth_comp = True
        self.z_push_enabled = True

        self.grid_rows = 12
        self.grid_cols = 16

    def estimate(self, landmarks_px: List[Tuple[int, int]], palm_scale: float) -> HandDepthData:
        now = time.time()
        dt = max(0.001, now - self.prev_time)
        self.prev_time = now

        fx = self.camera_matrix[0, 0]
        fy = self.camera_matrix[1, 1]
        cx = self.camera_matrix[0, 2]
        cy = self.camera_matrix[1, 2]

        # 1. Pinhole-оценка: реальная ладонь ~9.28 см
        z_geom = (fx * 9.28) / max(10.0, float(palm_scale))

        # 2. solvePnP по 5 точкам
        z_pnp = z_geom
        x_cm = y_cm = 0.0
        rvec = tvec = None
        if len(landmarks_px) >= 21:
            try:
                img_pts = np.array([landmarks_px[i] for i in self.mcp_indices], dtype=np.float64)
                success, r_vec, t_vec = cv2.solvePnP(
                    self.model_points_3d, img_pts, self.camera_matrix, self.dist_coeffs,
                    flags=cv2.SOLVEPNP_ITERATIVE)
                if success:
                    raw_z = float(t_vec[2, 0])
                    if 15.0 <= raw_z <= 180.0:
                        z_pnp = raw_z
                        x_cm = float(t_vec[0, 0])
                        y_cm = float(t_vec[1, 0])
                        rvec, tvec = r_vec, t_vec
            except Exception:
                pass

        # 3. Взвешенное объединение PnP и геометрической модели + фильтр
        z_raw = 0.75 * z_pnp + 0.25 * z_geom
        z_clamped = max(18.0, min(140.0, z_raw))
        smooth_z = self.filter_z.filter(z_clamped, now)

        wrist_px = landmarks_px[0]
        calc_x = ((wrist_px[0] - cx) * smooth_z) / fx
        calc_y = ((wrist_px[1] - cy) * smooth_z) / fy
        smooth_x = self.filter_x.filter(calc_x, now)
        smooth_y = self.filter_y.filter(calc_y, now)

        # 4. Скорость по Z
        raw_vel = (smooth_z - self.prev_z) / dt
        self.z_velocity = 0.80 * self.z_velocity + 0.20 * raw_vel
        self.prev_z = smooth_z

        # 5. Z-Push: резкий толчок к камере = воздушный клик
        is_z_push = False
        if self.z_push_enabled and now > self.z_push_cooldown_until:
            if self.z_velocity <= self.Z_PUSH_VEL_THRESHOLD:
                is_z_push = True
                self.z_push_cooldown_until = now + 0.35

        # 6. Зона глубины
        if smooth_z < self.DEPTH_OPTIMAL_MIN:
            depth_zone = "close"
        elif smooth_z <= self.DEPTH_OPTIMAL_MAX:
            depth_zone = "optimal"
        else:
            depth_zone = "far"

        # 7. Автокомпенсация чувствительности: дальше рука - выше DPI
        if self.auto_dpi_depth_comp:
            z_comp_multiplier = max(0.65, min(1.65, smooth_z / self.REFERENCE_DEPTH_CM))
        else:
            z_comp_multiplier = 1.0

        return HandDepthData(
            z_cm=smooth_z, x_cm=smooth_x, y_cm=smooth_y,
            z_velocity=self.z_velocity, is_z_push=is_z_push,
            depth_zone=depth_zone, z_comp_multiplier=z_comp_multiplier,
            rvec=rvec, tvec=tvec)

    def render_3d_radar(self, depth_data: Optional[HandDepthData], w: int = 210, h: int = 95) -> np.ndarray:
        """Изометрический wireframe-фрустум с рукой в 3D-пространстве."""
        radar = np.full((h, w, 3), (16, 18, 22), dtype=np.uint8)
        cv2.rectangle(radar, (0, 0), (w - 1, h - 1), (45, 52, 65), 1, cv2.LINE_AA)

        # Ближняя (20 см) и дальняя (100 см) плоскости
        p_near_bl, p_near_br = (18, h - 10), (w - 18, h - 10)
        p_near_tl, p_near_tr = (18, 20), (w - 18, 20)
        p_far_bl, p_far_br = (48, h - 28), (w - 48, h - 28)
        p_far_tl, p_far_tr = (48, 32), (w - 48, 32)

        grid_col = (45, 55, 70)
        cv2.line(radar, p_near_bl, p_far_bl, grid_col, 1, cv2.LINE_AA)
        cv2.line(radar, p_near_br, p_far_br, grid_col, 1, cv2.LINE_AA)
        cv2.line(radar, p_near_tl, p_far_tl, grid_col, 1, cv2.LINE_AA)
        cv2.line(radar, p_near_tr, p_far_tr, grid_col, 1, cv2.LINE_AA)

        for z_plane, col in ((35, (60, 75, 95)), (50, (80, 110, 80)), (75, (60, 75, 95))):
            t = max(0.0, min(1.0, (z_plane - 20.0) / 80.0))
            y_floor = int(p_near_bl[1] * (1.0 - t) + p_far_bl[1] * t)
            x_left = int(p_near_bl[0] * (1.0 - t) + p_far_bl[0] * t)
            x_right = int(p_near_br[0] * (1.0 - t) + p_far_br[0] * t)
            cv2.line(radar, (x_left, y_floor), (x_right, y_floor), col, 1, cv2.LINE_AA)

        cv2.rectangle(radar, p_far_tl, p_far_br, (38, 44, 56), 1, cv2.LINE_AA)

        if depth_data is not None:
            z, x = depth_data.z_cm, depth_data.x_cm
            t_z = max(0.0, min(1.0, (z - 20.0) / 80.0))
            t_x = max(0.0, min(1.0, (x + 25.0) / 50.0))

            floor_y = int(p_near_bl[1] * (1.0 - t_z) + p_far_bl[1] * t_z)
            left_x = int(p_near_bl[0] * (1.0 - t_z) + p_far_bl[0] * t_z)
            right_x = int(p_near_br[0] * (1.0 - t_z) + p_far_br[0] * t_z)
            hand_floor_x = int(left_x + t_x * (right_x - left_x))

            hand_screen_y = floor_y - int(24 * (1.0 - 0.4 * t_z))
            hand_screen_x = hand_floor_x

            accent_col = {"close": (255, 200, 0), "optimal": (80, 230, 120), "far": (40, 140, 255)}[depth_data.depth_zone]

            cv2.ellipse(radar, (hand_floor_x, floor_y), (8, 3), 0, 0, 360, (20, 25, 32), -1, cv2.LINE_AA)
            cv2.line(radar, (hand_floor_x, floor_y), (hand_screen_x, hand_screen_y), (60, 70, 85), 1, cv2.LINE_AA)

            radius = int(8 * (1.0 - 0.45 * t_z))
            cv2.circle(radar, (hand_screen_x, hand_screen_y), radius + 2, (30, 35, 45), -1, cv2.LINE_AA)
            cv2.circle(radar, (hand_screen_x, hand_screen_y), radius, accent_col, -1, cv2.LINE_AA)
            cv2.circle(radar, (hand_screen_x, hand_screen_y), 2, (255, 255, 255), -1, cv2.LINE_AA)

            if depth_data.is_z_push:
                cv2.circle(radar, (hand_screen_x, hand_screen_y), radius + 6, (0, 240, 255), 2, cv2.LINE_AA)

        cv2.putText(radar, "3D MATRIX RADAR", (6, 12),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.28, (140, 150, 165), 1, cv2.LINE_AA)
        cv2.putText(radar, "20cm", (p_near_bl[0], p_near_bl[1] + 8),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.24, (100, 110, 120), 1, cv2.LINE_AA)
        cv2.putText(radar, "100cm", (p_far_br[0] - 14, p_far_br[1] + 8),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.24, (100, 110, 120), 1, cv2.LINE_AA)

        return radar
