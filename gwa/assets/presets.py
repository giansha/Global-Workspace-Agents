"""Curated desktop pet animation preset registry and safe atomic installer."""

from __future__ import annotations

import json
import shutil
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

import httpx

from gwa.assets.manager import AssetManager, PetManifest, UIConfig


class PresetFetchError(RuntimeError):
    """Raised when downloading or importing a curated pet preset fails."""


@dataclass(frozen=True)
class PetPresetSpec:
    """Metadata and upstream asset mapping for a curated pet animation preset."""

    id: str
    name: str
    version: str
    author: str
    source_repo: str
    raw_base_url: str
    state_files: dict[str, str]
    license_text: str
    default_size: dict[str, int] = field(
        default_factory=lambda: {"width": 180, "height": 180}
    )
    anchor: str = "bottom-right"


_DSH_PET_MIT_LICENSE = """\
MIT License

Copyright (c) 2026 PC2005-cloud

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

PET_PRESETS: dict[str, PetPresetSpec] = {
    "dsh-whale": PetPresetSpec(
        id="dsh-whale",
        name="DSH Whale Companion",
        version="1.0.0",
        author="PC2005-cloud (MIT)",
        source_repo="https://github.com/PC2005-cloud/dsh-pet",
        raw_base_url="https://raw.githubusercontent.com/PC2005-cloud/dsh-pet/main/dsh-pet/assets/webm",
        default_size={"width": 180, "height": 180},
        anchor="bottom-right",
        state_files={
            "idle": "待机呼吸休闲.webm",
            "thinking": "工作状态-思考冒泡.webm",
            "exploring": "工作状态-忙碌点按.webm",
            "talking": "工作状态-雀跃庆祝.webm",
            "proactive": "原地敲击桌面互动.webm",
            "approval": "工作状态-垂头叹气冒汗.webm",
            "sleeping": "原地小憩沉眠.webm",
            "dragging": "被鼠标拖拽悬空反馈.webm",
        },
        license_text=_DSH_PET_MIT_LICENSE,
    ),
}


def _resolve_local_webm_dir(from_dir: Path) -> Path:
    base = Path(from_dir).expanduser()
    if not base.is_dir():
        raise PresetFetchError(f"Preset source directory does not exist: {base}")
    candidates = (
        base / "dsh-pet" / "assets" / "webm",
        base / "assets" / "webm",
        base / "webm",
        base,
    )
    for candidate in candidates:
        if candidate.is_dir() and any(candidate.glob("*.webm")):
            return candidate
    raise PresetFetchError(
        f"No .webm preset assets found under {base} "
        "(checked dsh-pet/assets/webm, assets/webm, webm, and root)"
    )


def _download_with_retry(
    client: httpx.Client,
    url: str,
    *,
    max_retries: int = 2,
    timeout: float = 30.0,
) -> bytes:
    last_error: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            resp = client.get(url, timeout=timeout, follow_redirects=True)
            if 200 <= resp.status_code < 300:
                if not resp.content:
                    raise PresetFetchError(f"Downloaded empty asset from {url}")
                return resp.content
            last_error = PresetFetchError(
                f"HTTP {resp.status_code} while downloading {url}"
            )
            if 400 <= resp.status_code < 500 and resp.status_code != 429:
                raise last_error
        except PresetFetchError as exc:
            last_error = exc
            if "HTTP 4" in str(exc) and "HTTP 429" not in str(exc):
                raise
        except httpx.HTTPError as exc:
            last_error = PresetFetchError(f"Network error downloading {url}: {exc}")
        if attempt < max_retries:
            time.sleep(0.15 * (attempt + 1))
    assert last_error is not None
    raise last_error


def install_pet_preset(
    asset_manager: AssetManager,
    preset_id: str,
    *,
    from_dir: Path | None = None,
    activate: bool = False,
    overwrite: bool = True,
    http_client: httpx.Client | None = None,
    timeout: float = 30.0,
    max_retries: int = 2,
) -> tuple[PetManifest, UIConfig]:
    """Install a curated pet preset atomically into ``$AGENT_HOME/pets/<id>``.

    Stages all media, ``LICENSE.txt``, and ``manifest.json`` under
    ``$AGENT_HOME/pets/.staging-<uuid>``, validates with
    :meth:`AssetManager.validate_pet_dir`, and atomically swaps into place.
    Staging and backup directories are always cleaned up in ``finally`` so
    partial download failures never leave corrupt packs or leftover temp dirs.
    """
    spec = PET_PRESETS.get(preset_id)
    if spec is None:
        available = ", ".join(sorted(PET_PRESETS))
        raise ValueError(
            f"Unknown pet preset {preset_id!r}. Available presets: {available}"
        )

    pets_dir = asset_manager.pets_dir
    pets_dir.mkdir(parents=True, exist_ok=True)
    dest_dir = pets_dir / spec.id
    if dest_dir.exists() and not overwrite:
        raise ValueError(
            f"Pet preset '{spec.id}' is already installed at {dest_dir}"
        )

    staging_dir = pets_dir / f".staging-{uuid.uuid4().hex}"
    backup_dir: Path | None = None
    owns_client = False
    client = http_client

    try:
        anim_dir = staging_dir / "animations"
        anim_dir.mkdir(parents=True, exist_ok=True)

        states_manifest: dict[str, list[str]] = {}
        if from_dir is not None:
            local_webm_dir = _resolve_local_webm_dir(from_dir)
            for state, upstream_name in spec.state_files.items():
                src_file = local_webm_dir / upstream_name
                if not src_file.is_file():
                    raise PresetFetchError(
                        f"Missing preset animation file {upstream_name!r} "
                        f"for state {state!r} in {local_webm_dir}"
                    )
                rel_dest = f"animations/{state}.webm"
                shutil.copy2(src_file, staging_dir / rel_dest)
                states_manifest[state] = [rel_dest]
        else:
            if client is None:
                client = httpx.Client(timeout=timeout, follow_redirects=True)
                owns_client = True
            for state, upstream_name in spec.state_files.items():
                url = f"{spec.raw_base_url.rstrip('/')}/{quote(upstream_name)}"
                content = _download_with_retry(
                    client,
                    url,
                    max_retries=max_retries,
                    timeout=timeout,
                )
                rel_dest = f"animations/{state}.webm"
                (staging_dir / rel_dest).write_bytes(content)
                states_manifest[state] = [rel_dest]

        (staging_dir / "LICENSE.txt").write_text(spec.license_text, encoding="utf-8")
        manifest_payload = {
            "id": spec.id,
            "name": spec.name,
            "version": spec.version,
            "author": spec.author,
            "default_size": dict(spec.default_size),
            "anchor": spec.anchor,
            "states": states_manifest,
        }
        (staging_dir / "manifest.json").write_text(
            json.dumps(manifest_payload, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

        manifest = asset_manager.validate_pet_dir(staging_dir)
        manifest.builtin = False

        if dest_dir.exists():
            backup_dir = pets_dir / f".backup-{spec.id}-{uuid.uuid4().hex}"
            dest_dir.rename(backup_dir)
        try:
            staging_dir.rename(dest_dir)
        except Exception:
            if backup_dir is not None and backup_dir.exists() and not dest_dir.exists():
                backup_dir.rename(dest_dir)
            raise

        if activate:
            asset_manager.update_ui_config(active_pet=manifest.id)
        return manifest, asset_manager.get_ui_config()
    finally:
        if owns_client and client is not None:
            client.close()
        shutil.rmtree(staging_dir, ignore_errors=True)
        if backup_dir is not None:
            shutil.rmtree(backup_dir, ignore_errors=True)
