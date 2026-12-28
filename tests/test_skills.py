"""Tests for SKILL.md SkillManager, security boundaries, and progressive disclosure."""

from __future__ import annotations

import os
import stat
import time
import zipfile
from pathlib import Path

import pytest

from gwa.cognition.context import build_system1_messages, build_system2_snapshot
from gwa.skills.manager import SkillInfo, SkillManager, build_skill_tools
from gwa.storage.db import StateStore


def test_skill_discovery_progressive_catalog_and_read_skill(tmp_path: Path):
    sdir = tmp_path / "skills" / "code-review"
    (sdir / "references").mkdir(parents=True)
    (sdir / "SKILL.md").write_text(
        "---\nname: code-review\ndescription: Review diffs carefully\ntags:\n  - dev\nversion: 1.0.0\n---\n"
        "# Steps\nCheck bugs.\n",
        encoding="utf-8",
    )
    (sdir / "references" / "checklist.md").write_text("- Check edge cases\n", encoding="utf-8")

    mgr = SkillManager(tmp_path / "skills")
    skills = mgr.list_skills()
    assert len(skills) == 1
    assert isinstance(skills[0], SkillInfo)
    assert skills[0].name == "code-review"
    assert skills[0].enabled is True
    assert skills[0].resources == ["references/checklist.md"]
    assert skills[0].tags == ["dev"]
    assert skills[0].version == "1.0.0"

    catalog = mgr.format_catalog()
    assert "code-review" in catalog and "Review diffs carefully" in catalog
    assert "Check bugs" not in catalog  # progressive disclosure: body NOT in catalog

    tool = build_skill_tools(mgr)[0]
    assert tool.name == "read_skill"
    res = tool.handler(name="code-review")
    assert res.success and "Check bugs." in res.output and "references/checklist.md" in res.output
    res_ref = tool.handler(name="code-review", resource="references/checklist.md")
    assert res_ref.success and "Check edge cases" in res_ref.output

    mgr.set_enabled("code-review", False)
    assert mgr.list_skills(enabled_only=True) == []
    assert mgr.format_catalog() == ""
    assert (tmp_path / "skills" / ".state.json").is_file()
    # Original SKILL.md is untouched
    assert "Review diffs carefully" in (sdir / "SKILL.md").read_text(encoding="utf-8")

    # Reload manager confirms persisted disabled state
    mgr2 = SkillManager(tmp_path / "skills")
    assert mgr2.get_skill("code-review").enabled is False
    mgr2.set_enabled("code-review", True)
    assert len(mgr2.list_skills(enabled_only=True)) == 1


def test_skill_zip_slip_and_symlink_escape_blocked(tmp_path: Path):
    # Review Focus #2: zip-slip rejection
    bad_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("../../pwned.txt", "nope")
        zf.writestr("evil/SKILL.md", "---\nname: evil\ndescription: bad\n---\nbody\n")
    mgr = SkillManager(tmp_path / "skills")
    with pytest.raises(ValueError, match="traversal|unsafe|outside"):
        mgr.install(bad_zip)
    assert not (tmp_path / "pwned.txt").exists()
    assert mgr.get_skill("evil") is None

    # Absolute path inside zip also rejected
    abs_zip = tmp_path / "abs.zip"
    with zipfile.ZipFile(abs_zip, "w") as zf:
        zf.writestr("/tmp/gwa_abs_evil.txt", "nope")
        zf.writestr("abs/SKILL.md", "---\nname: abs\ndescription: bad\n---\nbody\n")
    with pytest.raises(ValueError, match="traversal|unsafe|outside"):
        mgr.install(abs_zip)

    # Symlink entry inside zip rejected
    sym_zip = tmp_path / "sym.zip"
    with zipfile.ZipFile(sym_zip, "w") as zf:
        zi = zipfile.ZipInfo("sym/leak.txt")
        zi.create_system = 3
        zi.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(zi, "/etc/passwd")
        zf.writestr("sym/SKILL.md", "---\nname: symzip\ndescription: bad\n---\nbody\n")
    with pytest.raises(ValueError, match="symlink|unsafe"):
        mgr.install(sym_zip)

    # Review Focus #2: symlink escape inside read_skill
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP_SECRET", encoding="utf-8")
    sdir = tmp_path / "skills" / "sym"
    sdir.mkdir(parents=True)
    (sdir / "SKILL.md").write_text("---\nname: sym\ndescription: sym test\n---\nbody\n", encoding="utf-8")
    (sdir / "leak.txt").symlink_to(secret)
    tool = build_skill_tools(mgr)[0]
    res = tool.handler(name="sym", resource="leak.txt")
    assert not res.success and "TOP_SECRET" not in res.output
    # Escaping symlink should not even be advertised in resource list
    assert "leak.txt" not in mgr.get_skill("sym").resources


def test_skill_install_dir_single_md_zip_and_remove(tmp_path: Path):
    mgr = SkillManager(tmp_path / "skills")

    # 1. Local directory
    src_dir = tmp_path / "src_dir"
    (src_dir / "scripts").mkdir(parents=True)
    (src_dir / "SKILL.md").write_text(
        "---\nname: dir-skill\ndescription: From directory\n---\nDir body.\n", encoding="utf-8"
    )
    (src_dir / "scripts" / "run.py").write_text("print('hi')\n", encoding="utf-8")
    info_dir = mgr.install(src_dir)
    assert info_dir.name == "dir-skill"
    assert info_dir.resources == ["scripts/run.py"]
    body, resources = mgr.read_skill("dir-skill")
    assert "Dir body." in body and resources == ["scripts/run.py"]

    # 2. Single .md file
    src_md = tmp_path / "helper.md"
    src_md.write_text("---\nname: md-skill\ndescription: From single md\n---\nMD body.\n", encoding="utf-8")
    info_md = mgr.install(src_md)
    assert info_md.name == "md-skill"
    assert mgr.read_skill("md-skill")[0].strip() == "MD body."

    # 3. Valid .zip archive with nested top-level folder
    good_zip = tmp_path / "good.zip"
    with zipfile.ZipFile(good_zip, "w") as zf:
        zf.writestr("zip-pkg/SKILL.md", "---\nname: zip-skill\ndescription: From zip\n---\nZip body.\n")
        zf.writestr("zip-pkg/references/note.txt", "zip note")
    info_zip = mgr.install(good_zip)
    assert info_zip.name == "zip-skill"
    assert info_zip.resources == ["references/note.txt"]
    assert mgr.read_skill("zip-skill", "references/note.txt")[0] == "zip note"

    # 4. Install directory containing escaping symlink fails
    bad_dir = tmp_path / "bad_dir"
    bad_dir.mkdir()
    (bad_dir / "SKILL.md").write_text("---\nname: bad-sym\ndescription: bad\n---\nbody\n", encoding="utf-8")
    secret = tmp_path / "outside.txt"
    secret.write_text("NOPE", encoding="utf-8")
    (bad_dir / "escape.txt").symlink_to(secret)
    with pytest.raises(ValueError, match="symlink|outside|unsafe|escapes"):
        mgr.install(bad_dir)
    assert mgr.get_skill("bad-sym") is None

    # 5. Remove cleans directory and disabled state entry
    mgr.set_enabled("md-skill", False)
    assert mgr.remove("md-skill") is True
    assert mgr.get_skill("md-skill") is None
    assert mgr.remove("md-skill") is False


def test_skill_catalog_caps_and_mtime_cache_invalidation(tmp_path: Path):
    skills_dir = tmp_path / "skills"
    for i in range(45):
        d = skills_dir / f"s{i:02d}"
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(
            f"---\nname: s{i:02d}\ndescription: Skill number {i:02d} {'detail ' * 10}\n---\nbody\n",
            encoding="utf-8",
        )

    mgr = SkillManager(skills_dir)
    cat_default = mgr.format_catalog()
    assert len(cat_default) <= 2000
    assert len([line for line in cat_default.splitlines() if line.startswith("- ")]) <= 40

    cat_small = mgr.format_catalog(max_skills=3, max_chars=200)
    assert len(cat_small) <= 200
    assert len([line for line in cat_small.splitlines() if line.startswith("- ")]) <= 3

    # Update SKILL.md description and bump mtime -> cache invalidates automatically
    s0 = skills_dir / "s00" / "SKILL.md"
    old_mtime = s0.stat().st_mtime_ns
    s0.write_text(
        "---\nname: s00\ndescription: Updated description\n---\nnew body\n",
        encoding="utf-8",
    )
    os.utime(s0, ns=(old_mtime + 10_000_000, old_mtime + 10_000_000))
    assert mgr.get_skill("s00").description == "Updated description"
    assert mgr.read_skill("s00")[0].strip() == "new body"


def test_context_injects_available_skills_only_when_non_empty(tmp_path: Path):
    store = StateStore(tmp_path / "state.db")
    store.initialize()
    drives = store.get_drives()

    msgs_empty = build_system1_messages("SELF", store, [], "en")
    assert "<available_skills>" not in msgs_empty[0]["content"]
    snap_empty = build_system2_snapshot("SELF", store, [], drives, "en")
    assert "<available_skills>" not in snap_empty

    catalog = "- code-review: Review diffs carefully"
    msgs = build_system1_messages("SELF", store, [], "en", skill_catalog=catalog)
    assert "<available_skills>" in msgs[0]["content"]
    assert catalog in msgs[0]["content"]
    assert "</available_skills>" in msgs[0]["content"]

    snap = build_system2_snapshot("SELF", store, [], drives, "en", skill_catalog=catalog)
    assert "<available_skills>" in snap
    assert catalog in snap
    assert "</available_skills>" in snap
    assert snap.index("<available_skills>") < snap.index("</workspace_snapshot>")


def test_skill_frontmatter_validation_errors(tmp_path: Path):
    mgr = SkillManager(tmp_path / "skills")
    bad_md = tmp_path / "missing_desc.md"
    bad_md.write_text("---\nname: only-name\n---\nbody\n", encoding="utf-8")
    with pytest.raises(ValueError, match="description"):
        mgr.install(bad_md)

    bad_name = tmp_path / "bad_name.md"
    bad_name.write_text("---\nname: ../escape\ndescription: nope\n---\nbody\n", encoding="utf-8")
    with pytest.raises(ValueError, match="name"):
        mgr.install(bad_name)
