"""Pluggable async STT/TTS voice providers for GWA v2.1."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

import httpx

from gwa.config import GWAConfig

_TTS_FORMAT_MIME: dict[str, str] = {
    "mp3": "audio/mpeg",
    "wav": "audio/wav",
    "ogg": "audio/ogg",
    "opus": "audio/ogg",
    "flac": "audio/flac",
    "aac": "audio/aac",
    "pcm": "audio/L16",
}


@dataclass
class TranscriptResult:
    """Normalized speech-to-text transcription output."""

    text: str
    language: str | None = None
    duration_ms: int | None = None


@dataclass
class AudioResult:
    """Normalized text-to-speech audio payload."""

    data: bytes
    mime_type: str


class VoiceUnavailableError(RuntimeError):
    """Raised when an STT/TTS provider is disabled or missing optional dependencies."""

    def __init__(self, message: str, *, status_code: int = 501) -> None:
        self.status_code = status_code
        self.message = message
        super().__init__(message)


@runtime_checkable
class STTProvider(Protocol):
    """Async speech-to-text provider protocol."""

    async def transcribe(
        self,
        audio_path: Path,
        mime_type: str,
        language: str | None = None,
    ) -> TranscriptResult: ...


@runtime_checkable
class TTSProvider(Protocol):
    """Async text-to-speech provider protocol."""

    async def synthesize(
        self,
        text: str,
        voice: str | None = None,
        output_format: str = "mp3",
    ) -> AudioResult: ...


class DisabledVoiceProvider:
    """Placeholder provider returning HTTP 501 with actionable configuration hints."""

    def __init__(self, kind: str = "voice") -> None:
        self.kind = kind

    async def transcribe(
        self,
        audio_path: Path,
        mime_type: str,
        language: str | None = None,
    ) -> TranscriptResult:
        raise VoiceUnavailableError(
            "STT provider is disabled. Configure [voice] stt_provider = \"openai_compat\" "
            "in config.toml (see `gwa voice status --json`).",
            status_code=501,
        )

    async def synthesize(
        self,
        text: str,
        voice: str | None = None,
        output_format: str = "mp3",
    ) -> AudioResult:
        raise VoiceUnavailableError(
            "TTS provider is disabled. Configure [voice] tts_provider = \"openai_compat\" "
            "or \"edge_tts\" in config.toml (see `gwa voice status --json`).",
            status_code=501,
        )


class OpenAICompatSTT:
    """OpenAI-compatible ``POST /audio/transcriptions`` STT provider."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str = "whisper-1",
        *,
        timeout_sec: float = 60.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout_sec = timeout_sec

    async def transcribe(
        self,
        audio_path: Path,
        mime_type: str,
        language: str | None = None,
    ) -> TranscriptResult:
        url = f"{self.base_url}/audio/transcriptions"
        headers: dict[str, str] = {}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        data: dict[str, str] = {"model": self.model}
        if language:
            data["language"] = language

        audio_bytes = Path(audio_path).read_bytes()
        files = {"file": (Path(audio_path).name, audio_bytes, mime_type)}

        async with httpx.AsyncClient(timeout=self.timeout_sec) as client:
            resp = await client.post(url, headers=headers, data=data, files=files)
            resp.raise_for_status()
            payload = resp.json()

        text = str(payload.get("text", "")).strip()
        detected_lang = payload.get("language") or language
        duration_raw = payload.get("duration")
        duration_ms: int | None = None
        if isinstance(duration_raw, (int, float)):
            duration_ms = int(round(float(duration_raw) * 1000))

        return TranscriptResult(
            text=text,
            language=str(detected_lang) if detected_lang else None,
            duration_ms=duration_ms,
        )


class OpenAICompatTTS:
    """OpenAI-compatible ``POST /audio/speech`` TTS provider."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str = "tts-1",
        default_voice: str = "alloy",
        *,
        timeout_sec: float = 60.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.default_voice = default_voice
        self.timeout_sec = timeout_sec

    async def synthesize(
        self,
        text: str,
        voice: str | None = None,
        output_format: str = "mp3",
    ) -> AudioResult:
        url = f"{self.base_url}/audio/speech"
        headers: dict[str, str] = {}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        body = {
            "model": self.model,
            "voice": voice or self.default_voice,
            "input": text,
            "response_format": output_format,
        }

        async with httpx.AsyncClient(timeout=self.timeout_sec) as client:
            resp = await client.post(url, headers=headers, json=body)
            resp.raise_for_status()

        content_type = resp.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        fallback_mime = _TTS_FORMAT_MIME.get(output_format.lower(), "audio/mpeg")
        mime_type = (
            content_type
            if content_type and content_type != "application/octet-stream"
            else fallback_mime
        )
        return AudioResult(data=resp.content, mime_type=mime_type)


class EdgeTTSProvider:
    """Zero-key TTS provider backed by the optional ``edge-tts`` package."""

    def __init__(self, default_voice: str = "en-US-JennyNeural") -> None:
        self.default_voice = default_voice

    async def synthesize(
        self,
        text: str,
        voice: str | None = None,
        output_format: str = "mp3",
    ) -> AudioResult:
        try:
            import edge_tts  # type: ignore[import-not-found]
        except ImportError as exc:
            raise VoiceUnavailableError(
                'edge-tts is not installed. Install optional voice dependencies with: pip install "gwa[voice]"',
                status_code=501,
            ) from exc

        communicate = edge_tts.Communicate(text, voice=voice or self.default_voice)
        chunks: list[bytes] = []
        async for chunk in communicate.stream():
            if isinstance(chunk, dict) and chunk.get("type") == "audio":
                data = chunk.get("data")
                if data:
                    chunks.append(bytes(data))
        return AudioResult(data=b"".join(chunks), mime_type="audio/mpeg")


def build_voice_providers(config: GWAConfig) -> tuple[STTProvider, TTSProvider]:
    """Instantiate configured ``(STTProvider, TTSProvider)`` pair from ``GWAConfig``."""
    stt: STTProvider
    if config.voice_stt_provider == "openai_compat":
        stt = OpenAICompatSTT(
            base_url=config.voice_stt_base_url or config.api_base_url,
            api_key=config.voice_stt_api_key or config.api_key,
            model=config.voice_stt_model,
        )
    else:
        stt = DisabledVoiceProvider("stt")

    tts: TTSProvider
    if config.voice_tts_provider == "openai_compat":
        tts = OpenAICompatTTS(
            base_url=config.voice_tts_base_url or config.api_base_url,
            api_key=config.voice_tts_api_key or config.api_key,
            model=config.voice_tts_model,
            default_voice=config.voice_tts_voice,
        )
    elif config.voice_tts_provider == "edge_tts":
        voice = config.voice_tts_voice
        if not voice or voice == "alloy":
            voice = (
                "zh-CN-XiaoxiaoNeural"
                if config.default_language == "zh-CN"
                else "en-US-JennyNeural"
            )
        tts = EdgeTTSProvider(default_voice=voice)
    else:
        tts = DisabledVoiceProvider("tts")

    return stt, tts
