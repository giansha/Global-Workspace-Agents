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
    tavily_api_key: str = ""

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
    consolidation_event_threshold: int = Field(default=15, ge=1)
    max_active_threads: int = Field(default=7, ge=1)
    default_thread_max_steps: int = Field(default=6, ge=1)

    # Daemon HTTP/SSE control plane
    daemon_host: str = "127.0.0.1"
    daemon_port: int = Field(default=8765, ge=1, le=65535)

    @property
    def resolved_fast_model(self) -> str:
        """Return fast_model if configured, otherwise fall back to main_model."""
        return self.fast_model or self.main_model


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
    if field_name == "shell_allow_unsafe":
        return _parse_bool_env(raw)
    return raw


def load_config(agent_home: Path | None = None) -> GWAConfig:
    """Load GWAConfig with precedence: defaults < config.toml < GWA_* env vars.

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
