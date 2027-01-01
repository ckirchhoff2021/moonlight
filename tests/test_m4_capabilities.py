"""Tests for M4 Capabilities Hub: SkillsScanner, StudiosManager, CapabilityTester, and skills_web tools."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest

from moonlight.capabilities.skills import SkillsScanner
from moonlight.capabilities.studios import StudiosManager
from moonlight.capabilities.tester import CapabilityTester
from moonlight.config import (
    DEFAULT_RESEARCH_CLI_ROOT,
    KBMountConfig,
    MoonlightConfig,
    MoonlightPaths,
    ProviderConfig,
    default_providers,
)
from moonlight.dispatch.adapters import CLIAdapterSpec, CLIRegistry
from moonlight.knowledge.vault import KnowledgeEngine
from moonlight.runtime.router import ModelRouter
from moonlight.services.registry import build_service_registry
from moonlight.services.supervisor import ServiceSupervisor
from moonlight.tools.registry import build_default_registry
from moonlight.tools.skills_web import build_skills_web_tools, load_skill, open_studio, web_search


class _DummyProc:
    def __init__(self, pid: int = 43210, returncode: int | None = None) -> None:
        self.pid = pid
        self._returncode = returncode
        self.terminated = False
        self.killed = False

    def poll(self) -> int | None:
        return self._returncode

    def terminate(self) -> None:
        self.terminated = True
        self._returncode = 0

    def kill(self) -> None:
        self.killed = True
        self._returncode = -9

    def wait(self, timeout: float | None = None) -> int:
        if self._returncode is None:
            self._returncode = 0
        return self._returncode


def _write_skill(
    root: Path,
    rel_dir: str,
    *,
    name: str,
    description: str,
    extra_frontmatter: str = "",
    body: str = "",
) -> Path:
    skill_dir = root / rel_dir
    skill_dir.mkdir(parents=True, exist_ok=True)
    fm = f"---\nname: {name}\ndescription: {description}\n{extra_frontmatter}---\n\n"
    skill_md = skill_dir / "SKILL.md"
    skill_md.write_text(fm + body, encoding="utf-8")
    return skill_md


def _build_fixture_research_cli(base: Path) -> Path:
    rc = base / "research-cli"
    (rc / ".venv" / "bin").mkdir(parents=True, exist_ok=True)
    (rc / ".venv" / "bin" / "python").write_text("#!/bin/sh\n", encoding="utf-8")
    (rc / ".venv-mflux" / "bin").mkdir(parents=True, exist_ok=True)
    (rc / ".venv-mflux" / "bin" / "python").write_text("#!/bin/sh\n", encoding="utf-8")
    (rc / ".venv-optiq" / "bin").mkdir(parents=True, exist_ok=True)
    (rc / ".venv-optiq" / "bin" / "python").write_text("#!/bin/sh\n", encoding="utf-8")

    (rc / "checkpoints" / "Qwen-Image-2.1-mflux-q4").mkdir(parents=True, exist_ok=True)
    (rc / "checkpoints" / "Qwen3.5-4B-OptiQ-4bit").mkdir(parents=True, exist_ok=True)
    (rc / "checkpoints" / "Qwen3-Embedding-0.6B-bf16").mkdir(parents=True, exist_ok=True)

    # Skills + tech-reports-skills expansion
    skills_dir = rc / "skills"
    _write_skill(
        skills_dir,
        "local-image-generator",
        name="local-image-generator",
        description="离线 MLX 生图技能，基于 .venv-mflux 与 checkpoints/Qwen-Image-2.1-mflux-q4。",
        body=(
            "# Local Image Generator\n\n"
            "## 何时使用\n当用户要求离线生图或使用 mflux 时触发。\n\n"
            "## 示例\n```bash\n.venv/bin/python skills/local-image-generator/scripts/local_image_cli.py status\n```\n"
        ),
    )
    _write_skill(
        skills_dir,
        "image-generator",
        name="image-generator",
        description="云端图像生成与编辑技能。需要 IMAGE_GEN_API_KEY。",
        body="# Image Generator\n\n**用户输入**：生成一张水墨画海报\n",
    )
    _write_skill(
        skills_dir,
        "skill-optimizer",
        name="skill-optimizer",
        description="Trace-driven skill optimizer.",
        body="# Skill Optimizer\n",
    )

    tech_subskills = (
        "architecture-design-doc",
        "architecture-diagram",
        "svg-diagram-verification",
        "tech-report-writing",
        "tech-research-report",
        "zhihu",
    )
    for sub in tech_subskills:
        _write_skill(
            skills_dir,
            f"tech-reports-skills/{sub}",
            name=sub,
            description=f"Tech report sub-skill {sub}. Use when writing {sub}.",
            extra_frontmatter="tags:\n  - diagrams\n  - reports\n",
            body=f"# {sub}\n\n## Overview\nSub-skill content for {sub}.\n",
        )

    # harness_rl
    (rc / "harness_rl").mkdir(parents=True, exist_ok=True)
    (rc / "harness_rl" / "__init__.py").write_text("", encoding="utf-8")

    # All 17 Web Studios
    web = rc / "web"
    for lab in ("media_lab", "ai_lab"):
        (web / lab).mkdir(parents=True, exist_ok=True)
        (web / lab / "app.py").write_text("app = object()\n", encoding="utf-8")
    for backend_studio in (
        "drama_studio",
        "image_studio",
        "podcast_studio",
        "math_studio",
        "english_studio",
        "timeseries_studio",
        "picturebook_studio",
        "speech_studio",
        "voice_companion",
        "knowledge_studio",
        "local_ai_hub",
        "threejs_studio",
    ):
        (web / backend_studio / "backend").mkdir(parents=True, exist_ok=True)
        (web / backend_studio / "backend" / "server.py").write_text(
            "app = object()\n", encoding="utf-8"
        )
    for root_server_studio in ("gallery3d_studio", "billiards_studio", "music_viz_studio"):
        (web / root_server_studio).mkdir(parents=True, exist_ok=True)
        (web / root_server_studio / "server.py").write_text("app = object()\n", encoding="utf-8")

    return rc


def _build_fixture_vault(base: Path) -> Path:
    vault = base / "obsidian_vault"
    (vault / "research").mkdir(parents=True, exist_ok=True)
    (vault / "templates").mkdir(parents=True, exist_ok=True)
    (vault / "research" / "索引.md").write_text(
        "# 研究索引\n\n- [[GRPO研究]]\n", encoding="utf-8"
    )
    (vault / "research" / "GRPO研究.md").write_text(
        "---\ntitle: GRPO 研究笔记\ncategory: RL\ntags: [RL, GRPO]\n---\n\n# GRPO 研究笔记\n\n## 核心结论\nGroup relative advantage.\n",
        encoding="utf-8",
    )
    (vault / "templates" / "日记模板.md").write_text("# {{date}}\n", encoding="utf-8")
    return vault


def _build_fixture_rsi(base: Path) -> Path:
    rsi = base / "rsi-cli"
    (rsi / "src" / "rsi_cli").mkdir(parents=True, exist_ok=True)
    (rsi / "src" / "rsi_cli" / "__init__.py").write_text("__version__ = '0.1.0'\n", encoding="utf-8")
    return rsi


# ---------------------------------------------------------------------------
# 1. SkillsScanner Tests
# ---------------------------------------------------------------------------


def test_skills_scanner_expands_tech_reports_and_checks_readiness(
    tmp_path: Path,
    moonlight_paths: MoonlightPaths,
) -> None:
    rc_root = _build_fixture_research_cli(tmp_path)
    repo_root = tmp_path / "moonlight_repo"
    repo_root.mkdir(parents=True, exist_ok=True)

    # Workspace override for zhihu & user override in MOONLIGHT_HOME/skills
    _write_skill(
        repo_root / "skills",
        "zhihu",
        name="zhihu",
        description="Workspace override for zhihu.",
        body="# Zhihu Workspace\n",
    )
    _write_skill(
        moonlight_paths.skills_dir,
        "custom-user-skill",
        name="custom-user-skill",
        description="User-defined skill requiring MISSING_SECRET_API_KEY.",
        extra_frontmatter="required_env:\n  - MISSING_SECRET_API_KEY\n",
        body="# Custom User Skill\n",
    )

    cfg = MoonlightConfig(research_cli_root=rc_root, outputs_root=rc_root / "outputs")
    scanner = SkillsScanner(
        config=cfg,
        paths=moonlight_paths,
        repo_root=repo_root,
        research_cli_root=rc_root,
    )
    skills = scanner.scan(include_content=True)
    by_name = {s.name: s for s in skills}

    # tech-reports-skills expanded as 6 first-class cards; container dir is not a card
    assert "tech-reports-skills" not in by_name
    for sub in (
        "architecture-design-doc",
        "architecture-diagram",
        "svg-diagram-verification",
        "tech-report-writing",
        "tech-research-report",
    ):
        assert sub in by_name
        assert by_name[sub].parent_group == "tech-reports-skills"
        assert by_name[sub].category == "research-reports"

    # Workspace overrides research-cli cleanly
    assert "zhihu" in by_name
    assert by_name["zhihu"].source == "workspace"
    assert "Workspace override" in by_name["zhihu"].description

    # local-image-generator has .venv-mflux & Qwen-Image-2.1-mflux-q4 present -> ready
    local_img = by_name["local-image-generator"]
    assert local_img.source == "research-cli"
    assert local_img.required_venv == ".venv-mflux"
    assert local_img.ready is True
    assert local_img.missing_deps == []
    assert local_img.when_to_trigger
    assert local_img.examples
    assert "# Local Image Generator" in (local_img.content_md or "")

    # image-generator lacks IMAGE_GEN_API_KEY -> missing_deps reported read-only
    cloud_img = by_name["image-generator"]
    assert cloud_img.ready is False
    assert "env:IMAGE_GEN_API_KEY" in cloud_img.missing_deps

    # moonlight user skill
    custom = by_name["custom-user-skill"]
    assert custom.source == "moonlight"
    assert custom.ready is False
    assert "env:MISSING_SECRET_API_KEY" in custom.missing_deps

    # Filtering works
    ready_only = scanner.list_skills(ready_only=True)
    assert all(s.ready for s in ready_only)
    assert len(scanner.list_skills(query="mflux")) == 1


@pytest.mark.skipif(
    not (DEFAULT_RESEARCH_CLI_ROOT / "skills").is_dir(),
    reason="Real research-cli/skills not mounted on host",
)
def test_skills_scanner_real_research_cli_readonly(moonlight_paths: MoonlightPaths) -> None:
    cfg = MoonlightConfig(research_cli_root=DEFAULT_RESEARCH_CLI_ROOT)
    scanner = SkillsScanner(config=cfg, paths=moonlight_paths, research_cli_root=DEFAULT_RESEARCH_CLI_ROOT)
    skills = scanner.scan(include_content=False)
    names = {s.name for s in skills}
    assert len(skills) >= 23
    for sub in (
        "architecture-design-doc",
        "architecture-diagram",
        "svg-diagram-verification",
        "tech-report-writing",
        "tech-research-report",
        "zhihu",
    ):
        assert sub in names
    assert "tech-reports-skills" not in names


# ---------------------------------------------------------------------------
# 2. StudiosManager Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_studios_manager_discovers_17_studios_resolves_port_collision_and_lifecycle(
    tmp_path: Path,
    moonlight_paths: MoonlightPaths,
) -> None:
    rc_root = _build_fixture_research_cli(tmp_path)
    cfg = MoonlightConfig(research_cli_root=rc_root, outputs_root=rc_root / "outputs")

    spawned_calls: list[tuple[list[str], str]] = []
    dummy_proc = _DummyProc(pid=55123)
    probe_state = {"up": False}

    def fake_spawner(cmd: list[str], cwd: str, env: dict[str, str], log_handle: Any) -> _DummyProc:
        spawned_calls.append((cmd, cwd))
        probe_state["up"] = True
        return dummy_proc

    async def fake_http_probe(url: str, timeout: float) -> tuple[int, dict[str, Any]]:
        if probe_state["up"]:
            return 200, {"ok": True}
        raise httpx.ConnectError("not up")

    mgr = StudiosManager(
        config=cfg,
        paths=moonlight_paths,
        research_cli_root=rc_root,
        spawner=fake_spawner,
        http_probe=fake_http_probe,
        poll_interval_sec=0.01,
    )
    studios = mgr.list_studios()
    assert len(studios) == 17

    by_id = {s.id: s for s in studios}
    # Dynamic ASGI module inspection
    assert by_id["media_lab"].module == "web.media_lab.app"
    assert by_id["media_lab"].port == 8888
    assert by_id["drama_studio"].module == "web.drama_studio.backend.server"
    assert by_id["drama_studio"].port == 8899
    assert by_id["gallery3d_studio"].module == "web.gallery3d_studio.server"
    assert by_id["gallery3d_studio"].port == 8911

    # Port collision resolution: knowledge_studio=8909, local_ai_hub=8914
    assert by_id["knowledge_studio"].port == 8909
    assert by_id["knowledge_studio"].port_reassigned_from is None
    assert by_id["local_ai_hub"].port == 8914
    assert by_id["local_ai_hub"].port_reassigned_from == 8909

    # All ports strictly unique
    ports = [s.port for s in studios]
    assert len(ports) == len(set(ports))

    # Start local_ai_hub -> spawns RESEARCH_CLI_ROOT/.venv/bin/python -m uvicorn ... with cwd=RESEARCH_CLI_ROOT
    started = await mgr.start_studio("local_ai_hub")
    assert started.status == "running"
    assert started.pid == 55123
    assert started.url == "http://127.0.0.1:8914"
    assert len(spawned_calls) == 1
    cmd, cwd = spawned_calls[0]
    assert cmd == [
        str(rc_root / ".venv" / "bin" / "python"),
        "-m",
        "uvicorn",
        "web.local_ai_hub.backend.server:app",
        "--host",
        "127.0.0.1",
        "--port",
        "8914",
    ]
    assert cwd == str(rc_root)

    # Stop studio
    stopped = await mgr.stop_studio("local_ai_hub")
    assert stopped.status == "stopped"
    assert stopped.pid is None
    assert dummy_proc.terminated is True


@pytest.mark.skipif(
    not (DEFAULT_RESEARCH_CLI_ROOT / "web").is_dir(),
    reason="Real research-cli/web not mounted on host",
)
def test_studios_manager_real_research_cli_readonly(moonlight_paths: MoonlightPaths) -> None:
    cfg = MoonlightConfig(research_cli_root=DEFAULT_RESEARCH_CLI_ROOT)
    mgr = StudiosManager(config=cfg, paths=moonlight_paths, research_cli_root=DEFAULT_RESEARCH_CLI_ROOT)
    studios = mgr.list_studios()
    by_id = {s.id: s for s in studios}
    assert len(studios) >= 17
    assert by_id["knowledge_studio"].port == 8909
    assert by_id["local_ai_hub"].port == 8914
    if Path("/Users/chenxiang/Downloads/opus/_web/server.py").is_file():
        assert "aigc-content-show" in by_id
        assert by_id["aigc-content-show"].port == 8915
    assert len({s.port for s in studios}) == len(studios)


@pytest.mark.asyncio
async def test_studios_manager_external_python_script_studio(
    tmp_path: Path,
    moonlight_paths: MoonlightPaths,
) -> None:
    from moonlight.capabilities.studios import ExternalStudioSpec

    rc_root = _build_fixture_research_cli(tmp_path)
    ext_dir = tmp_path / "opus" / "_web"
    ext_dir.mkdir(parents=True)
    ext_script = ext_dir / "server.py"
    ext_script.write_text("# dummy server\n", encoding="utf-8")

    cfg = MoonlightConfig(research_cli_root=rc_root)
    spawned: list[tuple[list[str], str]] = []
    probe_state = {"up": False}
    dummy_proc = _DummyProc(pid=61234)

    def fake_spawner(cmd: list[str], cwd: str, env: dict[str, str], log_handle: Any) -> _DummyProc:
        spawned.append((cmd, cwd))
        probe_state["up"] = True
        return dummy_proc

    async def fake_http_probe(url: str, timeout: float) -> tuple[int, dict[str, Any]]:
        if probe_state["up"]:
            return 200, {}
        raise httpx.ConnectError("not up")

    mgr = StudiosManager(
        config=cfg,
        paths=moonlight_paths,
        research_cli_root=rc_root,
        external_studios=[
            ExternalStudioSpec(
                id="aigc-content-show",
                name="aigc-content-show · Multi-Source AIGC Gallery",
                group="content-media",
                default_port=8915,
                description="Multi-source media gallery",
                script_path=ext_script,
                working_dir=ext_dir,
            )
        ],
        spawner=fake_spawner,
        http_probe=fake_http_probe,
        poll_interval_sec=0.01,
    )
    by_id = {s.id: s for s in mgr.list_studios()}
    assert "aigc-content-show" in by_id
    assert by_id["aigc-content-show"].port == 8915

    started = await mgr.start_studio("aigc-content-show")
    assert started.status == "running"
    assert started.url == "http://127.0.0.1:8915"
    assert len(spawned) == 1
    cmd, cwd = spawned[0]
    assert cmd[1:] == [str(ext_script.resolve()), "--host", "127.0.0.1", "--port", "8915"]
    assert cwd == str(ext_dir.resolve())

    stopped = await mgr.stop_studio("aigc-content-show")
    assert stopped.status == "stopped"
    assert dummy_proc.terminated is True


def test_deep_mind_clis_studios_and_skills_deduplicated(
    tmp_path: Path,
    moonlight_paths: MoonlightPaths,
) -> None:
    from moonlight.capabilities.studios import ExternalStudioSpec
    from moonlight.dispatch.adapters import CLIRegistry

    # 1. CLIs: rsi & harness-rl registered with aliases & read-only rules, no duplicate media-cli/mas
    reg = CLIRegistry(paths=moonlight_paths, load_user_config=False)
    names = [s.name for s in reg.list_adapters()]
    assert len(names) == len(set(names))
    assert "rsi" in names
    assert "harness-rl" in names
    assert reg.resolve_alias("rsi-cli") == "rsi"
    assert reg.resolve_alias("agent-rl") == "harness-rl"
    assert reg.classify_invocation_readonly("rsi", "status /tmp/proj") is True
    assert reg.classify_invocation_readonly("rsi", "run /tmp/proj") is False
    assert reg.classify_invocation_readonly("harness-rl", "compare a.json b.json") is True
    assert reg.classify_invocation_readonly("harness-rl", "train") is False

    # 2. Studios: static_dir and external uvicorn launch commands
    rc_root = _build_fixture_research_cli(tmp_path)
    rl_dist = tmp_path / "rl_dist"
    rl_dist.mkdir()
    (rl_dist / "index.html").write_text("<h1>RL</h1>", encoding="utf-8")
    dr_dir = tmp_path / "deep_research"
    (dr_dir / "reader").mkdir(parents=True)
    (dr_dir / "reader" / "app.py").write_text("# app\n", encoding="utf-8")

    cfg = MoonlightConfig(research_cli_root=rc_root)
    mgr = StudiosManager(
        config=cfg,
        paths=moonlight_paths,
        research_cli_root=rc_root,
        external_studios=[
            ExternalStudioSpec(
                id="rl-course-studio",
                name="RL Course",
                group="science-learning",
                default_port=8921,
                launch_kind="static_dir",
                static_dir=rl_dist,
                check_path=rl_dist / "index.html",
            ),
            ExternalStudioSpec(
                id="deep-research-reader",
                name="Deep Research Reader",
                group="knowledge-ai",
                default_port=8787,
                launch_kind="uvicorn",
                uvicorn_module="reader.app:app",
                check_path=dr_dir / "reader" / "app.py",
                working_dir=dr_dir,
            ),
        ],
    )
    rl_cmd = mgr.build_launch_command("rl-course-studio")
    assert "-m" in rl_cmd and "http.server" in rl_cmd and "8921" in rl_cmd
    dr_cmd = mgr.build_launch_command("deep-research-reader")
    assert "uvicorn" in dr_cmd and "reader.app:app" in dr_cmd and "8787" in dr_cmd

    # 3. Skills: deep-mind skills discovered and deduplicated by higher-priority research-cli
    dm_root = tmp_path / "deep-mind"
    (dm_root / "media-cli").mkdir(parents=True)
    (dm_root / "media-cli" / "SKILL.md").write_text(
        "---\nname: media-cli\ndescription: Unified multimedia CLI\n---\n# media-cli\n",
        encoding="utf-8",
    )
    (dm_root / "multi-agents" / "skills" / "cross-verification").mkdir(parents=True)
    (dm_root / "multi-agents" / "skills" / "cross-verification" / "SKILL.md").write_text(
        "---\nname: cross-verification\ndescription: Evidence-first verification\n---\n# CV\n",
        encoding="utf-8",
    )
    scanner = SkillsScanner(
        config=cfg,
        paths=moonlight_paths,
        repo_root=tmp_path / "empty_repo",
        research_cli_root=rc_root,
        deep_mind_root=dm_root,
    )
    skills = scanner.scan()
    by_name = {s.name: s for s in skills}
    assert by_name["media-cli"].source == "deep-mind"
    assert by_name["cross-verification"].source == "deep-mind"
    assert len(skills) == len(by_name)


def test_codex_standard_skill_priority_mount_unmount_and_prompt(
    tmp_path: Path,
    moonlight_paths: MoonlightPaths,
) -> None:
    """Verify Codex workspace-first priority, .agents/skills mounting/unmounting, and progressive disclosure prompt."""
    from fastapi.testclient import TestClient

    from moonlight.daemon.app import create_app

    rc_root = _build_fixture_research_cli(tmp_path)
    project_root = tmp_path / "my_project"
    (project_root / ".git").mkdir(parents=True)
    sub_dir = project_root / "packages" / "api"
    sub_dir.mkdir(parents=True)

    # Global user skill in ~/.moonlight/skills
    _write_skill(
        moonlight_paths.skills_dir,
        "shared-skill",
        name="shared-skill",
        description="Global version of shared skill",
    )
    # Project workspace override in .agents/skills (Codex standard) -> must beat user global!
    _write_skill(
        project_root / ".agents" / "skills",
        "shared-skill",
        name="shared-skill",
        description="Project .agents override of shared skill",
    )

    cfg = MoonlightConfig(research_cli_root=rc_root, outputs_root=rc_root / "outputs")
    scanner = SkillsScanner(
        config=cfg,
        paths=moonlight_paths,
        repo_root=tmp_path / "empty_repo",
        research_cli_root=rc_root,
        include_host_global_skills=False,
    )

    # Scanning from nested subdir walks up to git root and finds .agents/skills with workspace priority
    skills = scanner.scan(cwd=sub_dir)
    by_name = {s.name: s for s in skills}
    assert by_name["shared-skill"].source == "workspace"
    assert by_name["shared-skill"].in_workspace is True
    assert by_name["shared-skill"].active_in_session is True
    assert "Project .agents override" in by_name["shared-skill"].description
    assert by_name["local-image-generator"].in_workspace is False
    assert by_name["local-image-generator"].active_in_session is False

    # Strict Codex standard: only active (workspace + user-global) skills enter system prompt;
    # unmounted library skills (`research-cli`, `deep-mind`) are NOT auto-injected.
    prompt_block = scanner.build_skills_system_prompt(cwd=project_root)
    assert "<available_skills>" in prompt_block
    assert "Workspace Skills (active in current project):" in prompt_block
    assert "shared-skill" in prompt_block
    assert "local-image-generator" not in prompt_block

    # Mount & unmount via Daemon REST API
    app = create_app(config=cfg, paths=moonlight_paths, manage_lifecycle=False, start_idle_reaper=False)
    app.state.daemon.skills_scanner = scanner
    with TestClient(app) as tc:
        # 1. Mount library skill into <project_root>/.agents/skills/local-image-generator via symlink
        m_resp = tc.post(
            "/api/v1/skills/mount",
            json={"skill_name": "local-image-generator", "cwd": str(project_root), "mode": "symlink"},
        )
        assert m_resp.status_code == 200
        m_data = m_resp.json()
        assert m_data["ok"] is True
        mounted_path = project_root / ".agents" / "skills" / "local-image-generator"
        assert mounted_path.is_symlink()
        assert m_data["skill"]["in_workspace"] is True
        assert m_data["skill"]["active_in_session"] is True
        assert m_data["skill"]["mounted_in_workspace"] is True
        assert m_data["skill"]["mount_type"] == "symlink"

        # After mounting, the skill is now active in the system prompt
        prompt_after_mount = scanner.build_skills_system_prompt(cwd=project_root)
        assert "local-image-generator" in prompt_after_mount

        # GET /api/v1/skills?cwd=...&workspace_only=true reflects newly mounted skill
        ws_list = tc.get(
            "/api/v1/skills",
            params={"cwd": str(project_root), "workspace_only": "true"},
        ).json()
        ws_names = {s["name"] for s in ws_list}
        assert "local-image-generator" in ws_names
        assert "shared-skill" in ws_names

        # 2. Unmount removes symlink cleanly without touching library source
        u_resp = tc.post(
            "/api/v1/skills/unmount",
            json={"skill_name": "local-image-generator", "cwd": str(project_root)},
        )
        assert u_resp.status_code == 200
        assert not mounted_path.exists()
        assert (rc_root / "skills" / "local-image-generator" / "SKILL.md").is_file()
        assert "local-image-generator" not in scanner.build_skills_system_prompt(cwd=project_root)

        # 3. Copy mode creates a real standalone directory copy
        c_resp = tc.post(
            "/api/v1/skills/mount",
            json={"skill_name": "local-image-generator", "cwd": str(project_root), "mode": "copy"},
        )
        assert c_resp.status_code == 200
        assert mounted_path.is_dir() and not mounted_path.is_symlink()
        assert c_resp.json()["skill"]["mount_type"] == "copy"

        # 4. Creating a session with mount_skills automatically mounts them into the session cwd
        sess_proj = tmp_path / "fresh_session_project"
        sess_proj.mkdir()
        s_resp = tc.post(
            "/api/v1/sessions",
            json={
                "title": "Mounted Session",
                "cwd": str(sess_proj),
                "mount_skills": ["local-image-generator"],
                "mount_mode": "symlink",
            },
        )
        assert s_resp.status_code == 200
        assert (sess_proj / ".agents" / "skills" / "local-image-generator").is_symlink()
        assert "local-image-generator" in scanner.build_skills_system_prompt(cwd=sess_proj)


# ---------------------------------------------------------------------------
# 3. CapabilityTester Tests (Quick Check, Smoke Test, Full Live Test)
# ---------------------------------------------------------------------------


def _make_tester_fixtures(
    tmp_path: Path,
    moonlight_paths: MoonlightPaths,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[CapabilityTester, list[tuple[str, str]], list[str]]:
    rc_root = _build_fixture_research_cli(tmp_path)
    vault_root = _build_fixture_vault(tmp_path)
    rsi_root = _build_fixture_rsi(tmp_path)

    # Ensure all 5 venvs & checkpoints exist so doctor reports ok
    for venv in (".venv", ".venv-optiq", ".venv-tts", ".venv-cosyvoice", ".venv-mflux"):
        (rc_root / venv / "bin").mkdir(parents=True, exist_ok=True)
        (rc_root / venv / "bin" / "python").write_text("#!/bin/sh\n", encoding="utf-8")

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-openai-secret-123456")

    providers = default_providers()
    providers["openai"] = ProviderConfig(
        id="openai",
        kind="openai_compat",
        display_name="OpenAI",
        base_url="https://api.openai.com/v1",
        api_key_env="OPENAI_API_KEY",
        default_model="gpt-4o",
        models=["gpt-4o"],
    )

    cfg = MoonlightConfig(
        research_cli_root=rc_root,
        rsi_cli_root=rsi_root,
        outputs_root=rc_root / "outputs",
        providers=providers,
        kb_mounts=[
            KBMountConfig(
                name="obsidian-personal",
                path=str(vault_root),
                index_file="research/索引.md",
                daily_dir="daily",
                daily_template="templates/日记模板.md",
                is_default=True,
            )
        ],
    )

    # Mock CLI binary in tmp_path
    fake_bin_dir = tmp_path / "bin"
    fake_bin_dir.mkdir(parents=True, exist_ok=True)
    fake_codex = fake_bin_dir / "codex"
    fake_codex.write_text("#!/bin/sh\necho 'codex 1.2.3'\n", encoding="utf-8")
    os.chmod(fake_codex, 0o755)

    cli_reg = CLIRegistry(
        paths=moonlight_paths,
        adapters=[
            CLIAdapterSpec(
                name="codex",
                aliases=["codex-cli"],
                binary=str(fake_codex),
                category="coding-agent",
                health_cmd=[str(fake_codex), "--version"],
                version_cmd=["--version"],
            )
        ],
        load_user_config=False,
    )

    lifecycle_log: list[tuple[str, str]] = []
    unloaded_services: list[str] = []
    running_procs: dict[str, _DummyProc] = {}

    def fake_spawner(cmd: list[str], cwd: str, env: dict[str, str], log_handle: Any) -> _DummyProc:
        proc = _DummyProc(pid=60000 + len(running_procs))
        running_procs[cmd[2] if len(cmd) > 2 else "proc"] = proc
        return proc

    async def fake_http(
        method: str,
        url: str,
        json_body: dict[str, Any] | None,
        timeout: float,
    ) -> tuple[int, dict[str, Any]]:
        if url.endswith("/v1/models"):
            return 200, {"data": [{"id": "qwen35"}]}
        if url.endswith("/health"):
            return 200, {"ok": True, "loaded": True}
        if url.endswith("/load"):
            return 200, {"ok": True, "loaded": True}
        if url.endswith("/unload"):
            for sid, spec in build_service_registry(cfg).items():
                if spec.unload_url == url:
                    unloaded_services.append(sid)
            return 200, {"ok": True, "loaded": False}
        if url.endswith("/v1/chat/completions"):
            lifecycle_log.append(("probe", "qwen35"))
            return 200, {
                "choices": [{"message": {"content": "OK"}}],
                "usage": {"completion_tokens": 2},
            }
        if url.endswith("/v1/embeddings"):
            lifecycle_log.append(("probe", "embedding"))
            return 200, {
                "data": [
                    {"embedding": [1.0, 0.0, 0.5]},
                    {"embedding": [0.9, 0.1, 0.5]},
                ]
            }
        if url.endswith("/transcribe"):
            lifecycle_log.append(("probe", "stt"))
            return 200, {"ok": True, "text": "hello", "elapsed_sec": 0.05}
        if url.endswith("/generate"):
            lifecycle_log.append(("probe", "mflux-image"))
            return 200, {
                "ok": True,
                "output_path": str(rc_root / "outputs" / "probe.png"),
                "width": 512,
                "height": 512,
                "steps": 4,
                "elapsed_sec": 1.2,
            }
        if url.endswith("/predict"):
            lifecycle_log.append(("probe", "timeseries"))
            return 200, {"model": "timesfm3-mlx", "result": {"forecast": [11.0, 12.0, 13.0, 14.0]}}
        return 404, {"error": f"unhandled {method} {url}"}

    sup = ServiceSupervisor(
        cfg,
        paths=moonlight_paths,
        spawner=fake_spawner,
        http_requester=fake_http,
        poll_interval_sec=0.01,
    )
    # Track unload calls even when supports_unload=False (e.g. qwen35-9b stops via _stop_unlocked)
    orig_unload = sup.unload

    async def tracked_unload(service_id: str, payload: dict[str, Any] | None = None) -> Any:
        unloaded_services.append(service_id)
        return await orig_unload(service_id, payload=payload)

    monkeypatch.setattr(sup, "unload", tracked_unload)

    def provider_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "gpt-4o"}]})
        return httpx.Response(404)

    router = ModelRouter(cfg, paths=moonlight_paths, transport=httpx.MockTransport(provider_handler))
    kb_engine = KnowledgeEngine(config=cfg, paths=moonlight_paths)

    def fake_cli_runner(argv: list[str], timeout_sec: float) -> tuple[bool, str]:
        return True, f"mock ok: {Path(argv[0]).name}"

    tester = CapabilityTester(
        config=cfg,
        paths=moonlight_paths,
        supervisor=sup,
        cli_registry=cli_reg,
        skills_scanner=SkillsScanner(config=cfg, paths=moonlight_paths, research_cli_root=rc_root),
        studios_manager=StudiosManager(config=cfg, paths=moonlight_paths, research_cli_root=rc_root),
        model_router=router,
        knowledge_engine=kb_engine,
        http_requester=fake_http,
        cli_runner=fake_cli_runner,
    )
    return tester, lifecycle_log, unloaded_services


@pytest.mark.asyncio
async def test_capability_tester_quick_check_and_card_smoke_tests(
    tmp_path: Path,
    moonlight_paths: MoonlightPaths,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tester, _, _ = _make_tester_fixtures(tmp_path, moonlight_paths, monkeypatch)

    # Quick Check (<5s, zero GPU)
    quick = await tester.run_quick_check(check_providers=True, provider_ids=["openai"])
    assert quick.mode == "quick"
    assert quick.duration_ms < 5000.0
    by_cat = {r.category: r for r in quick.results}
    assert by_cat["doctor"].ok is True
    assert by_cat["skill"].metrics["total"] >= 9
    assert by_cat["studio"].metrics["total"] == 17
    assert by_cat["studio"].metrics["unique_ports"] is True
    assert by_cat["kb"].ok is True
    assert by_cat["evolution"].ok is True
    assert by_cat["provider"].ok is True

    # Per-card Smoke Tests for every category
    svc_llm = await tester.run_card_smoke_test("service", "qwen35-9b")
    assert svc_llm.ok is True
    assert svc_llm.metrics["tokens_per_sec"] > 0

    svc_emb = await tester.run_card_smoke_test("service", "embedding")
    assert svc_emb.ok is True
    assert svc_emb.metrics["dimension"] == 3
    assert svc_emb.metrics["cosine_similarity"] > 0.8

    svc_stt = await tester.run_card_smoke_test("service", "stt")
    assert svc_stt.ok is True

    svc_tts = await tester.run_card_smoke_test("service", "tts")
    assert svc_tts.ok is True

    svc_img = await tester.run_card_smoke_test("service", "mflux-image")
    assert svc_img.ok is True

    svc_ts = await tester.run_card_smoke_test("service", "timeseries")
    assert svc_ts.ok is True
    assert svc_ts.metrics["horizon"] == 4

    cli_res = await tester.run_card_smoke_test("cli", "codex")
    assert cli_res.ok is True

    skill_ok = await tester.run_card_smoke_test("skill", "local-image-generator")
    assert skill_ok.ok is True
    skill_bad = await tester.run_card_smoke_test("skill", "image-generator")
    assert skill_bad.ok is False

    studio_res = await tester.run_card_smoke_test("studio", "local_ai_hub")
    assert studio_res.ok is True
    assert studio_res.metrics["port"] == 8914

    kb_res = await tester.run_card_smoke_test("kb", "obsidian-personal")
    assert kb_res.ok is True

    evo_res = await tester.run_card_smoke_test("evolution", "rsi-cli")
    assert evo_res.ok is True
    assert evo_res.metrics["ast_audit_demo_passed"] is True

    prov_res = await tester.run_card_smoke_test("provider", "openai")
    assert prov_res.ok is True


@pytest.mark.asyncio
async def test_capability_tester_full_live_test_sequential_and_unloads_heavy_models(
    tmp_path: Path,
    moonlight_paths: MoonlightPaths,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tester, _, unloaded_services = _make_tester_fixtures(tmp_path, moonlight_paths, monkeypatch)

    events = [
        ev
        async for ev in tester.run_full_live_test(
            run_id="run_test_1",
            include_providers=True,
        )
    ]

    assert events[0].type == "test.started"
    assert events[0].run_id == "run_test_1"
    assert events[-1].type == "test.completed"
    assert events[-1].summary is not None
    assert events[-1].summary["failed"] == 0

    completed_items = [
        ev for ev in events if ev.type == "test.item" and ev.status == "completed"
    ]
    service_order = [ev.id for ev in completed_items if ev.category == "service"]
    assert service_order == [
        "qwen35-9b",
        "mflux-image",
        "qwen35-4b",
        "timeseries",
        "embedding",
        "stt",
        "tts",
    ]

    # Heavy models (qwen35-9b, mflux-image) & port-group qwen35-4b are unloaded after each step
    assert "qwen35-9b" in unloaded_services
    assert "mflux-image" in unloaded_services
    assert "qwen35-4b" in unloaded_services

    # Final memory usage should not leave heavy models resident
    mem = tester.supervisor.get_memory_status()
    assert mem.active_loaded_gb <= mem.budget_gb

    # Ensure WS envelope dict omits None keys cleanly
    ws_payload = events[0].to_ws_payload()
    assert ws_payload == {"type": "test.started", "run_id": "run_test_1", "total": events[0].total}


# ---------------------------------------------------------------------------
# 4. Tools (`load_skill`, `open_studio`, `web_search`) + ToolRegistry Integration
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_skills_web_tools_and_registry_integration(
    tmp_path: Path,
    moonlight_paths: MoonlightPaths,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rc_root = _build_fixture_research_cli(tmp_path)
    cfg = MoonlightConfig(research_cli_root=rc_root, outputs_root=rc_root / "outputs")
    scanner = SkillsScanner(config=cfg, paths=moonlight_paths, research_cli_root=rc_root)

    probe_up = {"running": False}

    def fake_spawner(cmd: list[str], cwd: str, env: dict[str, str], log_handle: Any) -> _DummyProc:
        probe_up["running"] = True
        return _DummyProc(pid=77701)

    async def fake_probe(url: str, timeout: float) -> tuple[int, dict[str, Any]]:
        if probe_up["running"]:
            return 200, {"ok": True}
        raise httpx.ConnectError("stopped")

    studios_mgr = StudiosManager(
        config=cfg,
        paths=moonlight_paths,
        research_cli_root=rc_root,
        spawner=fake_spawner,
        http_probe=fake_probe,
        poll_interval_sec=0.01,
    )

    # load_skill
    loaded = json.loads(load_skill("architecture-diagram", scanner=scanner))
    assert loaded["ok"] is True
    assert loaded["name"] == "architecture-diagram"
    assert "Sub-skill content for architecture-diagram" in loaded["content_md"]

    missing = json.loads(load_skill("nonexistent-skill", scanner=scanner))
    assert missing["ok"] is False
    assert "nonexistent-skill" in missing["error"]

    # open_studio
    opened = json.loads(await open_studio("local_ai_hub", studios_manager=studios_mgr))
    assert opened["ok"] is True
    assert opened["url"] == "http://127.0.0.1:8914"
    assert opened["status"] == "running"
    await studios_mgr.shutdown_all()

    # web_search disabled when TAVILY_API_KEY absent
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    disabled_res = json.loads(await web_search("Apple Silicon MLX", config=cfg, paths=moonlight_paths))
    assert disabled_res["ok"] is False
    assert disabled_res["disabled"] is True

    # web_search enabled when TAVILY_API_KEY configured (mocked transport)
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-secret-test-key-99999")

    def tavily_handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        assert payload["api_key"] == "tvly-secret-test-key-99999"
        assert payload["query"] == "Moonlight MLX"
        return httpx.Response(
            200,
            json={
                "answer": "Moonlight orchestrates local MLX models.",
                "results": [
                    {
                        "title": "MLX Guide",
                        "url": "https://example.com/mlx",
                        "content": "Fast local inference on Apple Silicon.",
                        "score": 0.98,
                    }
                ],
            },
        )

    ok_search = json.loads(
        await web_search(
            "Moonlight MLX",
            config=cfg,
            paths=moonlight_paths,
            transport=httpx.MockTransport(tavily_handler),
        )
    )
    assert ok_search["ok"] is True
    assert ok_search["answer"] == "Moonlight orchestrates local MLX models."
    assert len(ok_search["results"]) == 1

    # Secret redaction on HTTP error
    def tavily_err_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="Invalid key tvly-secret-test-key-99999")

    err_search = json.loads(
        await web_search(
            "Moonlight MLX",
            config=cfg,
            paths=moonlight_paths,
            transport=httpx.MockTransport(tavily_err_handler),
        )
    )
    assert err_search["ok"] is False
    assert "tvly-secret-test-key-99999" not in err_search["error"]
    assert "***REDACTED***" in err_search["error"]

    # ToolRegistry integration (build_default_registry automatically loads skills_web.build_tools)
    registry = build_default_registry(
        config=cfg,
        paths=moonlight_paths,
        skills_scanner=scanner,
        studios_manager=studios_mgr,
        transport=httpx.MockTransport(tavily_handler),
    )
    assert "load_skill" in registry
    assert "open_studio" in registry
    assert "web_search" in registry
    assert len(build_skills_web_tools(config=cfg, paths=moonlight_paths)) == 3

    exec_res = json.loads(await registry.execute("load_skill", {"skill_name": "zhihu"}))
    assert exec_res["ok"] is True
    assert exec_res["name"] == "zhihu"
