"""Standard ``SKILL.md`` manager with mtime caching, safe install, and progressive disclosure."""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import re
import shutil
import stat
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

import yaml

from gwa.tools.registry import ToolResult, ToolSpec

logger = logging.getLogger(__name__)

_SKILL_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
_IGNORED_NAMES = frozenset({"__pycache__", ".DS_Store", "__MACOSX"})
_STATE_FILENAME = ".state.json"
_MAX_ZIP_FILES = 1000
_MAX_ZIP_UNCOMPRESSED_BYTES = 50 * 1024 * 1024  # 50 MB safety cap


@dataclass(slots=True)
class SkillInfo:
    """Metadata describing an installed ``SKILL.md`` skill."""

    name: str
    description: str
    enabled: bool
    path: Path
    resources: list[str]
    tags: list[str] = field(default_factory=list)
    version: str | None = None


@dataclass(slots=True)
class _ParsedSkill:
    name: str
    description: str
    body: str
    tags: list[str]
    version: str | None


def _validate_skill_name(raw_name: Any) -> str:
    if not isinstance(raw_name, str):
        raise ValueError(f"Invalid skill name: expected string, got {type(raw_name).__name__}")
    name = raw_name.strip()
    if not _SKILL_NAME_RE.match(name):
        raise ValueError(
            f"Invalid skill name {raw_name!r}: must match {_SKILL_NAME_RE.pattern}"
        )
    return name


def _parse_skill_markdown(text: str, *, source_label: str = "SKILL.md") -> _ParsedSkill:
    """Parse YAML frontmatter and Markdown body from a ``SKILL.md`` document."""
    cleaned = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    if not cleaned.startswith("---\n"):
        raise ValueError(f"{source_label}: missing YAML frontmatter opening '---'")

    end_idx = cleaned.find("\n---", 4)
    if end_idx == -1:
        raise ValueError(f"{source_label}: missing YAML frontmatter closing '---'")

    after_marker = end_idx + 4
    if after_marker < len(cleaned) and cleaned[after_marker] != "\n":
        raise ValueError(f"{source_label}: malformed YAML frontmatter closing delimiter")

    fm_text = cleaned[4:end_idx]
    body = cleaned[after_marker:].lstrip("\n")

    try:
        meta = yaml.safe_load(fm_text)
    except yaml.YAMLError as exc:
        raise ValueError(f"{source_label}: invalid YAML frontmatter: {exc}") from exc

    if not isinstance(meta, dict):
        raise ValueError(f"{source_label}: YAML frontmatter must be a mapping")

    name = _validate_skill_name(meta.get("name"))
    raw_desc = meta.get("description")
    if not isinstance(raw_desc, str) or not raw_desc.strip():
        raise ValueError(f"{source_label}: missing or empty 'description' in frontmatter")
    description = raw_desc.strip()

    raw_tags = meta.get("tags")
    tags: list[str] = []
    if isinstance(raw_tags, list):
        tags = [str(t).strip() for t in raw_tags if str(t).strip()]
    elif isinstance(raw_tags, str) and raw_tags.strip():
        tags = [raw_tags.strip()]

    raw_version = meta.get("version")
    version = str(raw_version).strip() if raw_version is not None and str(raw_version).strip() else None

    return _ParsedSkill(name=name, description=description, body=body, tags=tags, version=version)


def _dir_mtimes_signature(root: Path) -> tuple[tuple[str, int], ...]:
    """Build a lightweight directory mtime snapshot for cache invalidation."""
    sigs: list[tuple[str, int]] = []
    for dirpath, dirnames, _filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in _IGNORED_NAMES and not d.startswith("."))
        try:
            st = os.stat(dirpath, follow_symlinks=False)
        except OSError:
            continue
        rel = os.path.relpath(dirpath, root)
        sigs.append((rel, st.st_mtime_ns))
    sigs.sort()
    return tuple(sigs)


def _list_safe_resources(skill_root: Path) -> list[str]:
    """List sorted relative POSIX paths inside ``skill_root``, excluding ``SKILL.md`` and escaping symlinks."""
    resolved_root = skill_root.resolve()
    resources: list[str] = []
    for dirpath, dirnames, filenames in os.walk(resolved_root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in _IGNORED_NAMES and not d.startswith("."))
        for fname in sorted(filenames):
            if fname in _IGNORED_NAMES or fname.startswith("."):
                continue
            fpath = Path(dirpath) / fname
            if fpath.resolve() == (resolved_root / "SKILL.md").resolve():
                continue
            try:
                resolved = fpath.resolve()
            except OSError:
                continue
            if not resolved.is_relative_to(resolved_root):
                continue
            if not resolved.is_file():
                continue
            rel = fpath.relative_to(resolved_root).as_posix()
            resources.append(rel)
    resources.sort()
    return resources


def _validate_zip_member(info: zipfile.ZipInfo, staging_root: Path) -> tuple[PurePosixPath, bool]:
    """Validate a zip entry against zip-slip, absolute paths, and symlinks."""
    name = info.filename
    if "\x00" in name:
        raise ValueError(f"Unsafe zip member name containing NUL byte: {name!r}")

    # Reject Unix symlink entries stored inside zip archives
    unix_mode = (info.external_attr >> 16) & 0o170000
    if unix_mode == stat.S_IFLNK:
        raise ValueError(f"Unsafe zip member: symlinks are not allowed ({name!r})")

    if name.startswith("/") or name.startswith("\\"):
        raise ValueError(f"Unsafe zip path traversal (absolute path): {name!r}")

    if PureWindowsPath(name).is_absolute() or PurePosixPath(name).is_absolute():
        raise ValueError(f"Unsafe zip path traversal (absolute path): {name!r}")

    # Normalize backslashes so Windows-style traversal segments are also caught on POSIX
    normalized_str = name.replace("\\", "/")
    posix_path = PurePosixPath(normalized_str)
    if any(part == ".." for part in posix_path.parts):
        raise ValueError(f"Unsafe zip path traversal (outside target): {name!r}")

    rel_parts = [p for p in posix_path.parts if p not in ("", ".")]
    rel = PurePosixPath(*rel_parts) if rel_parts else PurePosixPath(".")
    is_dir = info.is_dir() or name.endswith("/")

    target = (staging_root / Path(*rel.parts)).resolve() if rel.parts else staging_root.resolve()
    if not target.is_relative_to(staging_root.resolve()):
        raise ValueError(f"Unsafe zip path escapes target directory: {name!r}")

    return rel, is_dir


def _extract_zip_safely(zip_path: Path, staging_dir: Path) -> None:
    """Validate every zip member before extracting bytes into ``staging_dir``."""
    staging_root = staging_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = zf.infolist()
        if len(infos) > _MAX_ZIP_FILES:
            raise ValueError(f"Skill archive contains too many entries ({len(infos)} > {_MAX_ZIP_FILES})")

        total_size = 0
        validated: list[tuple[zipfile.ZipInfo, PurePosixPath, bool]] = []
        for info in infos:
            rel, is_dir = _validate_zip_member(info, staging_root)
            total_size += info.file_size
            if total_size > _MAX_ZIP_UNCOMPRESSED_BYTES:
                raise ValueError("Skill archive exceeds maximum allowed uncompressed size")
            validated.append((info, rel, is_dir))

        for info, rel, is_dir in validated:
            if not rel.parts:
                continue
            dest = (staging_root / Path(*rel.parts)).resolve()
            if not dest.is_relative_to(staging_root):
                raise ValueError(f"Unsafe zip path escapes target directory: {info.filename!r}")
            if is_dir:
                dest.mkdir(parents=True, exist_ok=True)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, open(dest, "wb") as dst:
                shutil.copyfileobj(src, dst)


def _locate_extracted_skill_root(staging_dir: Path) -> Path:
    """Find the directory containing ``SKILL.md`` at root or in a single top-level folder."""
    if (staging_dir / "SKILL.md").is_file():
        return staging_dir

    candidates = [
        p
        for p in sorted(staging_dir.iterdir())
        if p.is_dir() and p.name not in _IGNORED_NAMES and not p.name.startswith(".")
    ]
    if len(candidates) == 1 and (candidates[0] / "SKILL.md").is_file():
        return candidates[0]

    raise ValueError(
        "Skill archive must contain SKILL.md at the root or inside a single top-level directory"
    )


def _verify_no_escaping_symlinks(src_dir: Path) -> None:
    """Reject any symlink inside ``src_dir`` whose target resolves outside ``src_dir``."""
    root = src_dir.resolve()
    for dirpath, dirnames, filenames in os.walk(src_dir, followlinks=False):
        for entry in list(dirnames) + list(filenames):
            full = Path(dirpath) / entry
            if full.is_symlink():
                target = full.resolve()
                if not target.is_relative_to(root):
                    raise ValueError(
                        f"Unsafe symlink escapes skill source directory: {full.name!r}"
                    )


class SkillManager:
    """Discover, cache, toggle, install, remove, and read ``SKILL.md`` skills."""

    def __init__(self, skills_dir: Path) -> None:
        self.skills_dir = Path(skills_dir)
        self._state_path = self.skills_dir / _STATE_FILENAME
        self._parsed_cache: dict[str, tuple[int, int, _ParsedSkill]] = {}
        self._resources_cache: dict[str, tuple[tuple[tuple[str, int], ...], list[str]]] = {}
        self._state_cache: tuple[int, int, frozenset[str]] | None = None

    def _load_disabled(self) -> set[str]:
        if not self._state_path.is_file():
            self._state_cache = None
            return set()
        try:
            st = self._state_path.stat()
        except OSError:
            return set()
        if self._state_cache is not None:
            cached_mtime, cached_size, cached_set = self._state_cache
            if cached_mtime == st.st_mtime_ns and cached_size == st.st_size:
                return set(cached_set)
        try:
            raw = json.loads(self._state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed to read skill state file %s: %s", self._state_path, exc)
            return set()
        disabled_list = raw.get("disabled", []) if isinstance(raw, dict) else []
        disabled = {str(item).strip() for item in disabled_list if str(item).strip()}
        self._state_cache = (st.st_mtime_ns, st.st_size, frozenset(disabled))
        return disabled

    def _save_disabled(self, disabled: set[str]) -> None:
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"disabled": sorted(disabled)}, indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(prefix=".state.", suffix=".tmp", dir=str(self.skills_dir))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.replace(tmp_name, self._state_path)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise
        try:
            st = self._state_path.stat()
            self._state_cache = (st.st_mtime_ns, st.st_size, frozenset(disabled))
        except OSError:
            self._state_cache = None

    def _load_parsed(self, skill_md: Path) -> _ParsedSkill:
        key = str(skill_md)
        st = skill_md.stat()
        cached = self._parsed_cache.get(key)
        if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            return cached[2]
        parsed = _parse_skill_markdown(
            skill_md.read_text(encoding="utf-8"),
            source_label=str(skill_md),
        )
        self._parsed_cache[key] = (st.st_mtime_ns, st.st_size, parsed)
        return parsed

    def _load_resources(self, skill_dir: Path) -> list[str]:
        key = str(skill_dir)
        sig = _dir_mtimes_signature(skill_dir)
        cached = self._resources_cache.get(key)
        if cached is not None and cached[0] == sig:
            return list(cached[1])
        resources = _list_safe_resources(skill_dir)
        self._resources_cache[key] = (sig, resources)
        return list(resources)

    def _invalidate_dir_cache(self, skill_dir: Path) -> None:
        self._parsed_cache.pop(str(skill_dir / "SKILL.md"), None)
        self._resources_cache.pop(str(skill_dir), None)

    def list_skills(self, enabled_only: bool = False) -> list[SkillInfo]:
        """Discover all valid installed skills sorted by name."""
        if not self.skills_dir.is_dir():
            return []

        skills_root = self.skills_dir.resolve()
        disabled = self._load_disabled()
        seen_md_keys: set[str] = set()
        seen_dir_keys: set[str] = set()
        items: list[SkillInfo] = []

        for entry in sorted(self.skills_dir.iterdir()):
            if not entry.is_dir() or entry.name.startswith(".") or entry.name in _IGNORED_NAMES:
                continue
            try:
                resolved_entry = entry.resolve()
            except OSError:
                continue
            if not resolved_entry.is_relative_to(skills_root):
                logger.warning("Skipping skill directory escaping skills_dir: %s", entry)
                continue
            skill_md = entry / "SKILL.md"
            if not skill_md.is_file():
                continue
            try:
                if not skill_md.resolve().is_relative_to(resolved_entry):
                    logger.warning("Skipping SKILL.md escaping skill directory: %s", skill_md)
                    continue
                parsed = self._load_parsed(skill_md)
            except (OSError, ValueError) as exc:
                logger.warning("Skipping invalid skill %s: %s", entry, exc)
                continue

            seen_md_keys.add(str(skill_md))
            seen_dir_keys.add(str(entry))
            enabled = parsed.name not in disabled
            if enabled_only and not enabled:
                continue
            resources = self._load_resources(entry)
            items.append(
                SkillInfo(
                    name=parsed.name,
                    description=parsed.description,
                    enabled=enabled,
                    path=entry,
                    resources=resources,
                    tags=list(parsed.tags),
                    version=parsed.version,
                )
            )

        # Prune stale cache entries for removed directories
        for key in list(self._parsed_cache):
            if key not in seen_md_keys:
                self._parsed_cache.pop(key, None)
        for key in list(self._resources_cache):
            if key not in seen_dir_keys:
                self._resources_cache.pop(key, None)

        items.sort(key=lambda s: s.name)
        return items

    def get_skill(self, name: str) -> SkillInfo | None:
        """Look up an installed skill by canonical frontmatter name."""
        for info in self.list_skills(enabled_only=False):
            if info.name == name:
                return info
        return None

    def read_skill(self, name: str, resource: str | None = None) -> tuple[str, list[str]]:
        """Read a skill's Markdown body or a bundled file jailed inside its directory."""
        info = self.get_skill(name)
        if info is None:
            raise FileNotFoundError(f"Skill not found: {name!r}")

        skills_root = self.skills_dir.resolve()
        skill_root = info.path.resolve()
        if not skill_root.is_relative_to(skills_root):
            raise ValueError(f"Skill directory escapes skills root: {name!r}")

        resources = self._load_resources(info.path)

        if resource is None or not resource.strip():
            skill_md = (info.path / "SKILL.md").resolve()
            if not skill_md.is_relative_to(skill_root):
                raise ValueError(f"SKILL.md escapes skill directory: {name!r}")
            parsed = self._load_parsed(skill_md)
            return parsed.body, resources

        if "\x00" in resource:
            raise ValueError(f"Invalid resource path: {resource!r}")
        rel = resource.strip()
        candidate = (skill_root / rel).resolve()
        if not candidate.is_relative_to(skill_root):
            raise ValueError(f"Resource path escapes skill directory: {resource!r}")
        if not candidate.exists():
            raise FileNotFoundError(f"Resource not found in skill {name!r}: {resource!r}")
        if not candidate.is_file():
            raise ValueError(f"Resource is not a file: {resource!r}")

        return candidate.read_text(encoding="utf-8", errors="replace"), resources

    def set_enabled(self, name: str, enabled: bool) -> SkillInfo:
        """Enable or disable an installed skill via ``.state.json`` without mutating ``SKILL.md``."""
        info = self.get_skill(name)
        if info is None:
            raise FileNotFoundError(f"Skill not found: {name!r}")

        disabled = self._load_disabled()
        if enabled:
            disabled.discard(info.name)
        else:
            disabled.add(info.name)
        self._save_disabled(disabled)

        return SkillInfo(
            name=info.name,
            description=info.description,
            enabled=enabled,
            path=info.path,
            resources=info.resources,
            tags=list(info.tags),
            version=info.version,
        )

    def _replace_target_dir(self, staged_dir: Path, name: str) -> SkillInfo:
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        skills_root = self.skills_dir.resolve()
        target = (skills_root / name).resolve()
        if not target.is_relative_to(skills_root) or target == skills_root:
            raise ValueError(f"Unsafe target skill directory for {name!r}")

        # Copy into a sibling temp dir first so target is replaced atomically on success
        backup_dir: Path | None = None
        tmp_install = Path(tempfile.mkdtemp(prefix=f".install_{name}_", dir=str(self.skills_dir)))
        try:
            shutil.rmtree(tmp_install)
            shutil.copytree(staged_dir, tmp_install, symlinks=False)
            if target.exists():
                backup_dir = Path(tempfile.mkdtemp(prefix=f".bak_{name}_", dir=str(self.skills_dir)))
                shutil.rmtree(backup_dir)
                target.rename(backup_dir)
            tmp_install.rename(target)
        except Exception:
            if tmp_install.exists():
                shutil.rmtree(tmp_install, ignore_errors=True)
            if backup_dir is not None and backup_dir.exists() and not target.exists():
                backup_dir.rename(target)
            raise
        finally:
            if backup_dir is not None and backup_dir.exists():
                shutil.rmtree(backup_dir, ignore_errors=True)

        self._invalidate_dir_cache(target)
        info = self.get_skill(name)
        if info is None:
            raise RuntimeError(f"Failed to discover newly installed skill {name!r}")
        return info

    def install(self, source: Path) -> SkillInfo:
        """Install a skill from a local directory, single ``.md`` file, or ``.zip`` archive."""
        src = Path(source)
        if not src.exists():
            raise FileNotFoundError(f"Skill source not found: {src}")

        with tempfile.TemporaryDirectory(prefix="gwa_skill_stage_") as stage_tmp:
            stage_root = Path(stage_tmp)

            if src.is_file() and src.suffix.lower() == ".md":
                parsed = _parse_skill_markdown(
                    src.read_text(encoding="utf-8"), source_label=str(src)
                )
                skill_stage = stage_root / parsed.name
                skill_stage.mkdir(parents=True)
                shutil.copy2(src, skill_stage / "SKILL.md")
                return self._replace_target_dir(skill_stage, parsed.name)

            if src.is_file() and src.suffix.lower() == ".zip":
                _extract_zip_safely(src, stage_root)
                skill_root = _locate_extracted_skill_root(stage_root)
                skill_md = skill_root / "SKILL.md"
                parsed = _parse_skill_markdown(
                    skill_md.read_text(encoding="utf-8"), source_label=str(skill_md)
                )
                return self._replace_target_dir(skill_root, parsed.name)

            if src.is_dir():
                skill_md = src / "SKILL.md"
                if not skill_md.is_file():
                    raise ValueError(f"Skill directory is missing SKILL.md: {src}")
                _verify_no_escaping_symlinks(src)
                parsed = _parse_skill_markdown(
                    skill_md.read_text(encoding="utf-8"), source_label=str(skill_md)
                )
                skill_stage = stage_root / parsed.name
                shutil.copytree(src, skill_stage, symlinks=False)
                return self._replace_target_dir(skill_stage, parsed.name)

        raise ValueError(f"Unsupported skill source (expected directory, .md, or .zip): {src}")

    def remove(self, name: str) -> bool:
        """Remove an installed skill directory and clear its disabled state entry."""
        info = self.get_skill(name)
        if info is None:
            return False

        skills_root = self.skills_dir.resolve()
        target = info.path.resolve()
        if not target.is_relative_to(skills_root) or target == skills_root:
            raise ValueError(f"Refusing to remove unsafe skill path: {target}")

        shutil.rmtree(target)
        self._invalidate_dir_cache(info.path)

        disabled = self._load_disabled()
        if info.name in disabled:
            disabled.discard(info.name)
            self._save_disabled(disabled)
        return True

    def format_catalog(self, max_skills: int = 40, max_chars: int = 2000) -> str:
        """Format a compact progressive-disclosure catalog of enabled skills."""
        if max_skills <= 0 or max_chars <= 0:
            return ""
        skills = self.list_skills(enabled_only=True)
        if not skills:
            return ""

        lines: list[str] = []
        used = 0
        for info in skills[:max_skills]:
            desc = " ".join(info.description.split())
            line = f"- {info.name}: {desc}"
            sep = 1 if lines else 0
            if used + sep + len(line) > max_chars:
                if not lines:
                    clipped = line[: max(0, max_chars - 3)].rstrip() + "..." if max_chars > 3 else line[:max_chars]
                    lines.append(clipped)
                break
            lines.append(line)
            used += sep + len(line)
        return "\n".join(lines)


def build_skill_tools(manager: SkillManager) -> list[ToolSpec]:
    """Build the ``read_skill`` tool for on-demand progressive skill disclosure."""

    def _read_skill(name: str, resource: str | None = None) -> ToolResult:
        try:
            content, resources = manager.read_skill(name, resource=resource)
        except (ValueError, FileNotFoundError, OSError) as exc:
            return ToolResult(
                success=False,
                output=f"Failed to read skill '{name}': {exc}",
                summary=f"read_skill error: {name}",
            )

        if resource and resource.strip():
            return ToolResult(
                success=True,
                output=content,
                summary=f"read_skill: {name}/{resource.strip()}",
                data={"name": name, "resource": resource.strip(), "resources": resources},
            )

        parts = [content.rstrip()] if content.strip() else []
        if resources:
            res_lines = "\n".join(f"- {r}" for r in resources)
            parts.append(f"Available resources:\n{res_lines}")
        output = "\n\n".join(parts) if parts else "(empty skill body)"
        return ToolResult(
            success=True,
            output=output,
            summary=f"read_skill: {name}",
            data={"name": name, "resource": None, "resources": resources},
        )

    spec_kwargs: dict[str, Any] = {
        "name": "read_skill",
        "description": (
            "Load the full SKILL.md instructions for a skill listed in <available_skills>, "
            "or read a specific bundled resource file inside that skill directory."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Exact skill name from <available_skills>.",
                },
                "resource": {
                    "type": "string",
                    "description": "Optional relative path to a bundled file inside the skill directory.",
                },
            },
            "required": ["name"],
            "additionalProperties": False,
        },
        "handler": _read_skill,
    }
    field_names = {f.name for f in dataclasses.fields(ToolSpec)}
    if "source" in field_names:
        spec_kwargs["source"] = "builtin:skill"
    if "risk_level" in field_names:
        spec_kwargs["risk_level"] = "read"

    return [ToolSpec(**spec_kwargs)]
