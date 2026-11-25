"""Кросс-платформенный контроллер мыши и клавиатуры.

macOS  - нативный Quartz CGEvent (пиксельный скролл, флаги клавиш) + pyautogui fallback
Linux  - pynput (X11/Xwayland с автоопределением DISPLAY) + pyautogui fallback
Windows- pyautogui (курсорный движок сам следит за позицией)

Все методы защищены от сбоев: бэкенд отвалился - переходим на следующий.
"""
import math
import os
import sys
import time
import types
from typing import Optional, Tuple

from .config import Config

# --- Защита от падения mouseinfo из-за требования tkinter (Arch Linux) ---
if sys.platform.startswith("linux") and "mouseinfo" not in sys.modules:
    dummy_mouseinfo = types.ModuleType("mouseinfo")
    dummy_mouseinfo.position = lambda: (0, 0)
    dummy_mouseinfo.size = lambda: (1920, 1080)
    dummy_mouseinfo.MouseInfoWindow = None
    dummy_mouseinfo.mouseInfo = lambda: None
    sys.modules["mouseinfo"] = dummy_mouseinfo


def _detect_linux_display():
    if not sys.platform.startswith("linux"):
        return
    if not os.environ.get("XAUTHORITY"):
        try:
            import glob
            uid = os.getuid()
            mutter_auths = glob.glob(f"/run/user/{uid}/.mutter-Xwaylandauth*")
            if mutter_auths:
                os.environ["XAUTHORITY"] = mutter_auths[0]
            elif os.path.exists(os.path.expanduser("~/.Xauthority")):
                os.environ["XAUTHORITY"] = os.path.expanduser("~/.Xauthority")
        except Exception:
            pass

    candidates = []
    if os.environ.get("DISPLAY"):
        candidates.append(os.environ["DISPLAY"])
    for num in [0, 1, 2]:
        d = f":{num}"
        if d not in candidates and os.path.exists(f"/tmp/.X11-unix/X{num}"):
            candidates.append(d)
    for d in [":0", ":1"]:
        if d not in candidates:
            candidates.append(d)

    for d in candidates:
        try:
            from Xlib import display
            test_d = display.Display(d)
            test_d.close()
            os.environ["DISPLAY"] = d
            return
        except Exception:
            continue
    os.environ["DISPLAY"] = ":0"


_detect_linux_display()

# --- Quartz (macOS) ---
QUARTZ_AVAILABLE = False
if Config.IS_MAC:
    try:
        import Quartz.CoreGraphics as CG
        QUARTZ_AVAILABLE = True
    except ImportError:
        QUARTZ_AVAILABLE = False

# --- pynput (Linux) ---
PYNPUT_MOUSE_AVAILABLE = PYNPUT_KB_AVAILABLE = False
pynput_mouse = pynput_kb = pynput_button = pynput_key = None
if Config.IS_LINUX:
    try:
        from pynput.mouse import Controller as PynputMouse, Button
        from pynput.keyboard import Controller as PynputKb, Key
        pynput_mouse = PynputMouse()
        pynput_kb = PynputKb()
        pynput_button, pynput_key = Button, Key
        _ = pynput_mouse.position
        PYNPUT_MOUSE_AVAILABLE = True
        PYNPUT_KB_AVAILABLE = True
    except BaseException:
        pass

# --- PyAutoGUI (все платформы, fallback) ---
PYAUTOGUI_AVAILABLE = False
try:
    import pyautogui
    pyautogui.PAUSE = 0.0
    pyautogui.FAILSAFE = False
    PYAUTOGUI_AVAILABLE = True
except BaseException:
    pyautogui = None


class MouseController:
    """Управление курсором, кликами, перетаскиванием, скроллом и зумом."""

    def __init__(self):
        self.screen_width, self.screen_height = self._detect_screen_size()
        self.is_quartz = QUARTZ_AVAILABLE
        self.is_dragging = False
        self.last_pos = (int(self.screen_width / 2), int(self.screen_height / 2))
        self.frozen_pos: Optional[Tuple[int, int]] = None
        self.freeze_until_time: float = 0.0

        # Виртуальные коды клавиш macOS: 24 '=', 27 '-', 29 '0'
        self.VK_EQUAL, self.VK_MINUS, self.VK_ZERO = 24, 27, 29

        backend = ("Quartz" if self.is_quartz else
                   "pynput" if PYNPUT_MOUSE_AVAILABLE else
                   "PyAutoGUI" if PYAUTOGUI_AVAILABLE else "Virtual")
        print(f"Мышь: экран {self.screen_width}x{self.screen_height}, бэкенд [{backend}]")

    def _detect_screen_size(self) -> Tuple[int, int]:
        if Config.IS_LINUX:
            try:
                from Xlib import display
                d = display.Display()
                s = d.screen()
                w, h = s.width_in_pixels, s.height_in_pixels
                if w > 100 and h > 100:
                    return w, h
            except BaseException:
                pass
        if PYAUTOGUI_AVAILABLE:
            try:
                w, h = pyautogui.size()
                if w > 100 and h > 100:
                    return w, h
            except BaseException:
                pass
        return 1920, 1080

    # ---------------- позиция ----------------

    def position(self) -> Tuple[int, int]:
        try:
            if PYNPUT_MOUSE_AVAILABLE:
                return pynput_mouse.position
            if PYAUTOGUI_AVAILABLE:
                return pyautogui.position()
        except BaseException:
            pass
        return self.last_pos

    def freeze(self, duration_ms: int = 100):
        """Временно фиксирует позицию курсора (момент клика)."""
        self.frozen_pos = self.last_pos
        self.freeze_until_time = time.time() + (duration_ms / 1000.0)

    def move_to(self, x: float, y: float):
        now = time.time()
        if now < self.freeze_until_time and self.frozen_pos is not None:
            target_x, target_y = self.frozen_pos
        else:
            self.frozen_pos = None
            if not math.isfinite(x):
                x = self.last_pos[0]
            if not math.isfinite(y):
                y = self.last_pos[1]
            target_x = max(0, min(int(x), self.screen_width - 1))
            target_y = max(0, min(int(y), self.screen_height - 1))

        self.last_pos = (target_x, target_y)

        if self.is_quartz:
            try:
                pt = CG.CGPoint(target_x, target_y)
                if self.is_dragging:
                    event = CG.CGEventCreateMouseEvent(None, CG.kCGEventLeftMouseDragged, pt, CG.kCGMouseButtonLeft)
                else:
                    event = CG.CGEventCreateMouseEvent(None, CG.kCGEventMouseMoved, pt, CG.kCGMouseButtonLeft)
                if event is not None:
                    CG.CGEventPost(CG.kCGHIDEventTap, event)
                    return
            except Exception:
                pass

        if PYNPUT_MOUSE_AVAILABLE:
            try:
                pynput_mouse.position = (target_x, target_y)
                return
            except BaseException:
                pass

        if PYAUTOGUI_AVAILABLE:
            try:
                if self.is_dragging:
                    pyautogui.dragTo(target_x, target_y, button="left")
                else:
                    pyautogui.moveTo(target_x, target_y)
            except BaseException:
                pass

    # ---------------- клики ----------------

    def left_click(self):
        x, y = self.last_pos
        if self.is_quartz:
            try:
                pt = CG.CGPoint(x, y)
                down = CG.CGEventCreateMouseEvent(None, CG.kCGEventLeftMouseDown, pt, CG.kCGMouseButtonLeft)
                up = CG.CGEventCreateMouseEvent(None, CG.kCGEventLeftMouseUp, pt, CG.kCGMouseButtonLeft)
                if down and up:
                    CG.CGEventPost(CG.kCGHIDEventTap, down)
                    time.sleep(0.01)
                    CG.CGEventPost(CG.kCGHIDEventTap, up)
                    return
            except Exception:
                pass
        if PYNPUT_MOUSE_AVAILABLE:
            try:
                pynput_mouse.position = (x, y)
                pynput_mouse.click(pynput_button.left, 1)
                return
            except BaseException:
                pass
        if PYAUTOGUI_AVAILABLE:
            try:
                pyautogui.click(x, y, button="left")
            except BaseException:
                pass

    def right_click(self):
        x, y = self.last_pos
        if self.is_quartz:
            try:
                pt = CG.CGPoint(x, y)
                down = CG.CGEventCreateMouseEvent(None, CG.kCGEventRightMouseDown, pt, CG.kCGMouseButtonRight)
                up = CG.CGEventCreateMouseEvent(None, CG.kCGEventRightMouseUp, pt, CG.kCGMouseButtonRight)
                if down and up:
                    CG.CGEventPost(CG.kCGHIDEventTap, down)
                    time.sleep(0.01)
                    CG.CGEventPost(CG.kCGHIDEventTap, up)
                    return
            except Exception:
                pass
        if PYNPUT_MOUSE_AVAILABLE:
            try:
                pynput_mouse.position = (x, y)
                pynput_mouse.click(pynput_button.right, 1)
                return
            except BaseException:
                pass
        if PYAUTOGUI_AVAILABLE:
            try:
                pyautogui.click(x, y, button="right")
            except BaseException:
                pass

    def double_click(self):
        x, y = self.last_pos
        if PYNPUT_MOUSE_AVAILABLE:
            try:
                pynput_mouse.position = (x, y)
                pynput_mouse.click(pynput_button.left, 2)
                return
            except BaseException:
                pass
        if PYAUTOGUI_AVAILABLE:
            try:
                pyautogui.doubleClick(x, y)
            except BaseException:
                pass

    def start_drag(self):
        if self.is_dragging:
            return
        self.is_dragging = True
        x, y = self.last_pos
        if self.is_quartz:
            try:
                pt = CG.CGPoint(x, y)
                down = CG.CGEventCreateMouseEvent(None, CG.kCGEventLeftMouseDown, pt, CG.kCGMouseButtonLeft)
                if down:
                    CG.CGEventPost(CG.kCGHIDEventTap, down)
                    return
            except Exception:
                pass
        if PYNPUT_MOUSE_AVAILABLE:
            try:
                pynput_mouse.press(pynput_button.left)
                return
            except BaseException:
                pass
        if PYAUTOGUI_AVAILABLE:
            try:
                pyautogui.mouseDown(button="left")
            except BaseException:
                pass

    def stop_drag(self):
        if not self.is_dragging:
            return
        self.is_dragging = False
        x, y = self.last_pos
        if self.is_quartz:
            try:
                pt = CG.CGPoint(x, y)
                up = CG.CGEventCreateMouseEvent(None, CG.kCGEventLeftMouseUp, pt, CG.kCGMouseButtonLeft)
                if up:
                    CG.CGEventPost(CG.kCGHIDEventTap, up)
                    return
            except Exception:
                pass
        if PYNPUT_MOUSE_AVAILABLE:
            try:
                pynput_mouse.release(pynput_button.left)
                return
            except BaseException:
                pass
        if PYAUTOGUI_AVAILABLE:
            try:
                pyautogui.mouseUp(button="left")
            except BaseException:
                pass

    # ---------------- скролл и зум ----------------

    def scroll(self, delta_y: float, delta_x: float = 0.0):
        if not math.isfinite(delta_y):
            return
        dy = int(delta_y)
        if dy == 0:
            return

        if self.is_quartz:
            try:
                # kCGScrollEventUnitPixel = плавный трекпад-скролл
                event = CG.CGEventCreateScrollWheelEvent(None, CG.kCGScrollEventUnitPixel, 1, dy)
                if event is not None:
                    CG.CGEventPost(CG.kCGHIDEventTap, event)
                    return
            except Exception:
                pass
        if PYNPUT_MOUSE_AVAILABLE:
            try:
                pynput_mouse.scroll(0, 1 if dy > 0 else -1)
                return
            except BaseException:
                pass
        if PYAUTOGUI_AVAILABLE:
            try:
                clicks = int(dy / 8.0)
                if clicks == 0:
                    clicks = 1 if dy > 0 else -1
                pyautogui.scroll(clicks)
            except BaseException:
                pass

    def _hotkey(self, keycode: Optional[int], flags: tuple, *names: str):
        """Quartz-комбинация по виртуальному коду; иначе pyautogui.hotkey."""
        if self.is_quartz and keycode is not None:
            try:
                mask = 0
                for f in flags:
                    mask |= f
                down = CG.CGEventCreateKeyboardEvent(None, keycode, True)
                up = CG.CGEventCreateKeyboardEvent(None, keycode, False)
                if down and up:
                    CG.CGEventSetFlags(down, mask)
                    CG.CGEventSetFlags(up, mask)
                    CG.CGEventPost(CG.kCGHIDEventTap, down)
                    time.sleep(0.01)
                    CG.CGEventPost(CG.kCGHIDEventTap, up)
                    return
            except Exception:
                pass
        if PYAUTOGUI_AVAILABLE:
            try:
                pyautogui.hotkey(*names)
            except BaseException:
                pass

    def zoom_in(self):
        self._hotkey(self.VK_EQUAL, (CG.kCGEventFlagMaskCommand,) if self.is_quartz else (),
                     *(["command", "="] if Config.IS_MAC else ["ctrl", "="]))

    def zoom_out(self):
        self._hotkey(self.VK_MINUS, (CG.kCGEventFlagMaskCommand,) if self.is_quartz else (),
                     *(["command", "-"] if Config.IS_MAC else ["ctrl", "-"]))

    def zoom_reset(self):
        self._hotkey(self.VK_ZERO, (CG.kCGEventFlagMaskCommand,) if self.is_quartz else (),
                     *(["command", "0"] if Config.IS_MAC else ["ctrl", "0"]))

    def ctrl_scroll(self, amount: int):
        """Ctrl+колесо (двуручный зум): пиксельный скролл с зажатым Ctrl."""
        if self.is_quartz:
            try:
                ctrl_down = CG.CGEventCreateKeyboardEvent(None, 59, True)   # kVK_Control = 59
                ctrl_up = CG.CGEventCreateKeyboardEvent(None, 59, False)
                scroll_ev = CG.CGEventCreateScrollWheelEvent(None, CG.kCGScrollEventUnitPixel, 1, amount)
                if ctrl_down and ctrl_up and scroll_ev is not None:
                    CG.CGEventPost(CG.kCGHIDEventTap, ctrl_down)
                    CG.CGEventPost(CG.kCGHIDEventTap, scroll_ev)
                    CG.CGEventPost(CG.kCGHIDEventTap, ctrl_up)
                    return
            except Exception:
                pass
        if PYAUTOGUI_AVAILABLE:
            try:
                pyautogui.keyDown("command" if Config.IS_MAC else "ctrl")
                pyautogui.scroll(int(amount / 8) or (1 if amount > 0 else -1))
                pyautogui.keyUp("command" if Config.IS_MAC else "ctrl")
            except BaseException:
                pass
