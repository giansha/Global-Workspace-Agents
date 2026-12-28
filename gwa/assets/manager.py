"""Declarative Pet Pack, Theme Pack, UI config, and safe workspace archive manager."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import tarfile
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from gwa.config import GWAConfig
from gwa.storage.db import StateStore

logger = logging.getLogger(__name__)

ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
ALLOWED_ANIMATION_EXTENSIONS: frozenset[str] = frozenset(
    {".gif", ".webp", ".webm", ".png", ".svg"}
)
_VALID_THEME_MODES: frozenset[str] = frozenset({"light", "dark"})

# SQLite meta_kv keys used for runtime UI persistence
_META_ACTIVE_PET = "active_pet"
_META_ACTIVE_THEME = "active_theme"
_META_PET_MUTED = "pet_muted"
_META_PET_SLEEPING = "pet_sleeping"

# Safe workspace archive allowlist & exclusions
_EXPORT_FILES: tuple[str, ...] = ("SELF.md", "permissions.toml", "mcp.json")
_EXPORT_DIRS: tuple[str, ...] = ("workspace", "skills", "pets", "themes")
_EXPORT_EXCLUDED_DIRS: frozenset[str] = frozenset({".cache", "__pycache__", ".git", "logs"})
_EXPORT_EXCLUDED_FILES: frozenset[str] = frozenset(
    {"config.toml", ".env", "state.db", "state.db-wal", "state.db-shm"}
)
_EXPORT_EXCLUDED_SUFFIXES: tuple[str, ...] = (".pyc", ".pyo")


@dataclass
class PetManifest:
    """Validated metadata describing a declarative pet animation pack."""

    id: str
    name: str
    version: str
    author: str = "custom"
    default_size: dict[str, int] = field(
        default_factory=lambda: {"width": 160, "height": 160}
    )
    anchor: str = "bottom-right"
    states: dict[str, list[str]] = field(default_factory=dict)
    builtin: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ThemeManifest:
    """Validated metadata describing a declarative CSS theme pack."""

    id: str
    name: str
    version: str
    mode: Literal["light", "dark"] = "light"
    tokens: dict[str, str] = field(default_factory=dict)
    stylesheet: str = "theme.css"
    builtin: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class UIConfig:
    """Resolved companion UI runtime state (meta_kv overriding config defaults)."""

    active_pet: str
    active_theme: str
    muted: bool
    sleeping: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _validate_id(pack_id: str, kind: str = "pack") -> str:
    if not isinstance(pack_id, str) or not ID_PATTERN.match(pack_id):
        raise ValueError(
            f"Invalid {kind} id {pack_id!r}: must match {ID_PATTERN.pattern}"
        )
    return pack_id


def _safe_resolve_under(base_dir: Path, rel_path: str) -> Path:
    """Resolve ``rel_path`` under ``base_dir`` and reject traversal or symlink escape."""
    if not isinstance(rel_path, str) or not rel_path or "\x00" in rel_path:
        raise ValueError(f"Invalid asset path: {rel_path!r}")
    normalized = rel_path.replace("\\", "/")
    pure = PurePosixPath(normalized)
    if pure.is_absolute() or normalized.startswith("/") or ".." in pure.parts:
        raise ValueError(f"Path traversal rejected: {rel_path!r}")
    if re.match(r"^[A-Za-z]:", normalized):
        raise ValueError(f"Absolute drive path rejected: {rel_path!r}")

    base_resolved = base_dir.resolve()
    candidate = base_dir / Path(*pure.parts)
    resolved = candidate.resolve()
    if not resolved.is_relative_to(base_resolved) or resolved == base_resolved:
        raise ValueError(f"Asset path escapes pack directory: {rel_path!r}")
    return resolved


def _read_manifest_json(pack_dir: Path) -> dict[str, Any]:
    if not pack_dir.is_dir():
        raise ValueError(f"Pack directory does not exist: {pack_dir}")
    manifest_path = _safe_resolve_under(pack_dir, "manifest.json")
    if not manifest_path.is_file():
        raise ValueError(f"Missing manifest.json in {pack_dir}")
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in {manifest_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"manifest.json in {pack_dir} must be a JSON object")
    return data


def _require_nonempty_str(data: dict[str, Any], key: str, kind: str) -> str:
    val = data.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"{kind} manifest missing non-empty string field {key!r}")
    return val.strip()


def _parse_bool_meta(raw: str | None, default: bool) -> bool:
    if raw is None:
        return default
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    return default


def _ensure_no_escaping_symlinks(root_dir: Path) -> None:
    root_resolved = root_dir.resolve()
    for dirpath, dirnames, filenames in os.walk(root_dir, followlinks=False):
        dp = Path(dirpath)
        for name in (*dirnames, *filenames):
            entry = dp / name
            if entry.is_symlink():
                target = entry.resolve()
                if not target.is_relative_to(root_resolved):
                    raise ValueError(
                        f"Symlink escapes pack directory: {entry.relative_to(root_dir)}"
                    )


def _atomic_copy_dir(source: Path, dest: Path) -> None:
    """Copy ``source`` directory to ``dest`` atomically inside ``dest.parent``."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if source.resolve() == dest.resolve():
        return
    tmp_parent = Path(tempfile.mkdtemp(prefix=".install-", dir=str(dest.parent)))
    tmp_target = tmp_parent / dest.name
    backup: Path | None = None
    try:
        shutil.copytree(source, tmp_target, symlinks=False)
        if dest.exists():
            backup = tmp_parent / f".backup-{dest.name}"
            dest.rename(backup)
        tmp_target.rename(dest)
    except Exception:
        if backup is not None and backup.exists() and not dest.exists():
            backup.rename(dest)
        raise
    finally:
        shutil.rmtree(tmp_parent, ignore_errors=True)


def _should_exclude_export_path(rel_parts: tuple[str, ...]) -> bool:
    if not rel_parts:
        return False
    for part in rel_parts[:-1]:
        if part in _EXPORT_EXCLUDED_DIRS:
            return True
    name = rel_parts[-1]
    if (
        name in _EXPORT_EXCLUDED_DIRS
        or name in _EXPORT_EXCLUDED_FILES
        or name.startswith(".env.")
        or name.endswith(_EXPORT_EXCLUDED_SUFFIXES)
    ):
        return True
    return False


class AssetManager:
    """Manages built-in and user-installed pet packs, CSS themes, UI state, and workspace exports."""

    def __init__(self, agent_home: Path, store: StateStore, config: GWAConfig) -> None:
        self.agent_home = Path(agent_home)
        self.store = store
        self.config = config
        self.pets_dir = self.agent_home / "pets"
        self.themes_dir = self.agent_home / "themes"
        defaults_root = Path(__file__).resolve().parent / "defaults"
        self.builtin_pets_dir = defaults_root / "pets"
        self.builtin_themes_dir = defaults_root / "themes"

    # ------------------------------------------------------------------
    # Internal meta_kv helpers (works even before store.initialize())
    # ------------------------------------------------------------------

    def _get_meta(self, key: str) -> str | None:
        with self.store._connect() as conn:
            tbl = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta_kv'"
            ).fetchone()
            if tbl is None:
                return None
            row = conn.execute(
                "SELECT value FROM meta_kv WHERE key = ?", (key,)
            ).fetchone()
        return str(row["value"]) if row is not None else None

    def _set_meta_many(self, items: dict[str, str]) -> None:
        if not items:
            return
        with self.store._write_lock, self.store._connect() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS meta_kv (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            conn.execute("BEGIN IMMEDIATE;")
            try:
                for key, value in items.items():
                    conn.execute(
                        """
                        INSERT INTO meta_kv(key, value) VALUES(?, ?)
                        ON CONFLICT(key) DO UPDATE SET value = excluded.value
                        """,
                        (key, value),
                    )
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    # ------------------------------------------------------------------
    # Pet packs
    # ------------------------------------------------------------------

    def validate_pet_dir(self, pack_dir: Path) -> PetManifest:
        """Validate a pet pack directory and return its parsed ``PetManifest``."""
        pack_dir = Path(pack_dir)
        data = _read_manifest_json(pack_dir)
        pet_id = _validate_id(data.get("id", ""), kind="pet")
        name = _require_nonempty_str(data, "name", "pet")
        version = _require_nonempty_str(data, "version", "pet")

        author_raw = data.get("author", "custom")
        if not isinstance(author_raw, str):
            raise ValueError("pet manifest 'author' must be a string")

        raw_size = data.get("default_size", {"width": 160, "height": 160})
        if not isinstance(raw_size, dict):
            raise ValueError("pet manifest 'default_size' must be an object")
        width = raw_size.get("width", 160)
        height = raw_size.get("height", 160)
        if (
            isinstance(width, bool)
            or isinstance(height, bool)
            or not (isinstance(width, int) and width > 0 and isinstance(height, int) and height > 0)
        ):
            raise ValueError("pet manifest 'default_size' width and height must be positive ints")

        anchor_raw = data.get("anchor", "bottom-right")
        if not isinstance(anchor_raw, str) or not anchor_raw.strip():
            raise ValueError("pet manifest 'anchor' must be a non-empty string")

        states_raw = data.get("states")
        if not isinstance(states_raw, dict):
            raise ValueError("pet manifest missing 'states' object")
        idle_files = states_raw.get("idle")
        if not isinstance(idle_files, list) or not idle_files:
            raise ValueError("pet manifest requires a non-empty 'states.idle' list")

        _ensure_no_escaping_symlinks(pack_dir)

        states: dict[str, list[str]] = {}
        for state_name, files in states_raw.items():
            if not isinstance(state_name, str) or not state_name.strip():
                raise ValueError(f"Invalid pet state name: {state_name!r}")
            if not isinstance(files, list) or not all(isinstance(p, str) for p in files):
                raise ValueError(f"pet state {state_name!r} must be a list of file paths")
            if state_name == "idle" and not files:
                raise ValueError("pet manifest requires a non-empty 'states.idle' list")

            validated_files: list[str] = []
            for rel_path in files:
                resolved = _safe_resolve_under(pack_dir, rel_path)
                ext = resolved.suffix.lower()
                if ext not in ALLOWED_ANIMATION_EXTENSIONS:
                    raise ValueError(
                        f"Disallowed pet animation extension {ext!r} for {rel_path!r} "
                        f"(allowed: {sorted(ALLOWED_ANIMATION_EXTENSIONS)})"
                    )
                if not resolved.is_file():
                    raise ValueError(f"Pet animation file not found: {rel_path!r}")
                validated_files.append(rel_path.replace("\\", "/"))
            states[state_name] = validated_files

        return PetManifest(
            id=pet_id,
            name=name,
            version=version,
            author=author_raw,
            default_size={"width": width, "height": height},
            anchor=anchor_raw.strip(),
            states=states,
            builtin=False,
        )

    def list_pets(self) -> list[PetManifest]:
        """Return merged built-in and user-installed pet packs (user wins on ID collision)."""
        merged: dict[str, PetManifest] = {}
        if self.builtin_pets_dir.is_dir():
            for child in sorted(self.builtin_pets_dir.iterdir()):
                if not child.is_dir():
                    continue
                try:
                    manifest = self.validate_pet_dir(child)
                    manifest.builtin = True
                    merged[manifest.id] = manifest
                except ValueError as exc:
                    logger.warning("Skipping invalid built-in pet pack %s: %s", child, exc)

        if self.pets_dir.is_dir():
            for child in sorted(self.pets_dir.iterdir()):
                if not child.is_dir() or child.name.startswith("."):
                    continue
                try:
                    manifest = self.validate_pet_dir(child)
                    manifest.builtin = False
                    merged[manifest.id] = manifest
                except ValueError as exc:
                    logger.warning("Skipping invalid user pet pack %s: %s", child, exc)

        return sorted(merged.values(), key=lambda m: m.id)

    def get_pet(self, pet_id: str) -> tuple[PetManifest, Path] | None:
        """Look up a pet pack by ID, preferring user-installed packs over built-ins."""
        if not isinstance(pet_id, str) or not ID_PATTERN.match(pet_id):
            return None

        user_dir = self.pets_dir / pet_id
        if user_dir.is_dir():
            try:
                manifest = self.validate_pet_dir(user_dir)
                manifest.builtin = False
                return manifest, user_dir
            except ValueError as exc:
                logger.warning("Invalid user pet pack %s: %s", user_dir, exc)
                return None

        builtin_dir = self.builtin_pets_dir / pet_id
        if builtin_dir.is_dir():
            manifest = self.validate_pet_dir(builtin_dir)
            manifest.builtin = True
            return manifest, builtin_dir

        return None

    def install_pet(self, source: Path) -> PetManifest:
        """Validate and install a pet pack directory into ``$AGENT_HOME/pets/<id>/``."""
        src = Path(source)
        manifest = self.validate_pet_dir(src)
        dest = self.pets_dir / manifest.id
        _atomic_copy_dir(src, dest)
        manifest.builtin = False
        return manifest

    def remove_pet(self, pet_id: str) -> bool:
        """Remove a user-installed pet pack (built-in-only packs cannot be removed)."""
        _validate_id(pet_id, kind="pet")
        user_dir = self.pets_dir / pet_id
        if user_dir.is_dir():
            shutil.rmtree(user_dir)
            return True
        if (self.builtin_pets_dir / pet_id).is_dir():
            raise ValueError(f"Cannot remove built-in pet pack: {pet_id!r}")
        return False

    def resolve_pet_asset(self, pet_id: str, rel_path: str) -> Path:
        """Resolve an asset file inside a pet pack with strict traversal/symlink checks."""
        _validate_id(pet_id, kind="pet")
        found = self.get_pet(pet_id)
        if found is None:
            raise FileNotFoundError(f"Pet pack not found: {pet_id!r}")
        _, pack_dir = found
        resolved = _safe_resolve_under(pack_dir, rel_path)
        if not resolved.is_file():
            raise FileNotFoundError(f"Pet asset not found: {pet_id}/{rel_path}")
        return resolved

    # ------------------------------------------------------------------
    # Theme packs
    # ------------------------------------------------------------------

    def validate_theme_dir(self, pack_dir: Path) -> ThemeManifest:
        """Validate a theme pack directory and return its parsed ``ThemeManifest``."""
        pack_dir = Path(pack_dir)
        data = _read_manifest_json(pack_dir)
        theme_id = _validate_id(data.get("id", ""), kind="theme")
        name = _require_nonempty_str(data, "name", "theme")
        version = _require_nonempty_str(data, "version", "theme")

        mode = data.get("mode", "light")
        if mode not in _VALID_THEME_MODES:
            raise ValueError(
                f"Invalid theme mode {mode!r}: expected one of {sorted(_VALID_THEME_MODES)}"
            )

        tokens_raw = data.get("tokens", {})
        if not isinstance(tokens_raw, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in tokens_raw.items()
        ):
            raise ValueError("theme manifest 'tokens' must be a dict of string -> string")

        stylesheet = data.get("stylesheet", "theme.css")
        if not isinstance(stylesheet, str) or not stylesheet.strip():
            raise ValueError("theme manifest 'stylesheet' must be a non-empty string")

        _ensure_no_escaping_symlinks(pack_dir)

        css_path = _safe_resolve_under(pack_dir, stylesheet)
        if css_path.suffix.lower() != ".css":
            raise ValueError(f"Theme stylesheet must end with .css: {stylesheet!r}")
        if not css_path.is_file():
            raise ValueError(f"Theme stylesheet file not found: {stylesheet!r}")

        return ThemeManifest(
            id=theme_id,
            name=name,
            version=version,
            mode=mode,
            tokens=dict(tokens_raw),
            stylesheet=stylesheet.replace("\\", "/"),
            builtin=False,
        )

    def list_themes(self) -> list[ThemeManifest]:
        """Return merged built-in and user-installed theme packs (user wins on ID collision)."""
        merged: dict[str, ThemeManifest] = {}
        if self.builtin_themes_dir.is_dir():
            for child in sorted(self.builtin_themes_dir.iterdir()):
                if not child.is_dir():
                    continue
                try:
                    manifest = self.validate_theme_dir(child)
                    manifest.builtin = True
                    merged[manifest.id] = manifest
                except ValueError as exc:
                    logger.warning("Skipping invalid built-in theme pack %s: %s", child, exc)

        if self.themes_dir.is_dir():
            for child in sorted(self.themes_dir.iterdir()):
                if not child.is_dir() or child.name.startswith("."):
                    continue
                try:
                    manifest = self.validate_theme_dir(child)
                    manifest.builtin = False
                    merged[manifest.id] = manifest
                except ValueError as exc:
                    logger.warning("Skipping invalid user theme pack %s: %s", child, exc)

        return sorted(merged.values(), key=lambda m: m.id)

    def get_theme(self, theme_id: str) -> tuple[ThemeManifest, Path] | None:
        """Look up a theme pack by ID, preferring user-installed packs over built-ins."""
        if not isinstance(theme_id, str) or not ID_PATTERN.match(theme_id):
            return None

        user_dir = self.themes_dir / theme_id
        if user_dir.is_dir():
            try:
                manifest = self.validate_theme_dir(user_dir)
                manifest.builtin = False
                return manifest, user_dir
            except ValueError as exc:
                logger.warning("Invalid user theme pack %s: %s", user_dir, exc)
                return None

        builtin_dir = self.builtin_themes_dir / theme_id
        if builtin_dir.is_dir():
            manifest = self.validate_theme_dir(builtin_dir)
            manifest.builtin = True
            return manifest, builtin_dir

        return None

    def install_theme(self, source: Path) -> ThemeManifest:
        """Validate and install a theme pack directory into ``$AGENT_HOME/themes/<id>/``."""
        src = Path(source)
        manifest = self.validate_theme_dir(src)
        dest = self.themes_dir / manifest.id
        _atomic_copy_dir(src, dest)
        manifest.builtin = False
        return manifest

    def remove_theme(self, theme_id: str) -> bool:
        """Remove a user-installed theme pack (built-in-only packs cannot be removed)."""
        _validate_id(theme_id, kind="theme")
        user_dir = self.themes_dir / theme_id
        if user_dir.is_dir():
            shutil.rmtree(user_dir)
            return True
        if (self.builtin_themes_dir / theme_id).is_dir():
            raise ValueError(f"Cannot remove built-in theme pack: {theme_id!r}")
        return False

    def get_theme_css(self, theme_id: str) -> str:
        """Read and return the CSS stylesheet content for ``theme_id``."""
        _validate_id(theme_id, kind="theme")
        found = self.get_theme(theme_id)
        if found is None:
            raise FileNotFoundError(f"Theme pack not found: {theme_id!r}")
        manifest, pack_dir = found
        css_path = _safe_resolve_under(pack_dir, manifest.stylesheet)
        if not css_path.is_file():
            raise FileNotFoundError(f"Theme stylesheet not found: {theme_id}/{manifest.stylesheet}")
        return css_path.read_text(encoding="utf-8")

    # ------------------------------------------------------------------
    # Runtime UI config (meta_kv overrides config.toml [ui] defaults)
    # ------------------------------------------------------------------

    def get_ui_config(self) -> UIConfig:
        """Return active UI configuration from ``meta_kv``, falling back to ``config``."""
        active_pet = self._get_meta(_META_ACTIVE_PET) or self.config.ui_default_pet
        active_theme = self._get_meta(_META_ACTIVE_THEME) or self.config.ui_default_theme
        muted = _parse_bool_meta(self._get_meta(_META_PET_MUTED), self.config.ui_default_muted)
        sleeping = _parse_bool_meta(self._get_meta(_META_PET_SLEEPING), False)
        return UIConfig(
            active_pet=active_pet,
            active_theme=active_theme,
            muted=muted,
            sleeping=sleeping,
        )

    def update_ui_config(
        self,
        *,
        active_pet: str | None = None,
        active_theme: str | None = None,
        muted: bool | None = None,
        sleeping: bool | None = None,
    ) -> UIConfig:
        """Persist runtime UI overrides in ``meta_kv`` and return the updated config."""
        updates: dict[str, str] = {}
        if active_pet is not None:
            _validate_id(active_pet, kind="pet")
            if self.get_pet(active_pet) is None:
                raise ValueError(f"Unknown pet pack: {active_pet!r}")
            updates[_META_ACTIVE_PET] = active_pet
        if active_theme is not None:
            _validate_id(active_theme, kind="theme")
            if self.get_theme(active_theme) is None:
                raise ValueError(f"Unknown theme pack: {active_theme!r}")
            updates[_META_ACTIVE_THEME] = active_theme
        if muted is not None:
            updates[_META_PET_MUTED] = "true" if muted else "false"
        if sleeping is not None:
            updates[_META_PET_SLEEPING] = "true" if sleeping else "false"
        self._set_meta_many(updates)
        return self.get_ui_config()

    # ------------------------------------------------------------------
    # Safe portable workspace export
    # ------------------------------------------------------------------

    def export_workspace_archive(self, dest_path: Path) -> Path:
        """Create a tar.gz snapshot excluding secrets, ``state.db``, ``logs/``, and caches.

        Includes only: ``SELF.md``, ``permissions.toml``, ``mcp.json``,
        ``workspace/``, ``skills/``, ``pets/``, and ``themes/``.
        """
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        home_resolved = self.agent_home.resolve()

        with tarfile.open(dest, "w:gz") as tf:
            for rel_file in _EXPORT_FILES:
                file_path = self.agent_home / rel_file
                if not file_path.is_file() or file_path.is_symlink():
                    continue
                if file_path.resolve().is_relative_to(home_resolved):
                    tf.add(file_path, arcname=rel_file, recursive=False)

            for rel_dir in _EXPORT_DIRS:
                dir_path = self.agent_home / rel_dir
                if not dir_path.is_dir() or dir_path.is_symlink():
                    continue
                for root, dirnames, filenames in os.walk(dir_path, followlinks=False):
                    root_path = Path(root)
                    # Prune excluded subdirectories in-place
                    dirnames[:] = sorted(
                        d
                        for d in dirnames
                        if d not in _EXPORT_EXCLUDED_DIRS and not (root_path / d).is_symlink()
                    )
                    for filename in sorted(filenames):
                        entry = root_path / filename
                        if entry.is_symlink():
                            continue
                        rel_parts = entry.relative_to(self.agent_home).parts
                        if _should_exclude_export_path(rel_parts):
                            continue
                        if not entry.resolve().is_relative_to(home_resolved):
                            continue
                        arcname = PurePosixPath(*rel_parts).as_posix()
                        tf.add(entry, arcname=arcname, recursive=False)

        return dest
