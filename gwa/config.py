"""Configuration schema and layered loader for Global Workspace Agents v2."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

ThinkingParamStyle = Literal["auto", "none", "enable_thinking", "reasoning_effort"]
ThinkingMode = Literal["off", "low", "medium"]
LanguageCode = Literal["zh-CN", "en"]
VoiceSTTProvider = Literal["disabled", "openai_compat", "dashscope"]
VoiceTTSProvider = Literal["disabled", "openai_compat", "dashscope", "edge_tts"]
SearchProvider = Literal["auto", "tavily", "brave", "serper", "searxng", "ddgs"]


class GWAConfig(BaseModel):
    """Runtime configuration for a single persistent autonomous agent."""

    agent_home: Path = Path("./agent_home")

    # OpenAI-compatible LLM endpoint & model tiers
    api_base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    main_model: str = "gpt-4o"
    fast_model: str = ""
    embedding_model: str = ""

    # Subconscious CoT / thinking controls
    thinking_param_style: ThinkingParamStyle = "auto"
    chat_thinking_mode: ThinkingMode = "off"
    executive_thinking_mode: ThinkingMode = "low"

    # External web search
    search_provider: SearchProvider = "auto"
    tavily_api_key: str = ""
    brave_api_key: str = ""
    serper_api_key: str = ""
    searxng_url: str = ""
    search_proxy: str = ""

    # Language & proactive pacing
    default_language: LanguageCode = "zh-CN"
    social_cooldown_sec: int = Field(default=900, ge=0)
    max_unanswered_proactive: int = Field(default=1, ge=0)
    proactive_threshold: float = Field(default=0.55, ge=0.0, le=1.0)
    quiet_hours: str = ""

    # Adaptive scheduler & safety / budget guardrails
    min_idle_interval_sec: int = Field(default=30, ge=1)
    max_idle_interval_sec: int = Field(default=900, ge=1)
    max_autonomous_cycles_per_hour: int = Field(default=20, ge=0)
    max_daily_tokens: int = Field(default=500_000, ge=0)
    shell_timeout_sec: int = Field(default=30, ge=1)
    shell_max_output_bytes: int = Field(default=8192, ge=1)
    shell_allow_unsafe: bool = False

    # Memory & open-thread limits
    dialogue_window_messages: int = Field(default=20, ge=1)
    consolidation_event_threshold: int = Field(default=25, ge=1)
    max_active_threads: int = Field(default=7, ge=1)
    default_thread_max_steps: int = Field(default=6, ge=1)

    # Daemon HTTP/SSE control plane
    daemon_host: str = "127.0.0.1"
    daemon_port: int = Field(default=8765, ge=1, le=65535)

    # v2.1 Harness: permissions, MCP, vision, voice, and companion UI defaults
    approval_timeout_sec: int = Field(default=120, ge=1)
    mcp_max_output_bytes: int = Field(default=16384, ge=1)
    vision_enabled: bool = True
    max_vision_images_in_context: int = Field(default=3, ge=0)

    voice_stt_provider: VoiceSTTProvider = "disabled"
    voice_stt_base_url: str = ""
    voice_stt_api_key: str = ""
    voice_stt_model: str = "whisper-1"

    voice_tts_provider: VoiceTTSProvider = "disabled"
    voice_tts_base_url: str = ""
    voice_tts_api_key: str = ""
    voice_tts_model: str = "tts-1"
    voice_tts_voice: str = "alloy"
    voice_auto_speak_proactive: bool = False

    ui_default_pet: str = "default-orb"
    ui_default_theme: str = "default-light"
    ui_default_muted: bool = False

    @property
    def resolved_fast_model(self) -> str:
        """Return fast_model if configured, otherwise fall back to main_model."""
        return self.fast_model or self.main_model


_BOOL_ENV_FIELDS: frozenset[str] = frozenset(
    {
        "shell_allow_unsafe",
        "vision_enabled",
        "voice_auto_speak_proactive",
        "ui_default_muted",
    }
)

_NESTED_TOML_SECTIONS: tuple[str, ...] = (
    "search",
    "permissions",
    "mcp",
    "vision",
    "voice",
    "ui",
)

_NESTED_KEY_ALIASES: dict[tuple[str, str], str] = {
    ("search", "provider"): "search_provider",
    ("search", "tavily_api_key"): "tavily_api_key",
    ("search", "brave_api_key"): "brave_api_key",
    ("search", "serper_api_key"): "serper_api_key",
    ("search", "searxng_url"): "searxng_url",
    ("search", "proxy"): "search_proxy",
    ("permissions", "approval_timeout_sec"): "approval_timeout_sec",
    ("mcp", "max_output_bytes"): "mcp_max_output_bytes",
    ("vision", "max_images_in_context"): "max_vision_images_in_context",
}


def _parse_bool_env(raw: str) -> bool:
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"Invalid boolean environment value: {raw!r}")


def _coerce_env_value(field_name: str, raw: str) -> Any:
    if field_name == "agent_home":
        return Path(raw)
    if field_name in _BOOL_ENV_FIELDS:
        return _parse_bool_env(raw)
    return raw


def load_config(agent_home: Path | None = None) -> GWAConfig:
    """Load GWAConfig with precedence: defaults < nested tables < flat keys < GWA_* env vars.

    When ``agent_home`` is explicitly provided, it takes priority for both
    locating ``config.toml`` and setting ``cfg.agent_home``.
    """
    env_home = os.environ.get("GWA_AGENT_HOME")
    if agent_home is not None:
        resolved_home = Path(agent_home)
    elif env_home:
        resolved_home = Path(env_home)
    else:
        resolved_home = Path("./agent_home")

    values: dict[str, Any] = {}

    toml_path = resolved_home / "config.toml"
    if toml_path.is_file():
        with toml_path.open("rb") as f:
            parsed = tomllib.load(f)
        # First apply canonical nested TOML tables ([permissions], [mcp], [vision], [voice], [ui])
        for section in _NESTED_TOML_SECTIONS:
            table = parsed.get(section)
            if isinstance(table, dict):
                for subkey, val in table.items():
                    target = _NESTED_KEY_ALIASES.get((section, subkey), f"{section}_{subkey}")
                    if target in GWAConfig.model_fields:
                        values[target] = Path(val) if target == "agent_home" else val
        # Flat top-level keys override nested table values for backwards compatibility
        for key, val in parsed.items():
            if key in GWAConfig.model_fields:
                values[key] = Path(val) if key == "agent_home" else val

    for field_name in GWAConfig.model_fields:
        env_key = f"GWA_{field_name.upper()}"
        if env_key in os.environ:
            values[field_name] = _coerce_env_value(field_name, os.environ[env_key])

    if agent_home is not None:
        values["agent_home"] = resolved_home
    elif "agent_home" not in values:
        values["agent_home"] = resolved_home

    return GWAConfig(**values)
