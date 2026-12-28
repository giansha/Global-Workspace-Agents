"""Tests for MediaStore, vision prompting, LLM HTTP 400 fallback, and voice providers."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from openai import BadRequestError

from gwa.cognition.context import build_system1_messages
from gwa.config import GWAConfig
from gwa.llm.client import LLMClient, _is_vision_param_error, _strip_vision_content
from gwa.media.store import MediaStore, MediaValidationError
from gwa.media.voice import (
    EdgeTTSProvider,
    OpenAICompatSTT,
    OpenAICompatTTS,
    VoiceUnavailableError,
    build_voice_providers,
)
from gwa.storage.db import StateStore


def _make_bad_request(message: str) -> BadRequestError:
    req = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    resp = httpx.Response(400, request=req, json={"error": {"message": message}})
    return BadRequestError(message, response=resp, body=None)


def test_media_store_saves_validates_mime_and_size(tmp_path: Path):
    store = MediaStore(tmp_path / "media")
    ref = store.save_bytes(b"\x89PNG\r\n\x1a\nfake", "image/png")
    assert ref["id"].startswith("med_") and ref["kind"] == "image"
    assert ref["mime_type"] == "image/png"
    assert ref["size_bytes"] == len(b"\x89PNG\r\n\x1a\nfake")
    assert ref["transcript"] is None
    assert store.to_data_uri(ref["id"]).startswith("data:image/png;base64,")

    resolved = store.resolve_path(ref["id"])
    assert resolved is not None
    path, mime = resolved
    assert path.is_file() and mime == "image/png"
    assert path.resolve().is_relative_to((tmp_path / "media").resolve())

    # Reload from index.json persists metadata
    store2 = MediaStore(tmp_path / "media")
    assert store2.get_metadata(ref["id"]) == ref

    # Audio with MIME parameter suffix is normalized and accepted
    audio_ref = store.save_bytes(b"webm-bytes", "audio/webm; codecs=opus", transcript="hello")
    assert audio_ref["kind"] == "audio"
    assert audio_ref["mime_type"] == "audio/webm"
    assert audio_ref["transcript"] == "hello"

    # Review Focus #5: disallowed MIME and oversized payloads
    with pytest.raises(MediaValidationError) as exc_mime:
        store.save_bytes(b"MZ", "application/x-msdownload")
    assert exc_mime.value.status_code == 415

    with pytest.raises(MediaValidationError) as exc_img_size:
        store.save_bytes(b"0" * (10 * 1024 * 1024 + 1), "image/png")
    assert exc_img_size.value.status_code == 413

    with pytest.raises(MediaValidationError) as exc_audio_size:
        store.save_bytes(b"0" * (25 * 1024 * 1024 + 1), "audio/mpeg")
    assert exc_audio_size.value.status_code == 413

    # Corrupted index path traversal is blocked
    index_path = tmp_path / "media" / "index.json"
    idx = json.loads(index_path.read_text(encoding="utf-8"))
    idx["med_escape"] = {
        "id": "med_escape",
        "kind": "image",
        "mime_type": "image/png",
        "rel_path": "../secret.png",
        "size_bytes": 4,
        "transcript": None,
    }
    (tmp_path / "secret.png").write_bytes(b"NOPE")
    index_path.write_text(json.dumps(idx), encoding="utf-8")
    assert store2.resolve_path("med_escape") is None
    assert store2.to_data_uri("med_escape") is None


def test_system1_context_caps_vision_images_to_most_recent_three(tmp_path: Path):
    media = MediaStore(tmp_path / "media")
    db = StateStore(tmp_path / "state.db")
    db.initialize()
    ids = [media.save_bytes(b"\x89PNGfake", "image/png")["id"] for _ in range(4)]
    for i, mid in enumerate(ids):
        db.append_dialogue("user", "user_input", f"look {i}", attachments=[media.get_metadata(mid)])

    msgs = build_system1_messages(
        "SELF",
        db,
        [],
        "en",
        media_store=media,
        vision_enabled=True,
        max_vision_images=3,
        skill_catalog="- demo: example skill",
    )
    assert "<available_skills>" in msgs[0]["content"]
    assert "demo: example skill" in msgs[0]["content"]

    user_msgs = [m for m in msgs if m["role"] == "user"]
    # Oldest image degrades to text placeholder; newest 3 carry image_url arrays
    assert isinstance(user_msgs[0]["content"], str) and ids[0] in user_msgs[0]["content"]
    for m in user_msgs[1:]:
        assert isinstance(m["content"], list) and any(p.get("type") == "image_url" for p in m["content"])

    # When vision_enabled=False, all image turns degrade to text placeholders
    msgs_off = build_system1_messages(
        "SELF", db, [], "en", media_store=media, vision_enabled=False, max_vision_images=3
    )
    for m in (x for x in msgs_off if x["role"] == "user"):
        assert isinstance(m["content"], str) and "[attached image:" in m["content"]


def test_strip_vision_content_and_error_classification():
    msgs = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "what is this?"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
            ],
        }
    ]
    downgraded = _strip_vision_content(msgs)
    assert isinstance(downgraded[0]["content"], str)
    assert "what is this?" in downgraded[0]["content"]
    assert "does not support vision" in downgraded[0]["content"]
    # Original list untouched
    assert isinstance(msgs[0]["content"], list)

    assert _is_vision_param_error(_make_bad_request("invalid field image_url not supported")) is True
    assert _is_vision_param_error(_make_bad_request("unknown parameter stream_options")) is False
    assert _is_vision_param_error(_make_bad_request("unknown parameter enable_thinking")) is False


@pytest.mark.asyncio
async def test_llm_client_caches_vision_unsupported_and_retries_400(tmp_path: Path, monkeypatch):
    cfg = GWAConfig(
        agent_home=tmp_path,
        api_key="sk-test",
        main_model="no-vision-model",
        fast_model="vision-model",
        thinking_param_style="none",
    )
    client = LLMClient(cfg)
    calls: list[dict] = []

    async def fake_create(**kwargs):
        calls.append(kwargs)
        has_img = any(
            isinstance(m.get("content"), list)
            and any(p.get("type") == "image_url" for p in m["content"])
            for m in kwargs["messages"]
        )
        if has_img and kwargs["model"] == "no-vision-model":
            raise _make_bad_request("Model does not support image_url input")
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content="ok", reasoning_content=None, tool_calls=None)
                )
            ],
            usage=SimpleNamespace(prompt_tokens=5, completion_tokens=2),
        )

    monkeypatch.setattr(client._client.chat.completions, "create", fake_create)
    vision_msgs = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "describe"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
            ],
        }
    ]

    resp1 = await client.chat(vision_msgs, tier="main")
    assert resp1.content == "ok"
    assert len(calls) == 2
    assert "no-vision-model" in client._vision_unsupported
    assert isinstance(calls[1]["messages"][0]["content"], str)
    assert "does not support vision" in calls[1]["messages"][0]["content"]

    # Subsequent call on same model strips image_url proactively (only 1 API call)
    calls.clear()
    resp2 = await client.chat(vision_msgs, tier="main")
    assert resp2.content == "ok"
    assert len(calls) == 1
    assert isinstance(calls[0]["messages"][0]["content"], str)

    # Different model is not affected by cached downgrade
    calls.clear()
    resp3 = await client.chat(vision_msgs, tier="fast")
    assert resp3.content == "ok"
    assert len(calls) == 1
    assert isinstance(calls[0]["messages"][0]["content"], list)


@pytest.mark.asyncio
async def test_disabled_voice_providers_raise_501(tmp_path: Path):
    stt, tts = build_voice_providers(GWAConfig(agent_home=tmp_path))
    with pytest.raises(VoiceUnavailableError) as exc_stt:
        await stt.transcribe(tmp_path / "a.wav", "audio/wav")
    assert exc_stt.value.status_code == 501

    with pytest.raises(VoiceUnavailableError) as exc_tts:
        await tts.synthesize("hello")
    assert exc_tts.value.status_code == 501


@pytest.mark.asyncio
async def test_openai_compat_stt_and_tts_mocked_http(tmp_path: Path, monkeypatch):
    audio_file = tmp_path / "sample.wav"
    audio_file.write_bytes(b"RIFFfakewav")

    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        if request.url.path == "/v1/audio/transcriptions":
            assert request.headers["authorization"] == "Bearer stt-key"
            body = request.content.decode("utf-8", errors="ignore")
            assert "whisper-custom" in body
            assert "en" in body
            return httpx.Response(200, json={"text": "hello world", "language": "en", "duration": 2.5})
        if request.url.path == "/v1/audio/speech":
            assert request.headers["authorization"] == "Bearer tts-key"
            payload = json.loads(request.content.decode("utf-8"))
            assert payload == {
                "model": "tts-custom",
                "voice": "nova",
                "input": "hi there",
                "response_format": "mp3",
            }
            return httpx.Response(200, content=b"ID3fakemp3", headers={"content-type": "audio/mpeg"})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient

    def patched_client(*args, **kwargs):
        kwargs["transport"] = transport
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr("gwa.media.voice.httpx.AsyncClient", patched_client)

    cfg = GWAConfig(
        agent_home=tmp_path,
        api_base_url="https://api.example.com/v1",
        api_key="fallback-key",
        voice_stt_provider="openai_compat",
        voice_stt_api_key="stt-key",
        voice_stt_model="whisper-custom",
        voice_tts_provider="openai_compat",
        voice_tts_api_key="tts-key",
        voice_tts_model="tts-custom",
        voice_tts_voice="nova",
    )
    stt, tts = build_voice_providers(cfg)
    assert isinstance(stt, OpenAICompatSTT)
    assert isinstance(tts, OpenAICompatTTS)

    tr = await stt.transcribe(audio_file, "audio/wav", language="en")
    assert tr.text == "hello world"
    assert tr.language == "en"
    assert tr.duration_ms == 2500

    ar = await tts.synthesize("hi there")
    assert ar.data == b"ID3fakemp3"
    assert ar.mime_type == "audio/mpeg"
    assert len(captured) == 2


@pytest.mark.asyncio
async def test_edge_tts_provider_missing_and_mocked(tmp_path: Path, monkeypatch):
    cfg = GWAConfig(
        agent_home=tmp_path,
        default_language="zh-CN",
        voice_tts_provider="edge_tts",
        voice_tts_voice="alloy",
    )
    _, tts = build_voice_providers(cfg)
    assert isinstance(tts, EdgeTTSProvider)
    assert tts.default_voice == "zh-CN-XiaoxiaoNeural"

    # Simulate missing edge_tts package
    monkeypatch.setitem(sys.modules, "edge_tts", None)
    with pytest.raises(VoiceUnavailableError) as exc:
        await tts.synthesize("你好")
    assert exc.value.status_code == 501
    assert 'gwa[voice]' in str(exc.value)

    # Simulate installed edge_tts module
    class _FakeCommunicate:
        def __init__(self, text: str, voice: str):
            self.text = text
            self.voice = voice

        async def stream(self):
            yield {"type": "WordBoundary", "text": self.text}
            yield {"type": "audio", "data": b"chunk1"}
            yield {"type": "audio", "data": b"chunk2"}

    monkeypatch.setitem(sys.modules, "edge_tts", SimpleNamespace(Communicate=_FakeCommunicate))
    audio = await tts.synthesize("你好")
    assert audio.data == b"chunk1chunk2"
    assert audio.mime_type == "audio/mpeg"


def test_vision_param_error_ignores_image_dimension_validation():
    err = _make_bad_request(
        "InvalidParameter: The image length and width do not meet the model restrictions. "
        "[height:1 or width:1 must be larger than 10] (image_url)"
    )
    assert _is_vision_param_error(err) is False


@pytest.mark.asyncio
async def test_dashscope_stt_and_tts_mocked_http(tmp_path: Path, monkeypatch):
    from gwa.media.voice import DashScopeSTT, DashScopeTTS

    audio_file = tmp_path / "voice.wav"
    audio_file.write_bytes(b"RIFFfakewav")

    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        if request.url.path == "/compatible-mode/v1/chat/completions":
            assert request.headers["authorization"] == "Bearer ds-key"
            payload = json.loads(request.content.decode("utf-8"))
            assert payload["model"] == "qwen3.8-omni-flash"
            assert payload["enable_thinking"] is False
            content = payload["messages"][0]["content"]
            assert content[0]["type"] == "input_audio"
            assert content[0]["input_audio"]["format"] == "wav"
            assert content[0]["input_audio"]["data"].startswith("data:audio/wav;base64,")
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": "今天东京天气很好。"}}]},
            )
        if request.url.path == "/api/v1/services/aigc/multimodal-generation/generation":
            assert request.headers["authorization"] == "Bearer ds-key"
            payload = json.loads(request.content.decode("utf-8"))
            assert payload["model"] == "qwen3-tts-flash"
            assert payload["input"]["voice"] == "Cherry"
            assert payload["input"]["text"] == "你好呀"
            return httpx.Response(
                200,
                json={
                    "output": {
                        "audio": {
                            "data": "",
                            "url": "https://oss.example.com/out.wav",
                        }
                    }
                },
            )
        if str(request.url) == "https://oss.example.com/out.wav":
            return httpx.Response(
                200,
                content=b"RIFFgeneratedwav",
                headers={"content-type": "audio/x-wav"},
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient

    def patched_client(*args, **kwargs):
        kwargs["transport"] = transport
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr("gwa.media.voice.httpx.AsyncClient", patched_client)

    cfg = GWAConfig(
        agent_home=tmp_path,
        api_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        api_key="ds-key",
        voice_stt_provider="dashscope",
        voice_tts_provider="dashscope",
    )
    stt, tts = build_voice_providers(cfg)
    assert isinstance(stt, DashScopeSTT)
    assert isinstance(tts, DashScopeTTS)
    assert stt.model == "qwen3.8-omni-flash"
    assert tts.model == "qwen3-tts-flash"
    assert tts.default_voice == "Cherry"
    assert (
        tts.endpoint_url
        == "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"
    )

    tr = await stt.transcribe(audio_file, "audio/wav", language="zh-CN")
    assert tr.text == "今天东京天气很好。"
    assert tr.language == "zh-CN"

    ar = await tts.synthesize("你好呀")
    assert ar.data == b"RIFFgeneratedwav"
    assert ar.mime_type == "audio/wav"
    assert len(captured) == 3
