"""Асинхронный многопоточный захват видео (из Linux-версии, единый для всех ОС).

- Интеллектуальный автопоиск камер (/dev/video*, V4L2/AVFoundation/DShow)
- Fallback в виртуальный демо-поток вместо аварийного завершения
- Hot-Plug Reconnect: физическая камера подхватывается на лету
- Нулевая задержка: буфер 1 кадр, свежий кадр всегда доступен
"""
import glob
import math
import sys
import threading
import time
from typing import Any, Optional, Tuple

import cv2
import numpy as np

from .config import Config


class ThreadedCamera:
    """Многопоточный захват видео с автопоиском и защитой от сбоев."""

    def __init__(self, camera_index: int = 0, width: int = 640, height: int = 480, target_fps: int = 30):
        self.requested_index = camera_index
        self.width = width
        self.height = height
        self.target_fps = target_fps

        self.cap: Optional[cv2.VideoCapture] = None
        self.is_synthetic: bool = False
        self.active_camera_id: Any = None

        self.latest_frame: Optional[np.ndarray] = None
        self.ret: bool = False
        self.running: bool = False
        self.lock = threading.Lock()
        self.thread: Optional[threading.Thread] = None
        self.start_time: float = time.time()

        self._initialize_camera()

    def _get_candidate_sources(self) -> list:
        candidates = [self.requested_index]

        if sys.platform.startswith("linux"):
            video_nodes = sorted(glob.glob("/dev/video*"))
            for node in video_nodes:
                try:
                    num = int(node.replace("/dev/video", ""))
                    if num not in candidates:
                        candidates.append(num)
                except ValueError:
                    pass
                if node not in candidates:
                    candidates.append(node)

        for idx in [0, 1, 2, 3, 4]:
            if idx not in candidates:
                candidates.append(idx)

        return candidates

    def _try_open_source(self, source: Any) -> Optional[cv2.VideoCapture]:
        if sys.platform.startswith("linux"):
            backends = [(cv2.CAP_V4L2, "V4L2"), (cv2.CAP_ANY, "ANY")]
        elif sys.platform == "darwin":
            backends = [(cv2.CAP_AVFOUNDATION, "AVFoundation"), (cv2.CAP_ANY, "ANY")]
        else:
            backends = [(cv2.CAP_DSHOW, "DShow"), (cv2.CAP_ANY, "ANY")]

        for backend_code, backend_name in backends:
            try:
                cap = cv2.VideoCapture(source, backend_code)
                if not cap.isOpened():
                    cap.release()
                    continue

                cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
                cap.set(cv2.CAP_PROP_FPS, self.target_fps)
                cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

                # MJPG устраняет ioctl-ошибки на многих UVC-камерах
                try:
                    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
                except Exception:
                    pass

                # Тестовое чтение: источник должен реально отдавать кадры
                for _ in range(2):
                    ret, frame = cap.read()
                    if ret and frame is not None and frame.size > 0:
                        print(f"OK: камера {source} подключена (бэкенд {backend_name}, "
                              f"{frame.shape[1]}x{frame.shape[0]})")
                        return cap
                    time.sleep(0.01)

                cap.release()
            except Exception:
                pass

        return None

    def _initialize_camera(self):
        print(f"Поиск активной веб-камеры (запрошен индекс {self.requested_index})...")
        for cand in self._get_candidate_sources():
            cap = self._try_open_source(cand)
            if cap is not None:
                self.cap = cap
                self.active_camera_id = cand
                self.is_synthetic = False
                return

        self.is_synthetic = True
        self.active_camera_id = "VIRTUAL_DEMO_STREAM"
        print("ВНИМАНИЕ: физическая веб-камера не найдена или занята другим приложением.")
        print("Включён режим виртуальной демонстрации (Demo Stream) - приложение полностью интерактивно.")
        print("Советы: закройте программы, использующие камеру; проверьте права доступа;")
        print(f"        укажите другой индекс: --camera 1")

    def is_opened(self) -> bool:
        """Всегда True: есть виртуальный fallback."""
        return True

    def _generate_demo_frame(self, t: float) -> np.ndarray:
        frame = np.full((self.height, self.width, 3), (24, 26, 32), dtype=np.uint8)

        for x in range(0, self.width, 40):
            cv2.line(frame, (x, 0), (x, self.height), (32, 35, 42), 1)
        for y in range(0, self.height, 40):
            cv2.line(frame, (0, y), (self.width, y), (32, 35, 42), 1)

        cv2.rectangle(frame, (10, 10), (self.width - 10, 48), (35, 40, 52), -1)
        cv2.rectangle(frame, (10, 10), (self.width - 10, 48), (0, 200, 255), 1)
        cv2.putText(frame, "РЕЖИМ ДЕМО-ПОТОКА (Камера недоступна или занята)", (20, 34),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.44, (0, 230, 255), 1, cv2.LINE_AA)

        cx = int(self.width / 2 + 120 * math.sin(t * 1.5))
        cy = int(self.height / 2 + 60 * math.sin(t * 3.0))

        cv2.circle(frame, (cx, cy), 28, (0, 220, 120), 2, cv2.LINE_AA)
        cv2.circle(frame, (cx, cy), 5, (255, 255, 255), -1, cv2.LINE_AA)
        cv2.putText(frame, "ВИРТУАЛЬНАЯ РУКА", (cx - 55, cy - 38),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.35, (0, 220, 120), 1, cv2.LINE_AA)
        cv2.putText(frame, "Ползунки справа и кнопки активны! Настраивайте мышью.", (30, self.height - 45),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.38, (160, 170, 185), 1, cv2.LINE_AA)

        return frame

    def start(self) -> "ThreadedCamera":
        self.running = True

        if not self.is_synthetic and self.cap is not None:
            ret, frame = self.cap.read()
            if ret and frame is not None:
                self.latest_frame = frame
                self.ret = True
            else:
                self.latest_frame = self._generate_demo_frame(0.0)
                self.ret = True
        else:
            self.latest_frame = self._generate_demo_frame(0.0)
            self.ret = True

        self.thread = threading.Thread(target=self._capture_worker, daemon=True)
        self.thread.start()
        return self

    def _capture_worker(self):
        last_reconnect_attempt = time.time()

        while self.running:
            now = time.time()

            if self.is_synthetic:
                demo_frame = self._generate_demo_frame(now - self.start_time)
                with self.lock:
                    self.latest_frame = demo_frame
                    self.ret = True

                # Каждые 3 секунды пробуем подключить реальную камеру (hot-plug)
                if now - last_reconnect_attempt > 3.0:
                    last_reconnect_attempt = now
                    cap = self._try_open_source(self.requested_index)
                    if cap is not None:
                        self.cap = cap
                        self.is_synthetic = False
                        self.active_camera_id = self.requested_index
                        print("Физическая камера обнаружена и подключена на лету!")

                time.sleep(1.0 / max(10, self.target_fps))
                continue

            if self.cap is not None and self.cap.isOpened():
                ret, frame = self.cap.read()
                if ret and frame is not None and frame.size > 0:
                    with self.lock:
                        self.latest_frame = frame
                        self.ret = True
                else:
                    time.sleep(0.005)
            else:
                time.sleep(0.02)

    def read(self) -> Tuple[bool, Optional[np.ndarray]]:
        """Мгновенно возвращает самый свежий кадр (0 мс задержки)."""
        with self.lock:
            if self.latest_frame is not None:
                return self.ret, self.latest_frame.copy()
            return False, None

    def release(self):
        self.running = False
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=0.5)
        if self.cap and self.cap.isOpened():
            try:
                self.cap.release()
            except Exception:
                pass

    @property
    def is_virtual(self) -> bool:
        return self.is_synthetic

    @property
    def camera_name(self) -> str:
        return str(self.active_camera_id) if self.active_camera_id is not None else "?"


def create_camera():
    """Фабрика камеры по настройкам конфигурации."""
    return ThreadedCamera(
        camera_index=Config.CAMERA_INDEX,
        width=Config.CAM_WIDTH,
        height=Config.CAM_HEIGHT,
        target_fps=Config.TARGET_FPS,
    )
