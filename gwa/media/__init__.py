"""Disk-backed multimodal media storage and pluggable STT/TTS voice providers."""

from gwa.media.store import MAX_AUDIO_BYTES, MAX_IMAGE_BYTES, MediaStore, MediaValidationError
from gwa.media.voice import (
    AudioResult,
    DisabledVoiceProvider,
    EdgeTTSProvider,
    OpenAICompatSTT,
    OpenAICompatTTS,
    STTProvider,
    TranscriptResult,
    TTSProvider,
    VoiceUnavailableError,
    build_voice_providers,
)

__all__ = [
    "AudioResult",
    "DisabledVoiceProvider",
    "EdgeTTSProvider",
    "MAX_AUDIO_BYTES",
    "MAX_IMAGE_BYTES",
    "MediaStore",
    "MediaValidationError",
    "OpenAICompatSTT",
    "OpenAICompatTTS",
    "STTProvider",
    "TTSProvider",
    "TranscriptResult",
    "VoiceUnavailableError",
    "build_voice_providers",
]
