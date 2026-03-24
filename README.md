# Telegram Voice Bot

Голосовой Telegram-бот: **распознавание речи локально** ([faster-whisper](https://github.com/SYSTRAN/faster-whisper)), **ответ текста** через [OpenRouter](https://openrouter.ai/), **озвучка** бесплатным [edge-tts](https://github.com/rany2/edge-tts) + `ffmpeg` (без платного audio API OpenRouter).

## Docker (Windows + Docker Desktop)

1. Скопируйте `.env.example` в `.env` и заполните `TELEGRAM_TOKEN`, `OPENROUTER_API_KEY`.
2. В каталоге проекта:

```powershell
cd C:\Users\vika0\CursorProjects\aitgbot
docker compose up -d --build
```

Логи:

```powershell
docker compose logs -f bot
```

Остановка:

```powershell
docker compose down
```

Первый запуск **скачает модель Whisper** (кэш в volume `whisper-cache`), это может занять несколько минут и места на диске.

Если `docker compose` выдаёт ошибку вроде `dockerDesktopLinuxEngine` / `pipe ... not found` — **запустите Docker Desktop** и дождитесь статуса «Engine running», затем повторите команду.

### Один экземпляр на токен

Long polling (`getUpdates`) **нельзя** запускать в двух местах сразу: например **Docker** и **`python bot.py` на ПК** с одним и тем же `TELEGRAM_TOKEN`. Telegram вернёт `Conflict: terminated by other getUpdates request`. Запускайте **либо** контейнер, **либо** локальный скрипт. Перед переключением: `docker compose stop` или остановите локальный процесс.

## Локальный запуск без Docker

Нужны **Python 3.10+**, **ffmpeg** в `PATH` (для конвертации в OGG/Opus) и **все** зависимости из `requirements.txt` (не ставьте только `faster-whisper` — нужны ещё `edge-tts` и остальное).

Рекомендуется виртуальное окружение в **этой папке**, чтобы пакеты не ставились в глобальный Python:

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Проверка: `pip -V` должен показывать путь `...\aitgbot\venv\...`. Без `venv` команда `pip install` попадает в тот Python, который первый в `PATH` (часто системный).

Запуск бота **только из venv** (чтобы не случайно вызвать глобальный `python`):

```powershell
copy .env.example .env
# заполните .env
.\venv\Scripts\python.exe bot.py
```

Либо после `Activate.ps1` достаточно `python bot.py`. Перед `pip install -r requirements.txt` остановите бота (Ctrl+C), иначе на Windows файлы в `venv` могут быть заняты процессом (`WinError 32`).

**Про Whisper и Docker:** отдельного «контейнера только для Whisper» в проекте нет. В `docker-compose.yml` один сервис `bot`: внутри него и **Telegram (long polling)**, и **faster-whisper**, и **edge-tts** в одном процессе `python bot.py`. Разбивка на микросервисы возможна, но это другая архитектура.

**Docker и папка проекта:** зависимости в образе ставятся **внутри контейнера** и не смешиваются с `venv` на диске — это два независимых набора пакетов (так и должно быть).

## Переменные окружения

| Переменная | Обязательно | Описание |
|------------|-------------|----------|
| `TELEGRAM_TOKEN` | да | Токен от @BotFather |
| `OPENROUTER_API_KEY` | да | Ключ [OpenRouter](https://openrouter.ai/keys) |
| `OPENROUTER_MODEL` | нет | Текстовая модель, по умолчанию `openai/gpt-4o-mini` |
| `OPENROUTER_SITE_URL` | нет | `HTTP-Referer` для OpenRouter |
| `OPENROUTER_APP_NAME` | нет | `X-Title` для OpenRouter |
| `WHISPER_MODEL_SIZE` | нет | `tiny` / `base` / `small` / `medium` / `large-v3` (по умолчанию `base`) |
| `WHISPER_DEVICE` | нет | По умолчанию `cpu` |
| `WHISPER_COMPUTE_TYPE` | нет | Для CPU в Docker обычно `int8` |
| `EDGE_TTS_VOICE` | нет | Голос edge-tts, по умолчанию `ru-RU-DmitryNeural`; список: `edge-tts --list-voices` |
| `CONTEXT_MAX_TURNS` | нет | Сколько последних пар реплик user+assistant хранить в памяти на один чат (по умолчанию `10`) |
| `OPENROUTER_MAX_OUTPUT_TOKENS` | нет | Верхняя граница длины ответа модели в токенах (по умолчанию `1024`) |

## Контекст и лимиты

- **Раньше** в коде не было памяти: каждое голосовое шло в модель как один изолированный запрос (`system` + текущий транскрипт).
- **Сейчас** для каждого `chat_id` в **оперативной памяти** процесса хранится цепочка реплик **user** / **assistant** (тексты). В OpenRouter уходит: `system` + эта история + новый транскрипт голоса. Старые пары отбрасываются, остаются только последние `CONTEXT_MAX_TURNS` пар (по умолчанию 10).
- **Окно модели** (сколько токенов реально влезает во вход) задаётся выбранной моделью на OpenRouter; жёсткий подсчёт токенов в коде не делается — при очень длинных чатах может понадобиться уменьшить `CONTEXT_MAX_TURNS`.
- **`OPENROUTER_MAX_OUTPUT_TOKENS`** ограничивает только **ответ** ассистента за один вызов API.
- История **пропадает** при перезапуске бота и **не общая** между разными чатами/пользователями.
- Сброс: кнопка **«Новый диалог»** или команда **`/reset`** (после `/start` показывается подсказка).

## Баланс OpenRouter

Текстовые модели всё равно списывают кредиты по тарифу OpenRouter. При **402** бот отправит подсказку про пополнение: [Credits](https://openrouter.ai/settings/credits).

## Архитектура

1. Скачать голосовое (OGG/Opus) из Telegram.  
2. **faster-whisper** — текст запроса.  
3. Ответ на голосовое с **транскриптом курсивом** (похоже на Premium; отдельной строки «как в официальном клиенте» у API ботов нет).  
4. **OpenRouter** — ответ ассистента с учётом недавней истории диалога в этом чате.  
5. Текст ответа и **edge-tts** → MP3 → **ffmpeg** → OGG/Opus → голосовое.

## Бот

@voiceopenaibyvika_bot (историческое имя).
