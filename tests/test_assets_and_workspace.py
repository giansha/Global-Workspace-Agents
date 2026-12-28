"""Tests for Task 5: AssetManager (pets, themes, UI config) and safe workspace export."""

from __future__ import annotations

import json
import tarfile
from pathlib import Path

import pytest

from gwa.assets.manager import AssetManager
from gwa.bootstrap import bootstrap_agent_home
from gwa.config import load_config
from gwa.storage.db import StateStore


def test_builtin_defaults_install_and_meta_kv_precedence(tmp_path: Path):
    cfg = load_config(agent_home=tmp_path)
    bootstrap_agent_home(cfg)
    store = StateStore(tmp_path / "state.db")
    mgr = AssetManager(tmp_path, store, cfg)

    pets = mgr.list_pets()
    assert any(p.id == "default-orb" and p.builtin for p in pets)
    themes = mgr.list_themes()
    assert {t.id for t in themes} >= {"default-light", "default-dark"}

    # Default SVG orb and theme CSS are readable and contain expected tokens
    orb_svg = mgr.resolve_pet_asset("default-orb", "animations/idle.svg")
    assert orb_svg.is_file() and "<svg" in orb_svg.read_text(encoding="utf-8")

    light_css = mgr.get_theme_css("default-light")
    dark_css = mgr.get_theme_css("default-dark")
    assert "--gwa-bubble-bg" in light_css and "#ffffff" in light_css.lower()
    assert "--gwa-bubble-bg" in dark_css and "#0f172a" in dark_css.lower()

    ui = mgr.get_ui_config()
    assert ui.active_pet == "default-orb"
    assert ui.active_theme == "default-light"
    assert ui.muted is False
    assert ui.sleeping is False

    # Runtime meta_kv update overrides config defaults across reloads
    mgr.update_ui_config(active_theme="default-dark", muted=True, sleeping=True)
    mgr2 = AssetManager(tmp_path, store, cfg)
    ui2 = mgr2.get_ui_config()
    assert ui2.active_theme == "default-dark"
    assert ui2.muted is True
    assert ui2.sleeping is True


def test_config_ui_defaults_used_when_meta_kv_unset(tmp_path: Path):
    (tmp_path / "config.toml").write_text(
        '[ui]\ndefault_pet = "default-orb"\ndefault_theme = "default-dark"\ndefault_muted = true\n',
        encoding="utf-8",
    )
    cfg = load_config(agent_home=tmp_path)
    bootstrap_agent_home(cfg)
    store = StateStore(tmp_path / "state.db")
    mgr = AssetManager(tmp_path, store, cfg)

    ui = mgr.get_ui_config()
    assert ui.active_pet == "default-orb"
    assert ui.active_theme == "default-dark"
    assert ui.muted is True
    assert ui.sleeping is False


def test_custom_pet_and_theme_install_override_and_remove(tmp_path: Path):
    cfg = load_config(agent_home=tmp_path)
    bootstrap_agent_home(cfg)
    store = StateStore(tmp_path / "state.db")
    mgr = AssetManager(tmp_path, store, cfg)

    # Built-in packs without user overrides cannot be removed
    with pytest.raises(ValueError, match="built-in"):
        mgr.remove_pet("default-orb")
    with pytest.raises(ValueError, match="built-in"):
        mgr.remove_theme("default-light")

    # Install custom pet pack
    src_pet = tmp_path / "src_momo"
    (src_pet / "animations").mkdir(parents=True)
    (src_pet / "animations" / "idle.svg").write_text("<svg></svg>", encoding="utf-8")
    (src_pet / "manifest.json").write_text(
        json.dumps(
            {
                "id": "momo-cat",
                "name": "Momo Cat",
                "version": "1.0.0",
                "author": "custom",
                "states": {"idle": ["animations/idle.svg"]},
            }
        ),
        encoding="utf-8",
    )
    installed_pet = mgr.install_pet(src_pet)
    assert installed_pet.id == "momo-cat" and installed_pet.builtin is False
    assert mgr.get_pet("momo-cat") is not None
    assert mgr.resolve_pet_asset("momo-cat", "animations/idle.svg").is_file()

    mgr.update_ui_config(active_pet="momo-cat")
    assert mgr.get_ui_config().active_pet == "momo-cat"

    assert mgr.remove_pet("momo-cat") is True
    assert mgr.remove_pet("momo-cat") is False
    assert mgr.get_pet("momo-cat") is None

    # User pack overriding built-in ID takes precedence and restoring removes override
    override_pet = tmp_path / "override_orb"
    (override_pet / "animations").mkdir(parents=True)
    (override_pet / "animations" / "idle.svg").write_text("<svg id='custom'></svg>", encoding="utf-8")
    (override_pet / "manifest.json").write_text(
        json.dumps(
            {
                "id": "default-orb",
                "name": "Custom Orb",
                "version": "2.0.0",
                "states": {"idle": ["animations/idle.svg"]},
            }
        ),
        encoding="utf-8",
    )
    mgr.install_pet(override_pet)
    pet_info, _ = mgr.get_pet("default-orb")
    assert pet_info.name == "Custom Orb" and pet_info.builtin is False
    assert mgr.remove_pet("default-orb") is True
    restored, _ = mgr.get_pet("default-orb")
    assert restored.builtin is True

    # Install and remove custom theme pack
    src_theme = tmp_path / "src_paper"
    src_theme.mkdir()
    (src_theme / "theme.css").write_text(":root { --gwa-bubble-bg: #fff8e7; }\n", encoding="utf-8")
    (src_theme / "manifest.json").write_text(
        json.dumps(
            {
                "id": "warm-paper",
                "name": "Warm Paper",
                "version": "1.0.0",
                "mode": "light",
                "tokens": {"bubble_bg": "#fff8e7"},
                "stylesheet": "theme.css",
            }
        ),
        encoding="utf-8",
    )
    installed_theme = mgr.install_theme(src_theme)
    assert installed_theme.id == "warm-paper" and installed_theme.builtin is False
    assert "#fff8e7" in mgr.get_theme_css("warm-paper")
    assert mgr.remove_theme("warm-paper") is True
    assert mgr.get_theme("warm-paper") is None


def test_pet_and_theme_validation_rejects_bad_ids_and_extensions(tmp_path: Path):
    cfg = load_config(agent_home=tmp_path)
    bootstrap_agent_home(cfg)
    store = StateStore(tmp_path / "state.db")
    mgr = AssetManager(tmp_path, store, cfg)

    # Invalid ID regex
    bad_id = tmp_path / "bad_id"
    (bad_id / "animations").mkdir(parents=True)
    (bad_id / "animations" / "idle.svg").write_text("<svg></svg>", encoding="utf-8")
    (bad_id / "manifest.json").write_text(
        json.dumps({"id": "BAD/ID!", "name": "Bad", "version": "1.0.0", "states": {"idle": ["animations/idle.svg"]}}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="id"):
        mgr.validate_pet_dir(bad_id)

    # Missing idle state
    no_idle = tmp_path / "no_idle"
    (no_idle / "animations").mkdir(parents=True)
    (no_idle / "animations" / "think.svg").write_text("<svg></svg>", encoding="utf-8")
    (no_idle / "manifest.json").write_text(
        json.dumps({"id": "no-idle", "name": "No Idle", "version": "1.0.0", "states": {"thinking": ["animations/think.svg"]}}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="idle"):
        mgr.validate_pet_dir(no_idle)

    # Disallowed animation extension
    bad_ext = tmp_path / "bad_ext"
    (bad_ext / "animations").mkdir(parents=True)
    (bad_ext / "animations" / "idle.js").write_text("alert(1)", encoding="utf-8")
    (bad_ext / "manifest.json").write_text(
        json.dumps({"id": "bad-ext", "name": "Bad Ext", "version": "1.0.0", "states": {"idle": ["animations/idle.js"]}}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="extension"):
        mgr.validate_pet_dir(bad_ext)

    # Unknown active pet/theme rejected
    with pytest.raises(ValueError):
        mgr.update_ui_config(active_pet="does-not-exist")
    with pytest.raises(ValueError):
        mgr.update_ui_config(active_theme="does-not-exist")


def test_pet_traversal_rejected_and_export_excludes_secrets(tmp_path: Path):
    cfg = load_config(agent_home=tmp_path)
    bootstrap_agent_home(cfg)
    (tmp_path / "config.toml").write_text('api_key = "sk-secret"\n', encoding="utf-8")
    (tmp_path / ".env").write_text("GWA_API_KEY=sk-secret\n", encoding="utf-8")
    (tmp_path / "logs" / "traces.jsonl").write_text("{}\n", encoding="utf-8")
    (tmp_path / "workspace" / ".cache").mkdir(parents=True, exist_ok=True)
    (tmp_path / "workspace" / ".cache" / "junk.bin").write_bytes(b"cache")
    (tmp_path / "workspace" / "__pycache__").mkdir(parents=True, exist_ok=True)
    (tmp_path / "workspace" / "__pycache__" / "mod.cpython-312.pyc").write_bytes(b"pyc")
    (tmp_path / "workspace" / "notes" / "hello.md").write_text("hi\n", encoding="utf-8")
    (tmp_path / "skills" / "demo").mkdir(parents=True, exist_ok=True)
    (tmp_path / "skills" / "demo" / "SKILL.md").write_text("---\nname: demo\ndescription: d\n---\n", encoding="utf-8")

    store = StateStore(tmp_path / "state.db")
    store.initialize()
    mgr = AssetManager(tmp_path, store, cfg)

    # Review Focus #4: asset path traversal
    with pytest.raises(ValueError):
        mgr.resolve_pet_asset("default-orb", "../../config.toml")
    with pytest.raises(ValueError):
        mgr.resolve_pet_asset("default-orb", "/etc/passwd")
    with pytest.raises(ValueError):
        mgr.resolve_pet_asset("../default-orb", "animations/idle.svg")

    # Missing legitimate asset raises FileNotFoundError
    with pytest.raises(FileNotFoundError):
        mgr.resolve_pet_asset("default-orb", "animations/missing.gif")

    # Review Focus #4: manifest referencing file outside pack dir
    bad_pack = tmp_path / "bad_pet"
    bad_pack.mkdir()
    (bad_pack / "manifest.json").write_text(
        json.dumps(
            {
                "id": "bad-pet",
                "name": "Bad",
                "version": "1.0.0",
                "states": {"idle": ["../SELF.md"]},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        mgr.validate_pet_dir(bad_pack)

    # Review Focus #4: symlink inside pack dir escaping outside
    sym_pack = tmp_path / "sym_pet"
    (sym_pack / "animations").mkdir(parents=True)
    (sym_pack / "animations" / "idle.svg").symlink_to(tmp_path / "config.toml")
    (sym_pack / "manifest.json").write_text(
        json.dumps(
            {
                "id": "sym-pet",
                "name": "Sym",
                "version": "1.0.0",
                "states": {"idle": ["animations/idle.svg"]},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        mgr.validate_pet_dir(sym_pack)

    # Review Focus #4: workspace export excludes secrets, state.db, logs, .cache, __pycache__
    archive = mgr.export_workspace_archive(tmp_path / "export.tar.gz")
    with tarfile.open(archive, "r:gz") as tf:
        names = tf.getnames()
    assert any(n.endswith("SELF.md") for n in names)
    assert any(n.endswith("permissions.toml") for n in names)
    assert any(n.endswith("mcp.json") for n in names)
    assert any(n.endswith("workspace/notes/hello.md") for n in names)
    assert any(n.endswith("skills/demo/SKILL.md") for n in names)
    assert not any(
        "config.toml" in n
        or ".env" in n
        or "state.db" in n
        or n.startswith("logs/")
        or "/logs/" in n
        or ".cache" in n
        or "__pycache__" in n
        for n in names
    )
