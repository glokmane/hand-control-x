
## Живые субтитры

Запустите `AIR MOUSE X Subtitles.bat`. Лаунчер проверит Python 3.12 и установит дополнительные зависимости. При первом включении Faster Whisper и NLLB‑200 загружают около 3 ГБ весов. Для следующих запусков используется локальный кеш Hugging Face.

В окне приложения нажмите **U** для вкл./выкл., **I** для выбора языка речи (авто, русский, английский, китайский), **O** для языка перевода, **J** для показа оригинала. При выходе из приложения в консоли печатаются p50 и p95 задержки для показанных реплик.

Пример для PowerShell из папки релиза:

```powershell
& '.\AIR MOUSE X Subtitles.bat' --subtitle-source auto --subtitle-target zh --subtitle-original --subtitle-profile subtitle-profile.example.json --subtitle-overlay 1 --subtitle-export talk.srt --subtitle-obs obs.txt
```

`--subtitle-overlay 1` показывает поверх окон на первом мониторе. Для OBS добавьте источник **Text (GDI+)** и включите чтение из `obs.txt`. Смена реплик обновляет файл, окончание показа очищает его. Экспорт принимает расширения `.srt` и `.vtt`. Для новой сессии указывайте новый путь к файлу.

Для проверки записи WAV выполните из папки релиза с тем же Python, который использует лаунчер:

```powershell
.\.venv-win312\Scripts\python.exe -m hand_control_x.subtitles talk.wav --subtitle-source auto --subtitle-target en --output result.json
```

JSON содержит таймкоды, исходный и обработанный текст, перевод, язык и замеры. Профиль выступления можно скопировать из `subtitle-profile.example.json`, затем обновить тему, названия и варианты написания терминов.

Веса NLLB‑200 распространяются по лицензии CC BY-NC 4.0. Для коммерческого выпуска отдельно требуется решить вопрос прав на модель.
