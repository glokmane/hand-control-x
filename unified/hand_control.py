"""Псевдоним пакета: игры из Windows-версии импортируют его как `hand_control`."""
import sys

import hand_control_x as _hx

sys.modules[__name__] = _hx
