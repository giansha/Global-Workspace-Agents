"""Tests for Task 2: dsh-whale MIT pet preset installer, API endpoint, and gwa desktop CLI."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from click.testing import CliRunner

from gwa.assets.manager import AssetManager
from gwa.assets.presets import PET_PRESETS, PresetFetchError, install_pet_preset
from gwa.cli.harness_cmds import resolve_desktop_dir
from gwa.cli.main import cli
from gwa.config import GWAConfig
from gwa.runtime.server import create_app
from gwa.storage.db import StateStore


def _make_local_dsh_pet_dir(root: Path, *, marker: bytes = b"fakewebm") -> Path:
    webm_dir = root / "dsh-pet" / "assets" / "webm"
    webm_dir.mkdir(parents=True, exist_ok=True)
    for upstream_name in PET_PRESETS["dsh-whale"].state_files.values():
        (webm_dir / upstream_name).write_bytes(b"\x1a\x45\xdf\xa3" + marker)
    return root


def _make_asset_manager(home: Path) -> AssetManager:
    cfg = GWAConfig(agent_home=home)
    store = StateStore(home / "state.db")
    store.initialize()
    return AssetManager(home, store, cfg)


def test_install_dsh_whale_from_dir_and_validates_license(tmp_path: Path):
    src = _make_local_dsh_pet_dir(tmp_path / "src_dsh")
    home = tmp_path / "agent"
    mgr = _make_asset_manager(home)

    pet, ui = install_pet_preset(mgr, "dsh-whale", from_dir=src, activate=True)
    assert pet.id == "dsh-whale"
    assert pet.name == "DSH Whale Companion"
    assert pet.version == "1.0.0"
    assert pet.author == "PC2005-cloud (MIT)"
    assert pet.default_size == {"width": 180, "height": 180}
    assert pet.anchor == "bottom-right"
    assert ui.active_pet == "dsh-whale"

    license_text = (home / "pets" / "dsh-whale" / "LICENSE.txt").read_text(encoding="utf-8")
    assert "MIT License" in license_text
    assert "Copyright (c) 2026 PC2005-cloud" in license_text
    assert "Permission is hereby granted, free of charge" in license_text

    expected_states = {
        "idle",
        "thinking",
        "exploring",
        "talking",
        "proactive",
        "approval",
        "sleeping",
        "dragging",
    }
    assert set(pet.states.keys()) == expected_states
    for state, rels in pet.states.items():
        assert rels == [f"animations/{state}.webm"]
        assert (home / "pets" / "dsh-whale" / rels[0]).is_file()

    # Unknown preset raises ValueError
    with pytest.raises(ValueError, match="Unknown pet preset"):
        install_pet_preset(mgr, "no-such-preset")

    # Supports <from_dir>/assets/webm and <from_dir>/webm layouts too
    alt_src = tmp_path / "alt_dsh" / "webm"
    alt_src.mkdir(parents=True)
    for upstream_name in PET_PRESETS["dsh-whale"].state_files.values():
        (alt_src / upstream_name).write_bytes(b"\x1a\x45\xdf\xa3alt")
    pet2, _ = install_pet_preset(mgr, "dsh-whale", from_dir=tmp_path / "alt_dsh", overwrite=True)
    assert pet2.id == "dsh-whale"
    assert (home / "pets" / "dsh-whale" / "animations" / "idle.webm").read_bytes().endswith(b"alt")

    # overwrite=False refuses replacing existing pack
    with pytest.raises(ValueError, match="already installed"):
        install_pet_preset(mgr, "dsh-whale", from_dir=src, overwrite=False)


def test_install_dsh_whale_http_failure_cleans_staging_and_preserves_existing(tmp_path: Path):
    # Review Focus #2: partial download failure must leave zero staging dirs or corrupt pack
    home = tmp_path / "agent"
    mgr = _make_asset_manager(home)

    # First, verify clean failure when no prior pack exists
    calls = 0

    def failing_handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls <= 3:
            return httpx.Response(200, content=b"\x1a\x45\xdf\xa3ok")
        return httpx.Response(500, text="upstream boom")

    client = httpx.Client(transport=httpx.MockTransport(failing_handler))
    with pytest.raises(PresetFetchError):
        install_pet_preset(mgr, "dsh-whale", http_client=client)

    pets_dir = home / "pets"
    assert not (pets_dir / "dsh-whale").exists()
    assert not list(pets_dir.glob(".staging-*"))

    # Next, install a valid pack, then fail mid-download during overwrite and confirm preservation
    src = _make_local_dsh_pet_dir(tmp_path / "good_dsh", marker=b"original")
    install_pet_preset(mgr, "dsh-whale", from_dir=src, activate=True)
    orig_bytes = (pets_dir / "dsh-whale" / "animations" / "idle.webm").read_bytes()

    calls = 0
    client2 = httpx.Client(transport=httpx.MockTransport(failing_handler))
    with pytest.raises(PresetFetchError):
        install_pet_preset(mgr, "dsh-whale", overwrite=True, http_client=client2)

    assert (pets_dir / "dsh-whale" / "animations" / "idle.webm").read_bytes() == orig_bytes
    assert not list(pets_dir.glob(".staging-*"))
    assert not list(pets_dir.glob(".backup-*"))


def test_install_dsh_whale_http_success_encodes_urls(tmp_path: Path):
    home = tmp_path / "agent"
    mgr = _make_asset_manager(home)
    requested_urls: list[str] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        return httpx.Response(200, content=b"\x1a\x45\xdf\xa3webm")

    client = httpx.Client(transport=httpx.MockTransport(ok_handler))
    pet, ui = install_pet_preset(mgr, "dsh-whale", activate=True, http_client=client)
    assert pet.id == "dsh-whale"
    assert ui.active_pet == "dsh-whale"
    assert len(requested_urls) == 8
    assert all(
        url.startswith("https://raw.githubusercontent.com/PC2005-cloud/dsh-pet/main/dsh-pet/assets/webm/")
        for url in requested_urls
    )
    assert all(url.endswith(".webm") for url in requested_urls)


@pytest.mark.asyncio
async def test_api_install_preset_and_cli_desktop_missing_build_hint(tmp_path: Path, monkeypatch):
    src = _make_local_dsh_pet_dir(tmp_path / "src_dsh")
    home = tmp_path / "agent"

    # CLI offline install-preset --json
    res = CliRunner().invoke(
        cli,
        [
            "pet",
            "install-preset",
            "dsh-whale",
            "--from-dir",
            str(src),
            "--set",
            "--agent-home",
            str(home),
            "--json",
        ],
    )
    assert res.exit_code == 0, res.output
    payload = json.loads(res.stdout)
    assert payload["ok"] is True
    assert payload["data"]["pet"]["id"] == "dsh-whale"
    assert payload["data"]["ui"]["active_pet"] == "dsh-whale"

    # API unknown preset returns HTTP 400; successful install emits ui_config_updated
    app = create_app(GWAConfig(agent_home=home))
    async with app.router.lifespan_context(app):
        engine = app.state.engine
        q = engine.subscribe()
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client:
                r400 = await client.post("/api/pets/install-preset", json={"preset": "nonexistent"})
                assert r400.status_code == 400

                # Mock upstream HTTP failure -> 502
                def boom(_preset_mgr, _preset_id, **_kwargs):
                    raise PresetFetchError("network down")

                monkeypatch.setattr("gwa.runtime.server.install_pet_preset", boom)
                r502 = await client.post("/api/pets/install-preset", json={"preset": "dsh-whale"})
                assert r502.status_code == 502

                # Mock successful install -> 200 and emits ui_config_updated when activate=True
                def fake_ok(mgr, _preset_id, *, activate=False, **_kwargs):
                    pet, ui = install_pet_preset(mgr, "dsh-whale", from_dir=src, activate=activate)
                    return pet, ui

                monkeypatch.setattr("gwa.runtime.server.install_pet_preset", fake_ok)
                r200 = await client.post(
                    "/api/pets/install-preset",
                    json={"preset": "dsh-whale", "activate": True},
                )
                assert r200.status_code == 200, r200.text
                body = r200.json()
                assert body["installed"] is True
                assert body["pet"]["id"] == "dsh-whale"
                assert body["ui"]["active_pet"] == "dsh-whale"

                ev = q.get_nowait()
                assert ev.type == "ui_config_updated"
                assert ev.payload["active_pet"] == "dsh-whale"
        finally:
            engine.unsubscribe(q)

    # `gwa desktop` prints actionable setup instructions if desktop dir has no built dist/
    empty_desk = tmp_path / "empty_desktop"
    empty_desk.mkdir()
    monkeypatch.setenv("GWA_DESKTOP_DIR", str(empty_desk))
    assert resolve_desktop_dir() == empty_desk
    dres = CliRunner().invoke(cli, ["desktop", "--agent-home", str(home)])
    assert dres.exit_code != 0
    assert "npm install" in dres.output and "npm run build" in dres.output
