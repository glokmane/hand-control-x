"""Голосовое управление (офлайн, русский): из Windows-версии, опционально на любой ОС.

Голосовые команды управляют браузером и текстом на всех платформах;
на Windows добавляются системные команды (voice_windows) и Яндекс Музыка.
"""
from .voice_browser import (VoiceListener, VoiceExecutor, draw_voice_overlay, parse, ensure_vosk_model,
                            VOICE_WAKE, VOICE_SLEEP, VOSK_DIR)
from .ai_assistant import AIAssistant

__all__ = ["VoiceListener", "VoiceExecutor", "draw_voice_overlay", "parse", "ensure_vosk_model",
           "VOICE_WAKE", "VOICE_SLEEP", "VOSK_DIR", "AIAssistant"]
