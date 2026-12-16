"""Конфигурация: config.toml + переменные окружения PUFFERBOT_<СЕКЦИЯ>__<КЛЮЧ>."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

CONFIG_FILE = Path("config.toml")


class LLMSettings(BaseModel):
    base_url: str = "http://127.0.0.1:11434"
    api: Literal["ollama", "openai"] = "ollama"
    model: str = "qwen3:4b"
    fallback_model: str = ""
    timeout_s: float = Field(5.0, gt=0)
    deadline_s: float = Field(6.5, gt=0)


class GameSettings(BaseModel):
    url: str = "https://krillion.io"
    profile_dir: Path = Path(".browser-profile")
    max_retries: int = Field(3, ge=0)


class BotSettings(BaseModel):
    mode: Literal["off", "suggest", "auto"] = "suggest"
    rarity: float = Field(0.3, ge=0.0, le=1.0)


class PanelSettings(BaseModel):
    # Конституция, ст. V.2: панель слушает только localhost.
    host: Literal["127.0.0.1", "localhost", "::1"] = "127.0.0.1"
    port: int = Field(8765, ge=1, le=65535)


class ReconSettings(BaseModel):
    log_file: Path = Path("recon_log.jsonl")
    snapshots_dir: Path = Path("recon_snapshots")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        toml_file=CONFIG_FILE,
        env_prefix="PUFFERBOT_",
        env_nested_delimiter="__",
        extra="ignore",
    )

    llm: LLMSettings = LLMSettings()
    game: GameSettings = GameSettings()
    bot: BotSettings = BotSettings()
    panel: PanelSettings = PanelSettings()
    recon: ReconSettings = ReconSettings()

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # Приоритет: аргументы > env > config.toml > значения по умолчанию.
        return (init_settings, env_settings, TomlConfigSettingsSource(settings_cls))


def load_settings() -> Settings:
    return Settings()
