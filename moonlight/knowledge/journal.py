"""Obsidian Vault write-back helpers: incremental daily journal, structured notes, safe rename."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from datetime import date as date_cls
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from moonlight.config import KBMountConfig
from moonlight.knowledge.indexer import _iter_vault_markdown
from moonlight.knowledge.vault import KnowledgeEngine, _safe_resolve_inside, parse_frontmatter

_WEEKDAYS_ZH = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

_DEFAULT_DAILY_TEMPLATE = """---
title: "{{date}} 日记"
category: "日记"
date: {{date}}
weekday: "{{weekday}}"
mood: "平稳"
energy: 4
summary: ""
tags:
  - 日记
---

# {{date}}（{{weekday}}）

> [!info]- 导航
> [[欢迎|首页]] · [[日记总览.base|日记总览]] · [[research/索引|Research 索引]]

## 今日完成（Done）
- **工作与项目**：
- **技术与调研**：
- **生活与家庭**：

## 思考与收获（Insights）
- 

## 明日待办（Next）
- [ ] 

> [!note]- 原始流水记录
> - 
"""

_SECTION_HEADERS: dict[str, tuple[str, ...]] = {
    "done": ("## 今日完成（Done）", "## 今日完成", "## Done"),
    "insights": ("## 思考与收获（Insights）", "## 思考与收获", "## Insights"),
    "next": ("## 明日待办（Next）", "## 明日待办", "## Next"),
    "log": ("> [!note]- 原始流水记录", "## 原始流水记录", "## Log"),
}


def _resolve_mount_and_root(
    target: KnowledgeEngine | KBMountConfig | Path | str,
    mount_name: str | None = None,
) -> tuple[KBMountConfig | None, Path]:
    if isinstance(target, KnowledgeEngine):
        mount = target.get_mount(mount_name)
        return mount, Path(mount.path).expanduser().resolve()
    if isinstance(target, KBMountConfig):
        return target, Path(target.path).expanduser().resolve()
    return None, Path(target).expanduser().resolve()


def _parse_date(date_val: str | date_cls | None) -> date_cls:
    if date_val is None:
        return datetime.now().date()
    if isinstance(date_val, date_cls):
        return date_val
    return date_cls.fromisoformat(str(date_val).strip())


def _enrich_wikilinks(entry: str, root: Path) -> str:
    """Attach [[research/...]] wikilinks when entry mentions known research note stems."""
    research_dir = root / "research"
    if not research_dir.is_dir():
        return entry
    enriched = entry
    for md in sorted(research_dir.rglob("*.md")):
        rel_no_ext = md.relative_to(root).with_suffix("").as_posix()
        if rel_no_ext == "research/索引":
            continue
        stem = md.stem
        if len(stem) >= 3 and stem in enriched and f"[[{rel_no_ext}" not in enriched and f"[[{stem}" not in enriched:
            enriched = f"{enriched}（关联 [[{rel_no_ext}|{stem}]]）"
            break
    return enriched


def _refresh_daily_frontmatter(text: str) -> str:
    fm, body = parse_frontmatter(text)
    if not fm:
        return text

    # Collect concise summary bullets from Done / Insights
    bullets: list[str] = []
    in_summary_sec = False
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("## "):
            in_summary_sec = any(k in stripped for k in ("Done", "今日完成", "Insights", "思考与收获"))
            continue
        if stripped.startswith("> [!note]"):
            in_summary_sec = False
            continue
        if in_summary_sec and stripped.startswith("- "):
            cleaned = stripped[2:].strip()
            # Skip empty template placeholders like "**工作与项目**："
            if not cleaned or re.fullmatch(r"\*\*[^*]+\*\*[:：]?", cleaned):
                continue
            bullets.append(re.sub(r"\[\[[^\]|]+\|([^\]]+)\]\]", r"\1", cleaned))
        if len(bullets) >= 3:
            break

    if bullets:
        joined = "；".join(bullets)
        fm["summary"] = joined[:140] + ("..." if len(joined) > 140 else "")

    yaml_str = yaml.safe_dump(fm, allow_unicode=True, sort_keys=False).strip()
    return f"---\n{yaml_str}\n---\n{body.lstrip()}"


def append_daily(
    target: KnowledgeEngine | KBMountConfig | Path | str,
    entry: str,
    *,
    section: str = "done",
    date: str | date_cls | None = None,
    mount_name: str | None = None,
) -> dict[str, Any]:
    """Ensure today's daily note exists from template and incrementally append `entry` without overwriting."""
    if section not in _SECTION_HEADERS:
        raise ValueError(f"Unsupported daily section: {section!r}. Must be one of {list(_SECTION_HEADERS)}")
    cleaned_entry = entry.strip()
    if not cleaned_entry:
        raise ValueError("Daily journal entry must not be empty")

    mount, root = _resolve_mount_and_root(target, mount_name)
    daily_dir_name = mount.daily_dir if mount else "daily"
    template_rel = mount.daily_template if mount else "templates/日记模板.md"

    day = _parse_date(date)
    date_str = day.isoformat()
    weekday_zh = _WEEKDAYS_ZH[day.weekday()]
    rel_daily = f"{daily_dir_name}/{day.year:04d}/{day.year:04d}-{day.month:02d}/{date_str}.md"
    daily_path = _safe_resolve_inside(root, rel_daily)
    daily_path.parent.mkdir(parents=True, exist_ok=True)

    created = False
    if not daily_path.is_file():
        created = True
        tpl_path = _safe_resolve_inside(root, template_rel)
        tpl_text = (
            tpl_path.read_text(encoding="utf-8", errors="replace")
            if tpl_path.is_file()
            else _DEFAULT_DAILY_TEMPLATE
        )
        rendered = tpl_text.replace("{{date}}", date_str).replace("{{weekday}}", weekday_zh)
        daily_path.write_text(rendered.rstrip() + "\n", encoding="utf-8")

    enriched_entry = _enrich_wikilinks(cleaned_entry, root)
    existing = daily_path.read_text(encoding="utf-8", errors="replace")
    lines = existing.splitlines()

    headers = _SECTION_HEADERS[section]
    sec_idx: int | None = None
    for idx, line in enumerate(lines):
        if any(line.strip().startswith(h) for h in headers):
            sec_idx = idx
            break

    formatted_bullet = (
        f"- [ ] {enriched_entry}"
        if section == "next"
        else f"> - {enriched_entry}"
        if section == "log"
        else f"- {enriched_entry}"
    )

    if sec_idx is None:
        # Append missing section cleanly at end
        header_line = headers[0]
        lines.extend(["", header_line, formatted_bullet])
    elif section == "log":
        # Append inside blockquote callout
        insert_at = sec_idx + 1
        while insert_at < len(lines) and lines[insert_at].lstrip().startswith(">"):
            # Replace bare empty "> -" placeholder if it's the only empty line
            if lines[insert_at].strip() in {"> -", ">"}:
                lines[insert_at] = formatted_bullet
                insert_at = -1
                break
            insert_at += 1
        if insert_at != -1:
            lines.insert(insert_at, formatted_bullet)
    else:
        # Find end of target ## section (just before next ## or > [!note] callout)
        insert_at = sec_idx + 1
        replaced_empty_placeholder = False
        while insert_at < len(lines):
            stripped = lines[insert_at].strip()
            if stripped.startswith(("## ", "> [!note]")):
                break
            if section in {"insights", "next"} and stripped in {"-", "- [ ]"}:
                lines[insert_at] = formatted_bullet
                replaced_empty_placeholder = True
                break
            insert_at += 1
        if not replaced_empty_placeholder:
            # Step back past trailing blank lines inside the section
            while insert_at > sec_idx + 1 and lines[insert_at - 1].strip() == "":
                insert_at -= 1
            lines.insert(insert_at, formatted_bullet)

    updated_text = _refresh_daily_frontmatter("\n".join(lines).rstrip() + "\n")
    daily_path.write_text(updated_text, encoding="utf-8")

    return {
        "ok": True,
        "path": rel_daily,
        "abs_path": str(daily_path),
        "created": created,
        "section": section,
        "entry": enriched_entry,
    }


def write_note(
    target: KnowledgeEngine | KBMountConfig | Path | str,
    rel_path: str,
    title: str,
    category: str,
    body: str,
    *,
    tags: list[str] | None = None,
    status: str = "已整理",
    images: int = 0,
    related: list[str] | None = None,
    date: str | date_cls | None = None,
    mount_name: str | None = None,
    update_index: bool = True,
) -> dict[str, Any]:
    """Write a compliant Obsidian note with YAML frontmatter, callout, and index update."""
    mount, root = _resolve_mount_and_root(target, mount_name)
    norm_rel = rel_path.strip().lstrip("/")
    if not norm_rel.endswith(".md"):
        norm_rel = f"{norm_rel}.md"
    note_path = _safe_resolve_inside(root, norm_rel)
    note_path.parent.mkdir(parents=True, exist_ok=True)

    day_str = _parse_date(date).isoformat()
    clean_tags = [str(t).strip() for t in (tags or []) if str(t).strip()]
    if not clean_tags:
        clean_tags = [category or "研究笔记"]

    fm: dict[str, Any] = {
        "title": title,
        "category": category,
        "date": day_str,
        "status": status,
        "images": int(images),
        "tags": clean_tags,
    }
    yaml_str = yaml.safe_dump(fm, allow_unicode=True, sort_keys=False).strip()

    index_rel_no_ext = (mount.index_file if mount else "research/索引.md").removesuffix(".md")
    rel_links = [f"[[{index_rel_no_ext}|Research 知识库索引]]"]
    for link in related or []:
        if link.startswith("[["):
            rel_links.append(link)
        else:
            rel_links.append(f"[[{link.removesuffix('.md')}]]")
    callout_block = "> [!info]- 相关笔记\n> " + " · ".join(rel_links)

    cleaned_body = body.strip()
    # Avoid duplicate H1 if caller already included `# <title>`
    first_line = cleaned_body.splitlines()[0].strip() if cleaned_body else ""
    if first_line == f"# {title}":
        body_part = "\n".join(cleaned_body.splitlines()[1:]).lstrip()
    else:
        body_part = cleaned_body

    content = f"---\n{yaml_str}\n---\n\n# {title}\n\n{callout_block}\n\n{body_part}\n"
    note_path.write_text(content, encoding="utf-8")

    index_updated = False
    if update_index:
        index_file = mount.index_file if mount else "research/索引.md"
        index_path = _safe_resolve_inside(root, index_file)
        note_link_target = norm_rel.removesuffix(".md")
        link_entry = f"- [[{note_link_target}|{title}]]"
        if index_path.is_file():
            idx_text = index_path.read_text(encoding="utf-8", errors="replace")
            if f"[[{note_link_target}" not in idx_text:
                if "## 收录笔记" in idx_text:
                    idx_text = idx_text.rstrip() + f"\n{link_entry}\n"
                else:
                    idx_text = idx_text.rstrip() + f"\n\n## 收录笔记\n\n{link_entry}\n"
                index_path.write_text(idx_text, encoding="utf-8")
                index_updated = True
        elif norm_rel.startswith("research/"):
            index_path.parent.mkdir(parents=True, exist_ok=True)
            index_path.write_text(
                f"---\ntitle: \"Research 知识库索引\"\ncategory: \"索引\"\ndate: {day_str}\nstatus: \"活跃\"\ntags:\n  - MOC\n---\n\n# Research 知识库索引\n\n## 收录笔记\n\n{link_entry}\n",
                encoding="utf-8",
            )
            index_updated = True

    return {
        "ok": True,
        "path": norm_rel,
        "abs_path": str(note_path),
        "title": title,
        "index_updated": index_updated,
    }


def rename_note(
    target: KnowledgeEngine | KBMountConfig | Path | str,
    old_rel_path: str,
    new_rel_path: str,
    *,
    mount_name: str | None = None,
    use_obsidian_cli: bool = True,
) -> dict[str, Any]:
    """Safely rename/move a note and update `[[wikilinks]]` across the vault."""
    mount, root = _resolve_mount_and_root(target, mount_name)
    old_norm = old_rel_path.strip().lstrip("/")
    new_norm = new_rel_path.strip().lstrip("/")
    old_path = _safe_resolve_inside(root, old_norm)
    new_path = _safe_resolve_inside(root, new_norm)

    if not old_path.is_file():
        raise FileNotFoundError(f"Source note not found: {old_norm}")
    if new_path.exists():
        raise FileExistsError(f"Destination note already exists: {new_norm}")

    # Attempt Obsidian CLI first if configured & available
    obsidian_bin = shutil.which("obsidian") or (
        os.path.expanduser("~/.local/bin/obsidian")
        if Path("~/.local/bin/obsidian").expanduser().is_file()
        else None
    )
    vault_id = mount.vault_id if mount else ""
    if use_obsidian_cli and obsidian_bin and vault_id:
        try:
            proc = subprocess.run(
                [
                    obsidian_bin,
                    f"vault={vault_id}",
                    "move",
                    f"path={old_norm}",
                    f"to={new_norm}",
                ],
                capture_output=True,
                text=True,
                timeout=3.0,
                check=False,
            )
            if proc.returncode == 0 and new_path.is_file() and not old_path.exists():
                return {
                    "ok": True,
                    "method": "obsidian_cli",
                    "old_path": old_norm,
                    "new_path": new_norm,
                    "updated_files": [],
                }
        except (subprocess.TimeoutExpired, OSError):
            pass

    # Safe filesystem move + wikilink rewrite
    new_path.parent.mkdir(parents=True, exist_ok=True)
    old_path.replace(new_path)

    old_no_ext = old_norm.removesuffix(".md")
    new_no_ext = new_norm.removesuffix(".md")
    old_stem = Path(old_norm).stem
    new_stem = Path(new_norm).stem

    updated_files: list[str] = []
    for md_path in _iter_vault_markdown(root):
        text = md_path.read_text(encoding="utf-8", errors="replace")
        new_text = text
        new_text = new_text.replace(f"[[{old_no_ext}|", f"[[{new_no_ext}|")
        new_text = new_text.replace(f"[[{old_no_ext}]]", f"[[{new_no_ext}]]")
        new_text = new_text.replace(f"[[{old_no_ext}#", f"[[{new_no_ext}#")
        if old_stem != new_stem:
            new_text = new_text.replace(f"[[{old_stem}|", f"[[{new_stem}|")
            new_text = new_text.replace(f"[[{old_stem}]]", f"[[{new_stem}]]")
            new_text = new_text.replace(f"[[{old_stem}#", f"[[{new_stem}#")
        if new_text != text:
            md_path.write_text(new_text, encoding="utf-8")
            updated_files.append(md_path.relative_to(root).as_posix())

    return {
        "ok": True,
        "method": "filesystem",
        "old_path": old_norm,
        "new_path": new_norm,
        "updated_files": updated_files,
    }
