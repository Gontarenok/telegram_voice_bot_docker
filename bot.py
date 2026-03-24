import asyncio
import html
import logging
from pathlib import Path

import edge_tts
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    ContentType,
    FSInputFile,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)
from aiogram.utils.chat_action import ChatActionSender
from openai import APIStatusError, AsyncOpenAI

from config import settings

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
log = logging.getLogger(__name__)

OPENROUTER_BASE = "https://openrouter.ai/api/v1"

VOICE_DIR = Path("voice")
AUDIO_DIR = Path("audio")

SYSTEM_PROMPT = (
    "You are a helpful Telegram voice assistant in a multi-turn conversation. "
    "Each user message is a transcript of their latest voice message. "
    "Use earlier messages in the thread when the user refers to them or continues the topic. "
    "Detect their language and reply in the same language. "
    "Be concise (a few sentences, suitable for a short voice reply). "
    "Output only what the user should hear—no meta phrases like 'You said', no quotes around the reply."
)

BTN_NEW_DIALOG = "🔄 Новый диалог"

# История диалогов в RAM: chat_id -> [{role, content}, ...] (только user/assistant)
_histories: dict[int, list[dict[str, str]]] = {}
_history_lock = asyncio.Lock()

MAX_TTS_CHARS = 4000
# Лимит текста в одном сообщении Telegram (с запасом)
MAX_MESSAGE_CHARS = 4000

OPENROUTER_CREDITS_URL = "https://openrouter.ai/settings/credits"

MSG_OPENROUTER_402 = (
    "OpenRouter вернул ошибку оплаты (402): недостаточно кредитов для выбранной модели.\n\n"
    f"Пополните баланс: {OPENROUTER_CREDITS_URL}\n\n"
    "После пополнения отправьте голосовое снова."
)

_whisper = None


def ensure_dirs() -> None:
    VOICE_DIR.mkdir(parents=True, exist_ok=True)
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)


bot = Bot(token=settings.telegram_token)
dp = Dispatcher()

llm = AsyncOpenAI(
    api_key=settings.openrouter_api_key,
    base_url=OPENROUTER_BASE,
    default_headers={
        "HTTP-Referer": settings.openrouter_site_url,
        "X-Title": settings.openrouter_app_name,
    },
)


def main_menu_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=BTN_NEW_DIALOG)]],
        resize_keyboard=True,
    )


async def clear_chat_context(chat_id: int) -> None:
    async with _history_lock:
        _histories.pop(chat_id, None)


def _flatten_message_text(content: object) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict):
                if block.get("type") == "text" and "text" in block:
                    parts.append(str(block["text"]))
            elif hasattr(block, "text") and block.text:
                parts.append(str(block.text))
        return "".join(parts).strip()
    return str(content).strip()


async def load_whisper_model() -> None:
    global _whisper
    from faster_whisper import WhisperModel

    def _load():
        return WhisperModel(
            settings.whisper_model_size,
            device=settings.whisper_device,
            compute_type=settings.whisper_compute_type,
        )

    log.info(
        "Loading Faster-Whisper (model=%s device=%s compute=%s)...",
        settings.whisper_model_size,
        settings.whisper_device,
        settings.whisper_compute_type,
    )
    _whisper = await asyncio.to_thread(_load)
    log.info("Faster-Whisper ready.")


async def transcribe_voice_file(path: Path) -> str:
    if _whisper is None:
        raise RuntimeError("Whisper model is not loaded")

    def _run():
        segments, _info = _whisper.transcribe(
            str(path),
            beam_size=5,
            vad_filter=True,
        )
        return "".join(segment.text for segment in segments).strip()

    return await asyncio.to_thread(_run)


async def chat_answer(transcript: str, chat_id: int) -> str:
    async with _history_lock:
        prior = [dict(m) for m in _histories.get(chat_id, [])]

    messages: list[dict[str, str]] = (
        [{"role": "system", "content": SYSTEM_PROMPT}]
        + prior
        + [{"role": "user", "content": transcript}]
    )

    completion = await llm.chat.completions.create(
        model=settings.openrouter_model,
        messages=messages,
        max_tokens=settings.openrouter_max_output_tokens,
    )
    answer = _flatten_message_text(completion.choices[0].message.content)

    if answer:
        async with _history_lock:
            h = _histories.setdefault(chat_id, [])
            h.append({"role": "user", "content": transcript})
            h.append({"role": "assistant", "content": answer})
            cap = settings.context_max_turns * 2
            if len(h) > cap:
                _histories[chat_id] = h[-cap:]

    return answer


async def _ffmpeg_mp3_to_opus_ogg(mp3: Path, ogg_path: Path) -> None:
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-y",
        "-i",
        str(mp3),
        "-c:a",
        "libopus",
        "-b:a",
        "48k",
        str(ogg_path),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await proc.communicate()
    if proc.returncode != 0:
        err = (stderr or b"").decode(errors="replace")[:800]
        raise RuntimeError(f"ffmpeg failed ({proc.returncode}): {err}")


async def edge_tts_to_telegram_voice(text: str, ogg_path: Path) -> bool:
    """TTS через edge-tts (MP3) и конвертация в OGG/Opus для send_voice."""
    trimmed = text.strip()[:MAX_TTS_CHARS]
    if not trimmed:
        return False

    mp3_path = ogg_path.with_suffix(".mp3")
    try:
        communicate = edge_tts.Communicate(trimmed, settings.edge_tts_voice)
        await communicate.save(str(mp3_path))
        await _ffmpeg_mp3_to_opus_ogg(mp3_path, ogg_path)
        return ogg_path.is_file() and ogg_path.stat().st_size > 0
    except Exception:
        log.exception("edge-tts or ffmpeg failed")
        return False
    finally:
        _safe_unlink(mp3_path)


def _safe_unlink(path: Path) -> None:
    try:
        if path.exists():
            path.unlink()
    except OSError as e:
        log.debug("could not remove %s: %s", path, e)


@dp.message(CommandStart())
async def cmd_start(message: Message) -> None:
    await message.answer(
        "Привет! Отправьте голосовое — я распознаю речь, отвечу текстом и голосом. "
        "Помню последние реплики диалога в этом чате. "
        f"Кнопка «{BTN_NEW_DIALOG}» или команда /reset очищают память разговора.",
        reply_markup=main_menu_kb(),
    )


async def reset_user_context(message: Message) -> None:
    await clear_chat_context(message.chat.id)
    await message.answer(
        "Контекст диалога сброшен. Следующее голосовое начнётся без учёта старых реплик.",
        reply_markup=main_menu_kb(),
    )


@dp.message(Command("reset"))
async def cmd_reset(message: Message) -> None:
    await reset_user_context(message)


@dp.message(F.text == BTN_NEW_DIALOG)
async def btn_new_dialog(message: Message) -> None:
    await reset_user_context(message)


@dp.message(F.content_type == ContentType.VOICE)
async def handle_voice(message: Message, bot: Bot) -> None:
    ensure_dirs()
    voice = message.voice
    voice_path = VOICE_DIR / f"{voice.file_id}.oga"
    audio_path = AUDIO_DIR / f"{voice.file_id}_response.ogg"

    try:
        await bot.download(voice, destination=voice_path)

        transcript = await transcribe_voice_file(voice_path)
        if not transcript:
            await message.answer(
                "Не удалось распознать речь. Говорите громче или ближе к микрофону и попробуйте снова."
            )
            return

        # Визуально близко к Premium: транскрипт курсивом (отдельным ответом на голосовое)
        safe_t = html.escape(transcript.strip())
        if len(safe_t) > MAX_MESSAGE_CHARS:
            safe_t = safe_t[: MAX_MESSAGE_CHARS - 1] + "…"
        await message.reply(
            f"<i>{safe_t}</i>",
            parse_mode="HTML",
        )

        answer_text = await chat_answer(transcript, message.chat.id)
        if not answer_text:
            await message.answer(
                "Не удалось сформировать ответ. Попробуйте переформулировать вопрос."
            )
            return

        await bot.send_message(
            message.chat.id,
            answer_text,
            reply_to_message_id=message.message_id,
        )

        ok = await edge_tts_to_telegram_voice(answer_text, audio_path)
        if ok:
            async with ChatActionSender.record_voice(chat_id=message.chat.id, bot=bot):
                await bot.send_voice(
                    chat_id=message.chat.id,
                    voice=FSInputFile(audio_path),
                    reply_to_message_id=message.message_id,
                )
        else:
            log.warning("TTS failed; answer was already sent as text above")

    except APIStatusError as e:
        log.warning(
            "OpenRouter API error status=%s body=%s",
            getattr(e, "status_code", None),
            getattr(e, "body", None) or str(e),
        )
        if getattr(e, "status_code", None) == 402:
            await message.answer(MSG_OPENROUTER_402, disable_web_page_preview=True)
        else:
            await message.answer(
                "Ошибка API OpenRouter. Проверьте ключ и модель на openrouter.ai."
            )
    except Exception:
        log.exception("voice handler failed")
        await message.answer(
            "Произошла ошибка при обработке голоса. Попробуйте позже."
        )
    finally:
        _safe_unlink(voice_path)
        _safe_unlink(audio_path)
        _safe_unlink(audio_path.with_suffix(".mp3"))


async def main() -> None:
    ensure_dirs()
    await load_whisper_model()
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
