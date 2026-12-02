from __future__ import annotations

from dataclasses import dataclass
from typing import List
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


VIRTUAL_RX_SINK = "meet_translator_rx"
VIRTUAL_RX_MONITOR = f"{VIRTUAL_RX_SINK}.monitor"
VIRTUAL_RX_DESCRIPTION = "Meet Translator - Speaker (Select in Meet)"

VIRTUAL_TX_SINK = "meet_translator_tx"
VIRTUAL_TX_SINK_DESCRIPTION = "Meet Translator - Internal TX Bus"
VIRTUAL_TX_MIC = "meet_translator_mic"
VIRTUAL_TX_MIC_DESCRIPTION = "Meet Translator - Mic (Select in Meet)"

INPUT_SAMPLE_RATE = 16000
OUTPUT_SAMPLE_RATE = 24000
CHANNELS = 1
SAMPLE_WIDTH = 2  # 16-bit signed little-endian PCM
FRAME_DURATION_MS = 40
INPUT_FRAME_BYTES = int(INPUT_SAMPLE_RATE * SAMPLE_WIDTH * CHANNELS * FRAME_DURATION_MS / 1000)


@dataclass(frozen=True)
class LanguageOption:
    code: str
    name: str
    native_name: str


SUPPORTED_LANGUAGES: List[LanguageOption] = [
    LanguageOption("zh-Hans", "Chinese (Simplified)", "简体中文"),
    LanguageOption("zh-Hant", "Chinese (Traditional)", "繁體中文"),
    LanguageOption("en", "English", "English"),
    LanguageOption("ja", "Japanese", "日本語"),
    LanguageOption("ko", "Korean", "한국어"),
    LanguageOption("es", "Spanish", "Español"),
    LanguageOption("fr", "French", "Français"),
    LanguageOption("de", "German", "Deutsch"),
    LanguageOption("it", "Italian", "Italiano"),
    LanguageOption("pt-BR", "Portuguese (Brazil)", "Português (Brasil)"),
    LanguageOption("ru", "Russian", "Русский"),
    LanguageOption("ar", "Arabic", "العربية"),
    LanguageOption("hi", "Hindi", "हिन्दी"),
    LanguageOption("vi", "Vietnamese", "Tiếng Việt"),
    LanguageOption("th", "Thai", "ไทย"),
    LanguageOption("id", "Indonesian", "Bahasa Indonesia"),
    LanguageOption("nl", "Dutch", "Nederlands"),
    LanguageOption("pl", "Polish", "Polski"),
    LanguageOption("tr", "Turkish", "Türkçe"),
    LanguageOption("sv", "Swedish", "Svenska"),
]

LANGUAGE_MAP = {lang.code: lang for lang in SUPPORTED_LANGUAGES}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    gemini_api_key: str = Field(default="", alias="GEMINI_API_KEY")
    gemini_translate_model: str = Field(
        default="gemini-3.5-live-translate-preview",
        alias="GEMINI_TRANSLATE_MODEL",
    )
    gemini_summary_model: str = Field(
        default="gemini-2.5-flash",
        alias="GEMINI_SUMMARY_MODEL",
    )
    listen_target_lang: str = Field(default="zh-Hans", alias="LISTEN_TARGET_LANG")
    speak_target_lang: str = Field(default="en", alias="SPEAK_TARGET_LANG")
    host: str = Field(default="127.0.0.1", alias="HOST")
    port: int = Field(default=8765, alias="PORT")


def get_settings() -> Settings:
    return Settings()
