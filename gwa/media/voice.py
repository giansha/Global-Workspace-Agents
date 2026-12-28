"""Pluggable async STT/TTS voice providers for GWA v2.1."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable
from urllib.parse import urlsplit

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

_AUDIO_MIME_TO_FORMAT: dict[str, str] = {
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/wave": "wav",
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/ogg": "ogg",
    "audio/opus": "ogg",
    "audio/flac": "flac",
    "audio/webm": "webm",
    "audio/mp4": "m4a",
    "audio/m4a": "m4a",
    "audio/x-m4a": "m4a",
}

DASHSCOPE_DEFAULT_STT_MODEL = "qwen3.8-omni-flash"
DASHSCOPE_DEFAULT_TTS_MODEL = "qwen3-tts-flash"
DASHSCOPE_DEFAULT_TTS_VOICE = "Cherry"


def _resolve_dashscope_tts_url(base_url: str) -> str:
    """Resolve DashScope native multimodal-generation URL from an OpenAI-compat or host URL."""
    cleaned = base_url.strip().rstrip("/")
    if not cleaned:
        return "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"
    if cleaned.endswith("/generation"):
        return cleaned
    parts = urlsplit(cleaned)
    if parts.scheme and parts.netloc:
        return f"{parts.scheme}://{parts.netloc}/api/v1/services/aigc/multimodal-generation/generation"
    return f"{cleaned}/api/v1/services/aigc/multimodal-generation/generation"


def _normalize_audio_mime(content_type: str, fallback: str = "audio/wav") -> str:
    cleaned = content_type.split(";", 1)[0].strip().lower()
    if cleaned in {"audio/x-wav", "audio/wave"}:
        return "audio/wav"
    if cleaned and cleaned != "application/octet-stream":
        return cleaned
    return fallback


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
            'STT provider is disabled. Configure [voice] stt_provider = "openai_compat" '
            'or "dashscope" in config.toml (see `gwa voice status --json`).',
            status_code=501,
        )

    async def synthesize(
        self,
        text: str,
        voice: str | None = None,
        output_format: str = "mp3",
    ) -> AudioResult:
        raise VoiceUnavailableError(
            'TTS provider is disabled. Configure [voice] tts_provider = "openai_compat", '
            '"dashscope", or "edge_tts" in config.toml (see `gwa voice status --json`).',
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


class DashScopeSTT:
    """Alibaba Cloud DashScope STT via Qwen-Omni ``input_audio`` on ``/chat/completions``."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str = DASHSCOPE_DEFAULT_STT_MODEL,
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
        url = f"{self.base_url}/chat/completions"
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        path = Path(audio_path)
        audio_bytes = path.read_bytes()
        clean_mime = mime_type.split(";", 1)[0].strip().lower() or "audio/wav"
        audio_fmt = _AUDIO_MIME_TO_FORMAT.get(clean_mime)
        if not audio_fmt:
            audio_fmt = path.suffix.lstrip(".").lower() or "wav"

        b64 = base64.b64encode(audio_bytes).decode("ascii")
        data_uri = f"data:{clean_mime};base64,{b64}"

        prompt = "Transcribe the spoken audio verbatim. Output only the exact transcript text without explanation, quotes, or markdown."
        if language:
            prompt = f"Transcribe the spoken audio verbatim (language hint: {language}). Output only the exact transcript text without explanation, quotes, or markdown."

        body = {
            "model": self.model,
            "enable_thinking": False,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "input_audio",
                            "input_audio": {"data": data_uri, "format": audio_fmt},
                        },
                        {"type": "text", "text": prompt},
                    ],
                }
            ],
        }

        async with httpx.AsyncClient(timeout=self.timeout_sec) as client:
            resp = await client.post(url, headers=headers, json=body)
            resp.raise_for_status()
            payload = resp.json()

        choices = payload.get("choices") or []
        content = ""
        if choices and isinstance(choices[0], dict):
            msg = choices[0].get("message") or {}
            raw_content = msg.get("content", "")
            if isinstance(raw_content, list):
                content = "".join(
                    str(part.get("text", ""))
                    for part in raw_content
                    if isinstance(part, dict) and part.get("type") == "text"
                )
            else:
                content = str(raw_content or "")

        return TranscriptResult(
            text=content.strip(),
            language=language,
            duration_ms=None,
        )


class DashScopeTTS:
    """Alibaba Cloud DashScope native TTS via ``multimodal-generation/generation``."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str = DASHSCOPE_DEFAULT_TTS_MODEL,
        default_voice: str = DASHSCOPE_DEFAULT_TTS_VOICE,
        *,
        language_type: str = "Auto",
        timeout_sec: float = 60.0,
    ) -> None:
        self.endpoint_url = _resolve_dashscope_tts_url(base_url)
        self.api_key = api_key
        self.model = model
        self.default_voice = default_voice
        self.language_type = language_type
        self.timeout_sec = timeout_sec

    async def synthesize(
        self,
        text: str,
        voice: str | None = None,
        output_format: str = "wav",
    ) -> AudioResult:
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        body = {
            "model": self.model,
            "input": {
                "text": text,
                "voice": voice or self.default_voice,
                "language_type": self.language_type,
            },
        }

        async with httpx.AsyncClient(timeout=self.timeout_sec) as client:
            resp = await client.post(self.endpoint_url, headers=headers, json=body)
            resp.raise_for_status()
            payload = resp.json()

            audio_obj = (payload.get("output") or {}).get("audio") or {}
            inline_b64 = audio_obj.get("data")
            if inline_b64:
                return AudioResult(
                    data=base64.b64decode(str(inline_b64)),
                    mime_type=_TTS_FORMAT_MIME.get(output_format.lower(), "audio/wav"),
                )

            audio_url = audio_obj.get("url")
            if not audio_url:
                raise RuntimeError(
                    f"DashScope TTS returned neither audio.data nor audio.url: {payload}"
                )

            dl = await client.get(str(audio_url))
            dl.raise_for_status()
            mime_type = _normalize_audio_mime(dl.headers.get("content-type", ""), fallback="audio/wav")
            return AudioResult(data=dl.content, mime_type=mime_type)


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
    elif config.voice_stt_provider == "dashscope":
        stt_model = config.voice_stt_model
        if not stt_model or stt_model == "whisper-1":
            stt_model = DASHSCOPE_DEFAULT_STT_MODEL
        stt = DashScopeSTT(
            base_url=config.voice_stt_base_url or config.api_base_url,
            api_key=config.voice_stt_api_key or config.api_key,
            model=stt_model,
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
    elif config.voice_tts_provider == "dashscope":
        tts_model = config.voice_tts_model
        if not tts_model or tts_model == "tts-1":
            tts_model = DASHSCOPE_DEFAULT_TTS_MODEL
        tts_voice = config.voice_tts_voice
        if not tts_voice or tts_voice == "alloy":
            tts_voice = DASHSCOPE_DEFAULT_TTS_VOICE
        tts = DashScopeTTS(
            base_url=config.voice_tts_base_url or config.api_base_url,
            api_key=config.voice_tts_api_key or config.api_key,
            model=tts_model,
            default_voice=tts_voice,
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
