"""Голосовое управление (офлайн, русский, Vosk) — из Windows-версии, кроссплатформенно.

Голос слушает только после обращения по имени: "Сатору Годжо" (или "прибыл Годжо Сатору")
- команды и ИИ включены, "Годжо Сатору" - выключены. Без обращения распознанные фразы
игнорируются; после 60 секунд тишины ассистент сам засыпает. Управление браузером,
текстом, музыкой и ИИ; на Windows добавляются команды самой системы (voice_windows:
программы, окна, громкость, яркость).
"""
import difflib
import json
import os
import queue
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
import zipfile
from pathlib import Path

from ..common import is_windows
from ..config import Config

try:
    import pyautogui
except ImportError:
    pyautogui = None

try:
    import pyperclip
except ImportError:
    pyperclip = None

try:
    import pygetwindow
except ImportError:
    pygetwindow = None

try:
    from .yandex_music import SEEK_DEFAULT, YandexMusic, fmt
except ImportError:
    YandexMusic, fmt = None, lambda v: str(v)
    SEEK_DEFAULT = 30

VOSK_MODEL_NAME = "vosk-model-small-ru-0.22"
VOSK_EN_MODEL_NAME = "vosk-model-small-en-us-0.15"   # для английских и смешанных фраз
# Vosk не открывает модель по пути с кириллицей - кладём в LOCALAPPDATA (Windows) или ~/.cache
VOSK_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".cache")) / "vosk"
VOICE_MIN_CONF = 0.5
VOICE_WAKE = "сатору годжо"     # включает голос и ИИ
VOICE_SLEEP = "годжо сатору"    # выключает ("печать")
SLEEP_PHRASES = (("годжо", "сатору"), ("годжо", "молчи"), ("годжо", "спи"),
                 ("годжо", "стоп"), ("сатору", "молчи"), ("компьютер", "молчи"))

BROWSER_EXES = {"zen.exe", "firefox.exe", "chrome.exe", "msedge.exe", "browser.exe", "opera.exe", "brave.exe",
                "vivaldi.exe", "arc.exe", "librewolf.exe", "waterfox.exe", "floorp.exe", "chromium.exe",
                "thorium.exe"}
BROWSER_TITLES = ("Chrome", "Edge", "Firefox", "Zen", "Opera", "Яндекс", "Yandex", "Brave", "Vivaldi", "Chromium")
OWN_WINDOWS = ("AIR MOUSE", "Hand Control")

SITES = {
    "ютуб": "youtube.com", "ютюб": "youtube.com", "гугл": "google.com", "яндекс": "ya.ru",
    "вконтакте": "vk.com", "вк": "vk.com", "контакт": "vk.com", "википедия": "ru.wikipedia.org",
    "википедию": "ru.wikipedia.org", "вики": "ru.wikipedia.org", "почта": "mail.google.com",
    "почту": "mail.google.com", "джимейл": "mail.google.com", "телеграм": "web.telegram.org",
    "телеграмм": "web.telegram.org", "переводчик": "translate.google.com", "карты": "yandex.ru/maps",
    "гитхаб": "github.com", "чат гпт": "chatgpt.com", "кинопоиск": "kinopoisk.ru", "озон": "ozon.ru",
    "вайлдберриз": "wildberries.ru", "авито": "avito.ru", "погода": "yandex.ru/pogoda",
    "яндекс музыка": "music.yandex.ru", "яндекс музыку": "music.yandex.ru", "музыка": "music.yandex.ru",
    "музыку": "music.yandex.ru",
    # английские названия (Vosk пишет "you tube" двумя словами)
    "youtube": "youtube.com", "you tube": "youtube.com", "yt": "youtube.com",
    "google": "google.com", "yandex": "ya.ru", "vk": "vk.com", "vkontakte": "vk.com",
    "wikipedia": "en.wikipedia.org", "gmail": "mail.google.com", "mail": "mail.google.com",
    "telegram": "web.telegram.org", "translate": "translate.google.com", "maps": "google.com/maps",
    "github": "github.com", "chatgpt": "chatgpt.com", "spotify": "open.spotify.com",
    "weather": "yandex.ru/pogoda", "music": "music.yandex.ru",
}
MUSIC_PHRASES = {
    "next": ["следующий трек", "следующая песня", "следующую песню", "следующий", "переключи трек",
             "другой трек", "другую песню",
             "next track", "next song", "next", "skip track", "skip song"],
    "prev": ["предыдущий трек", "предыдущая песня", "предыдущую песню", "прошлый трек", "прошлая песня",
             "прошлую песню", "верни трек",
             "previous track", "previous song", "prev track", "last track"],
    "pause": ["останови музыку", "стоп музыка", "пауза музыка", "музыку на паузу", "поставь музыку на паузу",
              "выключи музыку", "останови трек",
              "pause music", "pause the music", "stop music", "stop the music", "music off",
              "turn off music", "pause the song"],
    "play": ["включи музыку", "играй музыку", "продолжи музыку", "продолжить музыку", "запусти музыку",
             "включи трек", "музыку дальше",
             "play music", "play the music", "resume music", "resume the music", "music on",
             "turn on music"],
    "restart": ["трек сначала", "трек заново", "заново трек", "сначала", "с начала",
                "restart track", "start over", "from the beginning", "track from the start"],
    "what": ["что играет", "что сейчас играет", "какой трек", "какая песня", "что за песня", "что за трек",
             "what's playing", "what is playing", "what song is this", "what track is this",
             "current song", "current track"],
}
SEEK_VERBS = ("перемотай", "перемотать", "промотай", "мотай", "отмотай", "перемотка",
              "forward", "rewind", "seek", "skip")
NUMBERS = {
    "один": 1, "одна": 1, "первая": 1, "первую": 1, "два": 2, "две": 2, "вторая": 2, "вторую": 2,
    "три": 3, "третья": 3, "третью": 3, "четыре": 4, "четвертая": 4, "четвертую": 4,
    "пять": 5, "пятая": 5, "пятую": 5, "шесть": 6, "шестая": 6, "шестую": 6,
    "семь": 7, "седьмая": 7, "седьмую": 7, "восемь": 8, "восьмая": 8, "восьмую": 8,
    "one": 1, "first": 1, "two": 2, "second": 2, "three": 3, "third": 3,
    "four": 4, "fourth": 4, "five": 5, "fifth": 5,
}
TLD = {"ком": "com", "ру": "ru", "орг": "org", "нет": "net", "ио": "io", "дев": "dev", "рф": "рф"}
TRANSLIT = dict(zip("абвгдежзийклмнопрстуфхцчшщъыьэюя",
                    ["a", "b", "v", "g", "d", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r", "s",
                     "t", "u", "f", "h", "ts", "ch", "sh", "sch", "", "y", "", "e", "yu", "ya"]))
PUNCTUATION = [("вопросительный знак", "?"), ("восклицательный знак", "!"), ("с новой строки", "\n"),
               ("новая строка", "\n"), ("точка с запятой", ";"), ("двоеточие", ":"), ("запятая", ","),
               ("точка", "."), ("тире", " -")]
STOP_DICTATION = ["стоп диктовка", "конец диктовки", "закончить диктовку", "выключи диктовку", "хватит",
                  "stop dictation", "end dictation", "finish dictation"]

DPI_MIN, DPI_MAX = 400, 2500
DPI_WAIT = 12
DPI_VERBS = ("изменить", "измени", "поменять", "поменяй", "сменить", "смени", "установить", "установи",
             "поставь", "задай", "задать", "set", "change")
NUM_WORDS = {
    "ноль": 0, "один": 1, "одна": 1, "два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5, "шесть": 6,
    "семь": 7, "восемь": 8, "девять": 9, "десять": 10, "одиннадцать": 11, "двенадцать": 12, "тринадцать": 13,
    "четырнадцать": 14, "пятнадцать": 15, "шестнадцать": 16, "семнадцать": 17, "восемнадцать": 18,
    "девятнадцать": 19, "двадцать": 20, "тридцать": 30, "сорок": 40, "пятьдесят": 50, "шестьдесят": 60,
    "семьдесят": 70, "восемьдесят": 80, "девяносто": 90, "сто": 100, "двести": 200, "триста": 300,
    "четыреста": 400, "пятьсот": 500, "шестьсот": 600, "семьсот": 700, "восемьсот": 800, "девятьсот": 900,
}
THOUSANDS = ("тысяча", "тысячи", "тысяч", "тысячу")
FILLERS = {"и", "а", "ну", "пожалуйста", "давай", "эй",
           "the", "a", "an", "and", "please", "ok", "okay", "hey", "uh", "um"}


def normalize(text):
    return re.sub(r"\s+", " ", text.lower().replace("ё", "е")).strip()


def _switch_words(text):
    phrase = normalize(re.sub(r"[^\w\s]", " ", text))
    return _merge_name_parts([w for w in phrase.split() if w not in FILLERS])


def _latin_close(word, target, variants=()):
    """Английская модель слышит имя латиницей: gojo / satoru."""
    if not word.isascii():
        return False
    return word in variants or difflib.SequenceMatcher(None, word, target).ratio() >= 0.75


def _name_like(word):
    return (word_eq(word, "годжо")
            or difflib.SequenceMatcher(None, word, "годжо").ratio() >= 0.7
            or _latin_close(word, "gojo", {"gojo", "gojou", "gojyo", "jodjo", "jojo", "godjo"}))


def _satoru_like(word):
    return (word_eq(word, "сатору")
            or difflib.SequenceMatcher(None, word, "сатору").ratio() >= 0.66
            or _latin_close(word, "satoru", {"satoru", "satoro", "sataru", "satorou", "saturu", "sartorial"}))


def _merge_name_parts(words):
    """Vosk иногда режет имя: «go joe» -> «gojoe», «год же» -> «годже».

    Склеиваем только короткие обрывки, иначе «годжо сатору» слиплось бы в одно слово.
    """
    merged = []
    i = 0
    while i < len(words):
        if i + 1 < len(words) and len(words[i]) <= 5 and len(words[i + 1]) <= 5:
            pair = words[i] + words[i + 1]
            if len(pair) <= 8 and ((_name_like(pair) and not _name_like(words[i]))
                                   or (_satoru_like(pair) and not _satoru_like(words[i]))):
                merged.append(pair)
                i += 2
                continue
        merged.append(words[i])
        i += 1
    return merged


def _fuzzy_eq(word, target):
    if target == "годжо":
        return _name_like(word)
    if target == "сатору":
        return _satoru_like(word)
    return word_eq(word, target)


def _arrived_like(word):
    """«прибыл» / «привет» — вступление к включению, Vosk может перепутать."""
    if word_eq(word, "прибыл") or word_eq(word, "привет") or word_eq(word, "приехал"):
        return True
    return max(difflib.SequenceMatcher(None, word, "прибыл").ratio(),
               difflib.SequenceMatcher(None, word, "привет").ratio()) >= 0.8


def _wake_len(words):
    """Длина фразы включения ("сатору годжо", "прибыл годжо сатору") или 0.

    Параметр «печать» — обратный порядок ("годжо сатору") — сюда не попадает.
    """
    if len(words) >= 2 and _satoru_like(words[0]) and _name_like(words[1]):
        return 2
    if len(words) == 1 and _satoru_like(words[0]):
        return 1  # модель могла потерять первое слово имени
    if len(words) >= 3 and _arrived_like(words[0]) and (
            (_name_like(words[1]) and _satoru_like(words[2]))
            or (_satoru_like(words[1]) and _name_like(words[2]))):
        return 3
    return 0


def wake_command(text):
    """Кодовая фраза -> (включить?, остаток команды) или None.

    «Сатору Годжо» и «прибыл Годжо Сатору» включают голос/ИИ, «Годжо Сатору» —
    выключает. Vosk иногда слышит имя как "годжа сатару" или "джоджо сатору",
    поэтому слова сравниваются нечётко. Команда в той же фразе
    ("сатору годжо открой ютуб") возвращается остатком и выполняется сразу.
    """
    words = _switch_words(text)
    if not words:
        return None
    used = _wake_len(words)
    if used:
        return True, " ".join(words[used:])
    for first, second in SLEEP_PHRASES:
        if len(words) >= 2 and _fuzzy_eq(words[0], first) and _fuzzy_eq(words[1], second):
            return False, ""
    return None


def voice_switch(text):
    """Быстрая проверка: это кодовая фраза включения/выключения?"""
    switch = wake_command(text)
    return None if switch is None else switch[0]


def ensure_vosk_model(name=VOSK_MODEL_NAME):
    path = VOSK_DIR / name
    if not path.exists():
        VOSK_DIR.mkdir(parents=True, exist_ok=True)
        print(f"Скачиваю модель Vosk {name} (~45 МБ)...")
        archive = VOSK_DIR / f"{name}.zip"
        # alphacephei.com бывает недоступен из РФ - есть публичное зеркало на GitHub
        for url in (f"https://alphacephei.com/vosk/models/{name}.zip",
                    f"https://raw.githubusercontent.com/kercre123/vosk-models/main/{name}.zip"):
            try:
                urllib.request.urlretrieve(url, archive)
                break
            except OSError as e:
                if archive.exists():
                    archive.unlink()
                print(f"  не скачалось с {url.split('/')[2]}: {e}")
        else:
            raise OSError(f"Не удалось скачать модель Vosk {name}")
        with zipfile.ZipFile(archive) as z:
            z.extractall(VOSK_DIR)
        archive.unlink()
    return path


# ======================= распознавание речи =======================

class VoiceListener(threading.Thread):
    """Фоновый поток: микрофон -> Vosk -> законченные фразы в очереди self.texts."""

    def __init__(self, microphone=None):
        super().__init__(daemon=True)
        self.microphone = microphone
        self.texts = queue.SimpleQueue()
        self.partial = ""
        self.ignore_until = 0.0
        self.status = "loading"
        self.running = True
        self.commands_enabled = False
        self.on_change = None      # подписчик состояния (боковой тумблер ИИ)
        self.generation = 0
        self.audio_cutoff = 0.0
        self.last_active = 0.0

    def set_listening(self, enabled):
        if enabled == self.commands_enabled:
            return
        self.commands_enabled = enabled
        if enabled:
            self.last_active = time.monotonic()   # таймер тишины стартует с включения
        self.generation += 1
        self.audio_cutoff = time.monotonic()
        self.partial = ""
        try:
            while True:
                self.texts.get_nowait()
        except queue.Empty:
            pass
        if self.on_change is not None:
            self.on_change(enabled)

    def run(self):
        try:  # голос - необязательная часть: без vosk или микрофона жесты продолжают работать
            from vosk import KaldiRecognizer, Model, SetLogLevel
        except ImportError:
            self.status = "no vosk"
            return
        if __package__:
            from ..microphone import Microphone
        else:
            sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
            from hand_control_x.microphone import Microphone

        microphone = self.microphone if self.microphone is not None else Microphone()
        audio = None
        try:
            SetLogLevel(-1)
            rec = self.make_recognizer(Model(str(ensure_vosk_model(VOSK_MODEL_NAME))), KaldiRecognizer)
            rec_en = None
            try:
                rec_en = self.make_recognizer(
                    Model(str(ensure_vosk_model(VOSK_EN_MODEL_NAME))), KaldiRecognizer)
            except Exception as e:
                print("Английская модель Vosk недоступна, слушаю только по-русски:", e)
            audio = microphone.subscribe(8)
            if self.microphone is None:
                microphone.start()
            expected = None
            while self.running:
                try:
                    captured, sample, chunk = audio.get(timeout=0.5)
                except queue.Empty:
                    self.status = microphone.status
                    continue
                self.status = "on"
                stale = captured < self.audio_cutoff or time.monotonic() - captured > 0.75
                if stale or (expected is not None and sample != expected):
                    rec.Reset()
                    if rec_en is not None:
                        rec_en.Reset()
                expected = sample + len(chunk) // 2
                if stale:
                    continue
                text = self.process(chunk, rec, rec_en)
                if text:
                    self.texts.put((self.generation, text))
        except Exception as e:
            self.status = "error"
            print("Голосовые команды отключены:", e)
        finally:
            if audio is not None:
                microphone.unsubscribe(audio)
            if self.microphone is None:
                microphone.stop()

    @staticmethod
    def make_recognizer(model, recognizer_cls):
        rec = recognizer_cls(model, 16000)
        rec.SetWords(True)
        return rec

    @staticmethod
    def _final(rec, final=False):
        """Текст и средняя уверенность распознанной фразы.

        Result() отдаёт завершённый сегмент, FinalResult() — завершает его
        принудительно (нужно, когда вторая модель финализировала раньше).
        """
        result = json.loads(rec.FinalResult() if final else rec.Result())
        words = result.get("result") or []
        conf = sum(w.get("conf", 0.0) for w in words) / len(words) if words else 0.0
        return (result.get("text") or "").strip(), conf

    def process(self, chunk, rec, rec_en=None):
        if time.time() < self.ignore_until:
            rec.Reset()
            if rec_en is not None:
                rec_en.Reset()
            self.partial = ""
            return None
        ru_final = bool(rec.AcceptWaveform(chunk))
        en_final = bool(rec_en.AcceptWaveform(chunk)) if rec_en is not None else False
        if not (ru_final or en_final):
            self.partial = json.loads(rec.PartialResult()).get("partial", "") if self.commands_enabled else ""
            return None
        self.partial = ""
        ru_forced = en_forced = False
        if rec_en is not None and ru_final != en_final:
            # Модели находят конец фразы в разных чанках: русская часто раньше.
            # Без принудительного финала английский текст просто не попадает в
            # сравнение, и уверенный кириллический мусор побеждает.
            ru_forced, en_forced = not ru_final, not en_final
            ru_final = en_final = True
        text, conf = self._final(rec, ru_forced)
        if rec_en is not None:
            # Одинаковый звук идёт в обе модели. Русская модель английскую речь
            # порой «уверенно» переводит в мусор («search for weather» -> «все ч врубай др»),
            # поэтому сначала ищем кодовую фразу, затем чистый английский с высокой
            # уверенностью, и только потом сравниваем среднюю уверенность.
            en_text, en_conf = self._final(rec_en, en_forced)
            candidates = [c for c in ((text, conf), (en_text, en_conf)) if c[0]]
            switched = [c for c in candidates if wake_command(c[0]) is not None]
            if switched:
                text, conf = max(switched, key=lambda c: c[1])
            elif en_text and en_text.isascii() and en_conf >= 0.85:
                text, conf = en_text, en_conf
            elif candidates:
                text, conf = max(candidates, key=lambda c: c[1])
        if not text or conf < VOICE_MIN_CONF:
            return None
        switch = wake_command(text)
        if switch is not None:
            enabled, rest = switch
            self.set_listening(enabled)
            self.last_active = time.monotonic()
            rec.Reset()
            if enabled and rest:
                return rest
            return VOICE_WAKE if enabled else VOICE_SLEEP
        if self.commands_enabled:
            if time.monotonic() - self.last_active > Config.VOICE_IDLE_SLEEP:
                # Тишина дольше минуты: без нового обращения имя-фразу не слушаем.
                self.set_listening(False)
                return VOICE_SLEEP
            self.last_active = time.monotonic()
            return text
        return None


# ======================= действия =======================

def hotkey(*keys):
    def run(arg, ex):
        pyautogui.hotkey(*keys)
    return run


def press(key, times=1):
    def run(arg, ex):
        pyautogui.press(key, presses=times, interval=0.03)
    return run


def paste(text):
    """Печать через буфер обмена: pyautogui.write не умеет кириллицу. Старый буфер возвращаем."""
    if pyperclip is None:
        return
    try:
        old = pyperclip.paste()
    except Exception:
        old = None
    pyperclip.copy(text)
    pyautogui.hotkey("ctrl", "v")
    time.sleep(0.15)
    if old is not None:
        pyperclip.copy(old)


def go(address):
    pyautogui.hotkey("ctrl", "l")
    time.sleep(0.1)
    paste(address)
    pyautogui.press("enter")


def site_address(name):
    name = name.removeprefix("сайт ").strip()
    if name in SITES:
        return SITES[name]
    for key, url in SITES.items():
        if words_match(name.split(), key.split()):
            return url
    if " точка " in name:
        *parts, tld = name.split(" точка ")
        host = ".".join("".join(TRANSLIT.get(c, c) for c in p.replace(" ", "")) for p in parts)
        return f"{host}.{TLD.get(tld, ''.join(TRANSLIT.get(c, c) for c in tld))}"
    return name


def act_open_site(arg, ex):
    go(site_address(arg))


def act_open_new_tab(arg, ex):
    pyautogui.hotkey("ctrl", "t")
    time.sleep(0.3)
    go(site_address(arg))


def _arg_clean(arg, *lead):
    """Убирает служебные слова: «search for X» / «click the X» -> «X»."""
    words = arg.split()
    while words and words[0].lower() in lead:
        words.pop(0)
    return " ".join(words)


def act_search(arg, ex):
    go(_arg_clean(arg, "for", "about"))


def act_youtube(arg, ex):
    arg = _arg_clean(arg, "for", "about")
    go("https://www.youtube.com/results?search_query=" + urllib.parse.quote(arg))


def act_find_on_page(arg, ex):
    arg = _arg_clean(arg, "the")
    pyautogui.hotkey("ctrl", "f")
    time.sleep(0.2)
    paste(arg)
    pyautogui.press("enter")


def act_click_text(arg, ex):
    act_find_on_page(arg, ex)
    time.sleep(0.3)
    pyautogui.press("esc")
    time.sleep(0.1)
    pyautogui.press("enter")


def act_type(arg, ex):
    paste(arg)


def act_tab(arg, ex):
    pyautogui.hotkey("ctrl", str(arg))


def act_open_browser(arg, ex):
    webbrowser.open("https://www.google.com")


def act_screenshot(arg, ex):
    folder = Path.home() / "Pictures" / "Screenshots"
    folder.mkdir(parents=True, exist_ok=True)
    pyautogui.screenshot(str(folder / time.strftime("screenshot_%Y%m%d_%H%M%S.png")))


def act_gestures(on):
    def act(arg, ex):
        if ex.controller is None:
            return "жесты не запущены"
        if on:
            ex.controller.resume()
        else:
            ex.controller.pause()
    return act


def act_dictation(arg, ex):
    ex.dictation, ex.capital, ex.first_word = True, True, True


def act_prediction(on):
    def act(arg, ex):
        if ex.controller is None:
            return "жесты не запущены"
        ex.controller.set_prediction(on)
        return "прогноз движений включён" if on else "прогноз движений выключен"
    return act


def act_dpi(arg, ex):
    if ex.controller is None:
        return "жесты не запущены"
    if arg is not None and DPI_MIN <= arg <= DPI_MAX:
        ex.controller.set_dpi(arg)
        return ("ok", f"DPI = {arg}")
    ex.await_dpi_until = time.time() + DPI_WAIT
    return ("ok", f"Назовите DPI от {DPI_MIN} до {DPI_MAX}")


def act_music(arg, ex):
    if ex.music is None:
        return "музыка доступна только на Windows"
    ok, text = ex.music.command(*arg)
    return ("ok", text) if ok else text


def act_relock(arg, ex):
    if ex.controller is None:
        return "жесты не запущены"
    ex.controller.request_relock()
    return ("ok", "покажите руку, которой будете управлять")


def act_calibrate(arg, ex):
    if ex.controller is None:
        return "жесты не запущены"
    ex.controller.calibration_requested = True
    return ("ok", "калибровка: следуйте подсказкам в окне камеры")


def act_help(arg, ex):
    ex.help_until = time.time() + 15
    print("\n".join(HELP_LINES))


def act_clear_field(arg, ex):
    pyautogui.hotkey("ctrl", "a")
    pyautogui.press("backspace")


FIXED = [
    (("назад", "вернись", "вернуться назад"), "назад", "browser", hotkey("alt", "left")),
    (("вперед",), "вперёд", "browser", hotkey("alt", "right")),
    (("обнови", "обновить", "перезагрузи", "обнови страницу"), "обновить страницу", "browser", press("f5")),
    (("стоп", "отмена", "отменить", "закрой поиск"), "Esc", "browser", press("esc")),
    (("новая вкладка", "открой новую вкладку", "открой вкладку"), "новая вкладка", "browser", hotkey("ctrl", "t")),
    (("закрой вкладку", "закрыть вкладку"), "закрыть вкладку", "browser", hotkey("ctrl", "w")),
    (("верни вкладку", "восстанови вкладку"), "вернуть вкладку", "browser", hotkey("ctrl", "shift", "t")),
    (("следующая вкладка", "вкладка вправо"), "следующая вкладка", "browser", hotkey("ctrl", "tab")),
    (("предыдущая вкладка", "вкладка влево"), "предыдущая вкладка", "browser", hotkey("ctrl", "shift", "tab")),
    (("последняя вкладка",), "последняя вкладка", "browser", hotkey("ctrl", "9")),
    (("новое окно",), "новое окно", "browser", hotkey("ctrl", "n")),
    (("закрой окно", "закрой браузер"), "закрыть окно браузера", "browser", hotkey("ctrl", "shift", "w")),
    (("вниз", "листай вниз", "прокрути вниз"), "страница вниз", "browser", press("pagedown")),
    (("вверх", "листай вверх", "прокрути вверх"), "страница вверх", "browser", press("pageup")),
    (("ниже", "чуть ниже"), "чуть ниже", "browser", press("down", 5)),
    (("выше", "чуть выше"), "чуть выше", "browser", press("up", 5)),
    (("в начало", "наверх", "в самый верх", "в начало страницы"), "в начало страницы", "browser", press("home")),
    (("в конец", "в самый низ", "в конец страницы"), "в конец страницы", "browser", press("end")),
    (("увеличь", "увеличить", "крупнее", "приблизь"), "крупнее", "browser", hotkey("ctrl", "add")),
    (("уменьши", "уменьшить", "мельче", "отдали"), "мельче", "browser", hotkey("ctrl", "subtract")),
    (("обычный масштаб", "сбрось масштаб"), "масштаб 100%", "browser", hotkey("ctrl", "0")),
    (("полный экран", "на весь экран"), "полный экран", "browser", press("f11")),
    (("в закладки", "добавь в закладки", "закладка"), "в закладки", "browser", hotkey("ctrl", "d")),
    (("история",), "история", "browser", hotkey("ctrl", "h")),
    (("загрузки",), "загрузки", "browser", hotkey("ctrl", "j")),
    (("адресная строка", "адрес"), "адресная строка", "browser", hotkey("ctrl", "l")),
    (("следующая ссылка", "следующее поле", "следующая кнопка"), "следующая ссылка", "browser", press("tab")),
    (("предыдущая ссылка", "предыдущее поле", "предыдущая кнопка"), "предыдущая ссылка", "browser",
     hotkey("shift", "tab")),
    (("ввод", "энтер", "отправить", "отправь", "подтвердить", "перейти"), "Enter", "text", press("enter")),
    (("стереть", "сотри", "удали слово"), "стереть слово", "text", hotkey("ctrl", "backspace")),
    (("очисти поле", "очистить поле", "стереть все", "сотри все"), "очистить поле", "text", act_clear_field),
    (("выдели все", "выделить все"), "выделить всё", "text", hotkey("ctrl", "a")),
    (("копировать", "скопируй"), "копировать", "text", hotkey("ctrl", "c")),
    (("вставить", "вставь"), "вставить", "text", hotkey("ctrl", "v")),
    (("пауза", "плей", "играй", "воспроизвести", "продолжи видео", "стоп видео"), "пауза / воспроизведение",
     None, press("playpause")),
    (("громче", "сделай громче"), "громче", None, press("volumeup", 5)),
    (("тише", "сделай тише"), "тише", None, press("volumedown", 5)),
    (("без звука", "выключи звук", "включи звук"), "звук вкл/выкл", None, press("volumemute")),
    (("открой браузер", "браузер"), "открыть браузер", None, act_open_browser),
    (("скриншот", "снимок экрана"), "скриншот сохранён", None, act_screenshot),
    (("выключи жесты", "отключи жесты"), "жесты выключены", None, act_gestures(False)),
    (("включи жесты",), "жесты включены", None, act_gestures(True)),
    (("диктовка", "начать диктовку", "режим диктовки"), "диктовка: говорите текст", "text", act_dictation),
    (("включи прогноз", "включи предсказание", "прогноз включи"), "прогноз включён", None,
     act_prediction(True)),
    (("выключи прогноз", "выключи предсказание", "отключи прогноз"), "прогноз выключен", None,
     act_prediction(False)),
    (("сменить руку", "смени руку", "другая рука", "выбрать руку"), "сменить руку", None, act_relock),
    (("калибровка", "калибровка жестов", "откалибруй жесты", "настрой жесты"), "калибровка жестов", None,
     act_calibrate),
    (("команды", "помощь", "что ты умеешь"), "список команд", None, act_help),
]
FIXED_INDEX = {phrase: cmd[1:] for cmd in FIXED for phrase in cmd[0]}

PREFIXED = [
    (("найди на странице", "найти на странице", "поиск на странице"), "найти на странице", "browser",
     act_find_on_page),
    (("найди на ютубе", "найди в ютубе", "найди на ютюбе", "ютуб"), "поиск на YouTube", "browser", act_youtube),
    (("нажми", "кликни", "перейди по ссылке", "открой ссылку"), "нажать", "browser", act_click_text),
    (("найди", "найти", "поищи", "загугли", "погугли", "поиск"), "поиск", "browser", act_search),
    (("открой в новой вкладке",), "открыть в новой вкладке", "browser", act_open_new_tab),
    (("открой сайт", "зайди на", "перейди на", "открой", "зайди в"), "открыть", "browser", act_open_site),
    (("напечатай", "напиши", "введи"), "напечатать", "text", act_type),
]

# --- английские команды (английская модель Vosk) ---
EN_FIXED = [
    (("back", "go back"), "назад", "browser", hotkey("alt", "left")),
    (("forward", "go forward"), "вперёд", "browser", hotkey("alt", "right")),
    (("refresh", "reload"), "обновить страницу", "browser", press("f5")),
    (("stop", "cancel"), "Esc", "browser", press("esc")),
    (("new tab", "open new tab"), "новая вкладка", "browser", hotkey("ctrl", "t")),
    (("close tab",), "закрыть вкладку", "browser", hotkey("ctrl", "w")),
    (("reopen tab", "restore tab"), "вернуть вкладку", "browser", hotkey("ctrl", "shift", "t")),
    (("next tab",), "следующая вкладка", "browser", hotkey("ctrl", "tab")),
    (("previous tab", "prev tab"), "предыдущая вкладка", "browser", hotkey("ctrl", "shift", "tab")),
    (("last tab",), "последняя вкладка", "browser", hotkey("ctrl", "9")),
    (("new window",), "новое окно", "browser", hotkey("ctrl", "n")),
    (("close window", "close browser", "close the browser"), "закрыть окно браузера", "browser",
     hotkey("ctrl", "shift", "w")),
    (("scroll down", "page down"), "страница вниз", "browser", press("pagedown")),
    (("scroll up", "page up"), "страница вверх", "browser", press("pageup")),
    (("go to top", "page top", "top of page", "scroll to top"), "в начало страницы", "browser", press("home")),
    (("go to bottom", "page bottom", "bottom of page", "scroll to bottom"), "в конец страницы", "browser",
     press("end")),
    (("zoom in", "bigger"), "крупнее", "browser", hotkey("ctrl", "add")),
    (("zoom out", "smaller"), "мельче", "browser", hotkey("ctrl", "subtract")),
    (("reset zoom", "normal zoom", "actual size"), "масштаб 100%", "browser", hotkey("ctrl", "0")),
    (("full screen", "fullscreen"), "полный экран", "browser", press("f11")),
    (("bookmark", "add bookmark"), "в закладки", "browser", hotkey("ctrl", "d")),
    (("history",), "история", "browser", hotkey("ctrl", "h")),
    (("downloads",), "загрузки", "browser", hotkey("ctrl", "j")),
    (("address bar",), "адресная строка", "browser", hotkey("ctrl", "l")),
    (("next link", "next field", "next button"), "следующая ссылка", "browser", press("tab")),
    (("previous link", "previous field", "previous button"), "предыдущая ссылка", "browser",
     hotkey("shift", "tab")),
    (("enter", "submit", "send", "confirm"), "Enter", "text", press("enter")),
    (("delete word",), "стереть слово", "text", hotkey("ctrl", "backspace")),
    (("clear field", "delete all"), "очистить поле", "text", act_clear_field),
    (("select all",), "выделить всё", "text", hotkey("ctrl", "a")),
    (("copy",), "копировать", "text", hotkey("ctrl", "c")),
    (("paste",), "вставить", "text", hotkey("ctrl", "v")),
    (("play", "pause", "resume", "pause video", "play video", "resume video"), "пауза / воспроизведение",
     None, press("playpause")),
    (("volume up", "louder"), "громче", None, press("volumeup", 5)),
    (("volume down", "quieter"), "тише", None, press("volumedown", 5)),
    (("mute", "unmute", "mute sound"), "звук вкл/выкл", None, press("volumemute")),
    (("open browser",), "открыть браузер", None, act_open_browser),
    (("screenshot", "take screenshot", "take a screenshot"), "скриншот сохранён", None, act_screenshot),
    (("disable gestures", "turn off gestures"), "жесты выключены", None, act_gestures(False)),
    (("enable gestures", "turn on gestures"), "жесты включены", None, act_gestures(True)),
    (("dictation", "start dictation"), "диктовка: говорите текст", "text", act_dictation),
    (("prediction on", "enable prediction"), "прогноз включён", None, act_prediction(True)),
    (("prediction off", "disable prediction"), "прогноз выключен", None, act_prediction(False)),
    (("switch hand", "change hand", "other hand"), "сменить руку", None, act_relock),
    (("calibrate", "calibration"), "калибровка жестов", None, act_calibrate),
    (("help", "commands", "what can you do"), "список команд", None, act_help),
]
EN_PREFIXED = [
    (("find on page", "search on page", "find in page"), "найти на странице", "browser",
     act_find_on_page),
    (("search youtube", "find on youtube", "youtube search"), "поиск на YouTube", "browser", act_youtube),
    (("open in new tab",), "открыть в новой вкладке", "browser", act_open_new_tab),
    (("click", "click on"), "нажать", "browser", act_click_text),
    (("search", "search for", "find", "google", "look up"), "поиск", "browser", act_search),
    (("open", "launch", "go to", "navigate to"), "открыть", "browser", act_open_site),
    (("type", "write", "enter text"), "напечатать", "text", act_type),
]
FIXED.extend(EN_FIXED)
PREFIXED.extend(EN_PREFIXED)
FIXED_INDEX = {phrase: cmd[1:] for cmd in FIXED for phrase in cmd[0]}


def _site_url(arg):
    addr = site_address(arg)
    if "." in addr and " " not in addr:
        return "https://" + addr
    return "https://www.google.com/search?q=" + urllib.parse.quote(addr)


DIRECT_URL = {
    act_search: lambda arg: "https://www.google.com/search?q=" + urllib.parse.quote(arg),
    act_youtube: lambda arg: "https://www.youtube.com/results?search_query=" + urllib.parse.quote(arg),
    act_open_site: _site_url,
    act_open_new_tab: _site_url,
}

HELP_LINES = [
    "«Сатору Годжо» — включить голос и ИИ | «Годжо Сатору» — выключить (сон через 60 с)",
    "по-английски имя тоже работает: «Satoru Gojo» / «Gojo Satoru»",
    "английские и смешанные фразы («я so fresh») понимает ИИ",
    "английские команды тоже работают: open youtube | search for cats | click login",
    "    go back | new tab | next track | pause music | forward 30 seconds | scroll down",
    "тумблер «ИИ-ассистент» в правой панели включает/выключает голос вручную",
    "найди <запрос> | найди на ютубе <запрос> | открой <сайт>",
    "нажми <текст ссылки> | следующая ссылка | ввод",
    "назад | вперед | обнови | стоп",
    "новая вкладка | закрой вкладку | вкладка <номер>",
    "вниз | вверх | ниже | выше | в начало | в конец",
    "увеличь | уменьши | полный экран | найди на странице <текст>",
    "напечатай <текст> | диктовка ... стоп диктовка",
    "пауза | играй | громче | тише | скриншот",
    "музыка: следующий / предыдущий трек | перемотай вперед/назад [на 30 секунд]",
    "    трек сначала | останови / включи музыку | что играет | открой яндекс музыку",
    "изменить ди-пи-ай <400-2500> | сменить руку | калибровка | выключи жесты",
    "включи / выключи прогноз движений",
    "прочие фразы -> ИИ (нужен OPENAI_API_KEY или Ollama: см. ai_settings.example.json)",
]


def word_eq(a, b):
    """Слова совпадают с точностью до окончания или пары букв."""
    if a == b:
        return True
    if a[:max(3, len(a) - 2)] == b[:max(3, len(b) - 2)]:
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.8


def words_match(said, phrase):
    return len(said) == len(phrase) and all(word_eq(a, b) for a, b in zip(said, phrase))


def number_of(word):
    if word.isdigit():
        return int(word)
    return NUMBERS.get(word) or next((n for w, n in NUMBERS.items() if word_eq(word, w)), None)


def parse_number(words):
    """Русское число словами или цифрами: ['тысяча', 'двести'] -> 1200."""
    total, cur, found = 0, 0, False
    for w in words:
        if w.isdigit():
            cur, found = cur + int(w), True
        elif w in THOUSANDS:
            total, cur, found = total + (cur or 1) * 1000, 0, True
        elif w in NUM_WORDS:
            cur, found = cur + NUM_WORDS[w], True
    return total + cur if found else None


def dpi_request(words):
    if len(words) >= 2 and any(word_eq(words[0], v) for v in DPI_VERBS):
        second = words[1]
        if second.startswith(("д", "dpi", "чувствител")):
            return True, parse_number(words[2:])
        number = parse_number(words[1:])
        if number is not None:
            return True, number
    if words and words[0] in ("ди", "дпи", "дтп", "dpi"):
        number = parse_number(words[1:])
        if number is not None:
            return True, number
    return None


def music_request(words):
    best = None
    for action, phrases in MUSIC_PHRASES.items():
        for p in phrases:
            pw = p.split()
            if words_match(words, pw):
                score = sum(difflib.SequenceMatcher(None, a, b).ratio() for a, b in zip(words, pw))
                if best is None or score > best[0]:
                    best = (score, action)
    if best:
        return best[1], None
    has_verb = bool(words) and any(word_eq(words[0], v) for v in SEEK_VERBS)
    minutes = any(w.startswith(("минут", "minute")) for w in words)
    half = "полминуты" in words or ("half" in words and any(w.startswith("minut") for w in words))
    seconds = any(w.startswith(("секунд", "second", "secs")) for w in words)
    amount = parse_number(words)
    timed = amount is not None or minutes or half or seconds
    if has_verb and any(w in ("начало", "начала") for w in words):
        return "restart", None
    back = any(word_eq(w, "назад") for w in words) or any(w in ("back", "backward", "backwards") for w in words)
    fwd = any(word_eq(w, "вперед") for w in words) or any(w in ("forward", "forwards", "ahead") for w in words)
    if not has_verb and not ((back or fwd) and timed):
        return None
    seconds_amount = 30 if half else (amount or 1) * 60 if minutes else amount or SEEK_DEFAULT
    backward = back or (not fwd and has_verb and word_eq(words[0], "отмотай"))
    return "seek", -seconds_amount if backward else seconds_amount


def parse(text):
    """Фраза -> (описание, куда, действие, аргумент) или None, если это не команда."""
    tokens = normalize(text).split()
    core = [(i, w) for i, w in enumerate(tokens) if w not in FILLERS]
    words = [w for _, w in core]
    if not words:
        return None
    dpi = dpi_request(words)
    if dpi:
        return "изменить DPI", None, act_dpi, dpi[1]
    music = music_request(words)
    if music:
        return f"музыка: {music[0]}", None, act_music, music
    system = voice_windows.system_request(words) if voice_windows is not None else None
    if system:
        return system
    best = None
    for phrase, cmd in FIXED_INDEX.items():
        pw = phrase.split()
        if words_match(words, pw):
            score = sum(difflib.SequenceMatcher(None, a, b).ratio() for a, b in zip(words, pw))
            if best is None or score > best[0]:
                best = (score, cmd)
    if best:
        desc, target, act = best[1]
        return desc, target, act, None
    if 2 <= len(words) <= 4 and any(word_eq(w, "вкладка") or w == "tab" for w in words[:-1]):
        n = number_of(words[-1])
        if n and 1 <= n <= 8:
            return f"вкладка {n}", "browser", act_tab, n
    for prefixes, desc, target, act in PREFIXED:
        for p in prefixes:
            pw = p.split()
            if len(words) > len(pw) and words_match(words[:len(pw)], pw):
                rest = tokens[core[len(pw) - 1][0] + 1:]
                while rest and rest[0] in FILLERS:
                    rest = rest[1:]
                if rest:
                    arg = " ".join(rest)
                    if act in (act_search, act_youtube):
                        arg = _arg_clean(arg, "for", "about")
                    return f"{desc}: {arg}", target, act, arg
    return None


def format_dictation(text, capital, first):
    for phrase, sym in PUNCTUATION:
        text = re.sub(rf"\s*\b{phrase}\b", sym, text)
    text = re.sub(r"\n\s+", "\n", text)
    text = re.sub(r"([.!?]\s+|\n)(\w)", lambda m: m.group(1) + m.group(2).upper(), text)
    if capital and text[:1].isalpha():
        text = text[0].upper() + text[1:]
    if not first and text[:1] not in (".", ",", "!", "?", ":", ";", "\n"):
        text = " " + text
    return text, text.rstrip(" ").endswith((".", "!", "?", "\n"))


# ======================= окна (Windows; на других ОС - упрощённо) =======================

def active_title():
    if pygetwindow is None:
        return ""
    try:
        w = pygetwindow.getActiveWindow()
        return w.title if w else ""
    except Exception:
        return ""


if is_windows():
    import ctypes
    import ctypes.wintypes
    _user32, _kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    _user32.GetForegroundWindow.restype = ctypes.wintypes.HWND
    _user32.GetWindowThreadProcessId.argtypes = [ctypes.wintypes.HWND, ctypes.POINTER(ctypes.wintypes.DWORD)]


def window_exe(hwnd):
    if not is_windows():
        return ""
    pid = ctypes.wintypes.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    handle = _kernel32.OpenProcess(0x1000, False, pid.value)
    if not handle:
        return ""
    buf, size = ctypes.create_unicode_buffer(260), ctypes.wintypes.DWORD(260)
    _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size))
    _kernel32.CloseHandle(handle)
    return buf.value.rsplit("\\", 1)[-1].lower()


def is_browser(hwnd, title=""):
    return (is_windows() and window_exe(hwnd) in BROWSER_EXES) or any(b in title for b in BROWSER_TITLES)


def active_is_browser():
    if not is_windows() or pygetwindow is None:
        return any(b in active_title() for b in BROWSER_TITLES)
    hwnd = _user32.GetForegroundWindow()
    return bool(hwnd) and is_browser(hwnd, active_title())


def bring_to_front(hwnd):
    if not is_windows():
        return False
    if _user32.IsIconic(hwnd):
        _user32.ShowWindow(hwnd, 9)
    fg = _user32.GetForegroundWindow()
    fg_thread = _user32.GetWindowThreadProcessId(fg, None) if fg else 0
    me = _kernel32.GetCurrentThreadId()
    attached = bool(fg_thread and fg_thread != me and _user32.AttachThreadInput(fg_thread, me, True))
    _user32.BringWindowToTop(hwnd)
    _user32.SetForegroundWindow(hwnd)
    if attached:
        _user32.AttachThreadInput(fg_thread, me, False)
    if _user32.GetForegroundWindow() != hwnd:
        _user32.keybd_event(0x12, 0, 0, 0)
        _user32.keybd_event(0x12, 0, 2, 0)
        _user32.SetForegroundWindow(hwnd)
    time.sleep(0.15)
    return _user32.GetForegroundWindow() == hwnd


def focus_browser():
    if active_is_browser():
        return True
    if pygetwindow is None:
        return False
    for w in pygetwindow.getAllWindows():
        if w.title and w.visible and w.width > 200 and is_browser(getattr(w, "_hWnd", 0), w.title):
            return bring_to_front(getattr(w, "_hWnd", 0))
    return False


def wait_for_browser(secs):
    end = time.time() + secs
    while time.time() < end:
        if focus_browser():
            return True
        time.sleep(0.4)
    return False


# ======================= исполнитель =======================

class VoiceExecutor(threading.Thread):
    """Берёт фразы у VoiceListener, понимает команды и выполняет их (в своём потоке)."""

    def __init__(self, listener, controller=None):
        super().__init__(daemon=True)
        self.listener = listener
        self.controller = controller
        self.dictation = False
        self.capital, self.first_word = True, True
        self.feedback = ("", 0.0, True)
        self.help_until = 0.0
        self.await_dpi_until = 0.0
        self.music = YandexMusic() if (YandexMusic is not None and is_windows()) else None
        self.pending_confirm = None
        self._voice = None
        self.ai_busy = threading.Lock()
        self._ai_assistant = None
        self.running = True
        self.voice_generation = listener.generation

    def run(self):
        while self.running:
            try:
                generation, text = self.listener.texts.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self.handle(text, generation)
            except Exception as e:
                self.say(f"ошибка: {e}", False)

    def say(self, text, ok=True, secs=3):
        self.feedback = (text, time.time() + secs, ok)
        print(("  -> " if ok else "  ?? ") + text)

    def speak(self, text):
        """Ответ вслух голосом системы: русский текст — русским голосом, английский — английским."""
        listener = self.listener
        try:
            import comtypes
            import comtypes.client
            comtypes.CoInitialize()
            if self._voice is None:
                self._voice = comtypes.client.CreateObject("SAPI.SpVoice")
            russian = any("\u0400" <= ch <= "\u04ff" for ch in text)
            voices = self._voice.GetVoices()
            for i in range(voices.Count):
                if ("419" if russian else "409") in voices.Item(i).GetAttribute("Language"):
                    self._voice.Voice = voices.Item(i)
                    break
            if hasattr(listener, "ignore_until"):
                listener.ignore_until = time.time() + 30
            self._voice.Speak(text)
        except Exception as e:
            print("  (не получилось сказать вслух:", e, ")")
        finally:
            if hasattr(listener, "ignore_until"):
                listener.ignore_until = time.time() + 0.8
            try:
                while True:
                    listener.texts.get_nowait()
            except (queue.Empty, AttributeError):
                pass

    def report(self, result, desc):
        if isinstance(result, tuple):
            self.say(result[1], True, DPI_WAIT if self.await_dpi_until else 3)
            if result[0] == "say":
                self.speak(result[1])
        else:
            self.say(result or desc, result is None)

    def handle(self, text, generation=None):
        if generation is not None and generation != self.listener.generation:
            return
        switch = voice_switch(text)
        if switch is not None and generation is None:
            self.listener.set_listening(switch)
        if self.voice_generation != self.listener.generation:
            self.voice_generation = self.listener.generation
            self.dictation = False
            self.capital, self.first_word = True, True
            self.pending_confirm = None
            self.await_dpi_until = 0.0
        if switch is not None:
            return self.say("Голос и ИИ включены" if switch
                            else "Голос и ИИ выключены. Скажите «Сатору Годжо»", secs=4)
        if not self.listener.commands_enabled:
            return
        t = normalize(text)
        if not t:
            return
        print(f"Слышу: {t}")
        if self.dictation:
            return self.dictate(t, generation)
        if self.pending_confirm:
            run, until = self.pending_confirm
            self.pending_confirm = None
            words = [w for w in t.split() if w not in FILLERS]
            yes_list = voice_windows.YES if voice_windows is not None else ["да", "подтверждаю"]
            if time.time() < until and any(words_match(words, y.split()) for y in yes_list):
                return self.report(run(), "")
            self.say("отменено", False)
            if words in (["нет"], ["отмена"], ["не", "надо"]) or not words:
                return
        cmd = parse(t)
        if time.time() < self.await_dpi_until and (cmd is None or cmd[2] is act_dpi):
            return self.take_dpi(t)
        self.await_dpi_until = 0.0
        if cmd is None:
            if not Config.AI_ENABLED:
                return self.say(f"не команда: «{t}»", False)
            # Фразу не понял локальный парсер - отдаём ИИ в отдельном потоке,
            # чтобы сетевой запрос не блокировал распознавание и камеру.
            if not self.ai_busy.acquire(blocking=False):
                return self.say("AI уже выполняет предыдущую задачу", False)
            self.say("AI обрабатывает запрос…", True, 60)
            threading.Thread(target=self._handle_ai, args=(t, generation), daemon=True).start()
            return
        desc, target, act, arg = cmd
        if target == "browser":
            focused = focus_browser()
            if not self.voice_ready(generation):
                return
            if not focused:
                if act in DIRECT_URL:
                    webbrowser.open(DIRECT_URL[act](arg))
                    return self.say(desc)
                act_open_browser(None, self)
                if not wait_for_browser(6):
                    return self.say("не нашёл окно браузера", False)
        elif target == "text" and any(w in active_title() for w in OWN_WINDOWS):
            focus_browser()
        if not self.voice_ready(generation):
            return
        self.report(act(arg, self), desc)

    def voice_ready(self, generation):
        return self.listener.commands_enabled and (generation is None or generation == self.listener.generation)

    def _handle_ai(self, text, generation=None):
        """Ответ ИИ приходит в этот поток; говорим вслух только в том же режиме голоса."""
        try:
            from .ai_assistant import AIAssistant, _load_settings
            if self._ai_assistant is None:
                self._ai_assistant = AIAssistant()
            ok = True
            try:
                answer = self._ai_assistant.ask(text)
            except Exception as exc:
                answer, ok = f"AI: {exc}", False
            if self.voice_ready(generation):
                self.say(answer, ok, 8 if ok else 10)
                try:
                    if _load_settings().get("speak_responses", True):
                        self.speak(answer)
                except Exception:
                    pass
        except Exception as exc:
            if self.voice_ready(generation):
                self.say(f"AI: {exc}", False, 10)
        finally:
            self.ai_busy.release()

    def take_dpi(self, t):
        number = parse_number(t.split())
        if number is None:
            self.await_dpi_until = time.time() + DPI_WAIT
            return self.say(f"Не расслышал число. Назовите DPI от {DPI_MIN} до {DPI_MAX}", False, DPI_WAIT)
        if not DPI_MIN <= number <= DPI_MAX:
            self.await_dpi_until = time.time() + DPI_WAIT
            return self.say(f"{number} - вне диапазона {DPI_MIN}-{DPI_MAX}, повторите", False, DPI_WAIT)
        self.await_dpi_until = 0.0
        if self.controller is None:
            return self.say("жесты не запущены", False)
        self.controller.set_dpi(number)
        self.say(f"DPI = {number}")

    def dictate(self, t, generation=None):
        words = [w for w in t.split() if w not in FILLERS]
        said = lambda *phrases: any(words_match(words, p.split()) for p in phrases)  # noqa: E731
        if said(*STOP_DICTATION):
            self.dictation = False
            return self.say("диктовка выключена")
        if said("ввод", "отправить", "отправь"):
            pyautogui.press("enter")
            self.capital, self.first_word = True, True
            return self.say("Enter")
        if said("стереть", "сотри", "удали слово"):
            pyautogui.hotkey("ctrl", "backspace")
            return self.say("стереть слово")
        if any(w in active_title() for w in OWN_WINDOWS):
            focus_browser()
        if not self.voice_ready(generation):
            return
        typed, self.capital = format_dictation(t, self.capital, self.first_word)
        self.first_word = False
        paste(typed)
        self.say(f"напечатано: {typed.strip()}")


# ======================= экранная подсказка =======================

_fonts = {}
_overlay = {}


def _font(size):
    from ..common import _font as common_font
    return common_font(size)


def draw_voice_overlay(frame, listener, executor):
    """Рисует на кадре (BGR) статус голоса, распознаваемую фразу и результат команды."""
    import numpy as np
    from PIL import Image, ImageDraw
    now = time.time()
    status = {"on": "слушаю", "loading": "загрузка...", "error": "ошибка микрофона",
              "no vosk": "нет vosk (pip install vosk)"}.get(listener.status, listener.status)
    enabled = listener.commands_enabled
    if listener.status == "on" and not enabled:
        status = "выключен: «Сатору Годжо»"
    label = 'ДИКТОВКА (скажите «стоп диктовка»)' if executor.dictation and enabled else status
    lines = [(f"Голос: {label}", 20,
              (255, 220, 0) if executor.dictation and enabled else (0, 230, 120) if enabled else (255, 160, 0))]
    music = getattr(executor, "music", None)
    if music is not None:
        music.watch()
        st = music.state
        if st:
            lines.append((f"Я.Музыка ({st['where']}): {'играет' if st['playing'] else 'пауза'} - {st['title']}"
                          f"{' - ' + st['artist'] if st['artist'] else ''}  {fmt(st['pos'])}/{fmt(st['dur'])}",
                          17, (255, 210, 120)))
    if listener.partial and enabled:
        lines.append((f"Слышу: {listener.partial}", 20, (220, 220, 220)))
    text, until, ok = executor.feedback
    if now < until:
        lines.append((text, 22, (120, 255, 120) if ok else (255, 150, 90)))
    if now < executor.help_until:
        lines += [(line, 15, (255, 255, 255)) for line in HELP_LINES]
    h, w = frame.shape[:2]
    key = (tuple(lines), w, h)
    if _overlay.get("key") != key:
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        y = 50
        for text, size, color in lines:
            draw.text((10, y), text, font=_font(size), fill=color, stroke_width=2, stroke_fill=(0, 0, 0))
            y += size + 8
        rgba = np.array(img)[:min(h, y + 10)]
        _overlay.update(key=key, bgr=rgba[:, :, 2::-1].astype(np.float32),
                        alpha=rgba[:, :, 3:4].astype(np.float32) / 255)
    bgr, alpha = _overlay["bgr"], _overlay["alpha"]
    top = frame[:len(bgr)].astype(np.float32)
    frame[:len(bgr)] = (top + (bgr - top) * alpha).astype(np.uint8)
    return frame


def main():
    print(__doc__)
    listener = VoiceListener()
    listener.start()
    executor = VoiceExecutor(listener)
    executor.start()
    while listener.status == "loading":
        time.sleep(0.2)
    if listener.status != "on":
        raise SystemExit(f"Голос не запустился: {listener.status}")
    print("Скажите «Сатору Годжо» (или «прибыл Годжо Сатору») для включения голоса и ИИ, "
          "«Годжо Сатору» — для выключения. Ctrl+C — выход.")
    if executor.music is not None:
        executor.music.watch()
    shown = None
    try:
        while True:
            time.sleep(0.5)
            st = executor.music.state if executor.music else None
            now = st and (st["where"], st["title"], st["playing"])
            if now != shown:
                shown = now
                print(f"[Я.Музыка: {st['where']}, {'играет' if st['playing'] else 'пауза'}: {st['title']} - {st['artist']}]"
                      if st else "[Я.Музыка не открыта]")
    except KeyboardInterrupt:
        pass
    finally:
        listener.running = executor.running = False


# ======================= команды самой Windows (только на Windows) =======================
voice_windows = None
if is_windows():
    try:
        from . import voice_windows
        FIXED += voice_windows.SYSTEM_FIXED
        FIXED_INDEX = {phrase: cmd[1:] for cmd in FIXED for phrase in cmd[0]}
        PREFIXED[:0] = voice_windows.SYSTEM_PREFIXED
        HELP_LINES += voice_windows.SYSTEM_HELP
    except Exception as e:
        print("Команды Windows недоступны:", e)
        voice_windows = None


if __name__ == "__main__":
    sys.modules["voice_browser"] = sys.modules[__name__]
    main()
