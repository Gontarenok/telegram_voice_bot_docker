from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

_ENV_FILE = Path(__file__).resolve().parent / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    telegram_token: str
    openrouter_api_key: str

    # Только текстовый чат (без audio-модальности OpenRouter)
    openrouter_model: str = "openai/gpt-4o-mini"

    openrouter_site_url: str = "https://github.com/Gontarenok/telegram_voice_bot"
    openrouter_app_name: str = "Telegram Voice Bot"

    # faster-whisper (см. https://github.com/SYSTRAN/faster-whisper)
    whisper_model_size: str = "base"
    whisper_device: str = "cpu"
    whisper_compute_type: str = "int8"

    # Microsoft Edge TTS (бесплатно, нужен выход в интернет)
    edge_tts_voice: str = "ru-RU-DmitryNeural"

    # Диалог: сколько последних пар user+assistant держать в памяти (на чат)
    context_max_turns: int = 10

    # Ограничение длины ответа модели (токены выхода)
    openrouter_max_output_tokens: int = 1024


settings = Settings()
