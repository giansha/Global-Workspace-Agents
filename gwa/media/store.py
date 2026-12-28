"""Disk-backed multimodal attachment store with MIME allowlists and size caps."""

from __future__ import annotations

import base64
import json
import os
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MAX_IMAGE_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_AUDIO_BYTES = 25 * 1024 * 1024  # 25 MB

ALLOWED_MIME_TYPES: dict[str, tuple[str, str]] = {
    # Images
    "image/png": ("image", ".png"),
    "image/jpeg": ("image", ".jpg"),
    "image/webp": ("image", ".webp"),
    "image/gif": ("image", ".gif"),
    # Audio
    "audio/wav": ("audio", ".wav"),
    "audio/webm": ("audio", ".webm"),
    "audio/mpeg": ("audio", ".mp3"),
    "audio/ogg": ("audio", ".ogg"),
    "audio/mp4": ("audio", ".m4a"),
    "audio/x-m4a": ("audio", ".m4a"),
}


class MediaValidationError(ValueError):
    """Raised when uploaded media fails MIME allowlist or size validation."""

    def __init__(self, status_code: int, message: str) -> None:
        self.status_code = status_code
        self.message = message
        super().__init__(message)


def _normalize_mime_type(mime_type: str) -> str:
    return (mime_type or "").split(";", 1)[0].strip().lower()


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".tmp_", suffix=".part")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


class MediaStore:
    """Stores image/audio binaries under ``media/YYYY/MM/<media_id>.<ext>``."""

    def __init__(self, media_dir: Path) -> None:
        self.media_dir = Path(media_dir)
        self._index_path = self.media_dir / "index.json"

    def _load_index(self) -> dict[str, dict[str, Any]]:
        if not self._index_path.is_file():
            return {}
        try:
            raw = json.loads(self._index_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        if not isinstance(raw, dict):
            return {}
        return {str(k): v for k, v in raw.items() if isinstance(v, dict)}

    def _save_index(self, index: dict[str, dict[str, Any]]) -> None:
        payload = json.dumps(index, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
        _atomic_write_bytes(self._index_path, payload)

    def save_bytes(
        self,
        data: bytes,
        mime_type: str,
        *,
        transcript: str | None = None,
    ) -> dict[str, Any]:
        """Validate, persist bytes to disk, update ``index.json``, and return metadata."""
        normalized_mime = _normalize_mime_type(mime_type)
        spec = ALLOWED_MIME_TYPES.get(normalized_mime)
        if spec is None:
            raise MediaValidationError(
                415,
                f"Unsupported media type: {mime_type!r}. "
                f"Allowed types: {', '.join(sorted(ALLOWED_MIME_TYPES))}",
            )

        kind, ext = spec
        size_bytes = len(data)
        max_bytes = MAX_IMAGE_BYTES if kind == "image" else MAX_AUDIO_BYTES
        if size_bytes > max_bytes:
            raise MediaValidationError(
                413,
                f"{kind.capitalize()} payload ({size_bytes} bytes) exceeds "
                f"maximum allowed size ({max_bytes} bytes).",
            )

        media_id = f"med_{uuid.uuid4().hex}"
        now = datetime.now(timezone.utc)
        rel_path = f"{now:%Y}/{now:%m}/{media_id}{ext}"
        target = self.media_dir / rel_path
        _atomic_write_bytes(target, data)

        meta: dict[str, Any] = {
            "id": media_id,
            "kind": kind,
            "mime_type": normalized_mime,
            "rel_path": rel_path,
            "size_bytes": size_bytes,
            "transcript": transcript,
        }
        index = self._load_index()
        index[media_id] = meta
        self._save_index(index)
        return dict(meta)

    def get_metadata(self, media_id: str) -> dict[str, Any] | None:
        """Return stored attachment metadata for ``media_id``, or ``None``."""
        meta = self._load_index().get(media_id)
        return dict(meta) if meta is not None else None

    def resolve_path(self, media_id: str) -> tuple[Path, str] | None:
        """Resolve ``media_id`` to a contained ``(file_path, mime_type)`` tuple."""
        meta = self.get_metadata(media_id)
        if meta is None:
            return None
        rel_path = meta.get("rel_path")
        mime_type = meta.get("mime_type")
        if not isinstance(rel_path, str) or not isinstance(mime_type, str):
            return None

        root = self.media_dir.resolve()
        candidate = (root / rel_path).resolve()
        if not candidate.is_relative_to(root):
            return None
        if not candidate.is_file():
            return None
        return candidate, mime_type

    def to_data_uri(self, media_id: str) -> str | None:
        """Encode stored media bytes as a ``data:<mime>;base64,...`` URI."""
        resolved = self.resolve_path(media_id)
        if resolved is None:
            return None
        file_path, mime_type = resolved
        encoded = base64.b64encode(file_path.read_bytes()).decode("ascii")
        return f"data:{mime_type};base64,{encoded}"
