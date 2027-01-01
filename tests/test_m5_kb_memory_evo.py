"""M5 tests: Obsidian 4-layer KB, incremental daily journal, 5-layer memory, L1/L2/L3 self-evolution."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from moonlight.config import (
    DEFAULT_RSI_CLI_ROOT,
    KBMountConfig,
    MoonlightConfig,
    MoonlightPaths,
    ensure_home_dirs,
)
from moonlight.evolution import (
    EvolutionManager,
    MemoryBudgetError,
)
from moonlight.knowledge import (
    HTTPEmbeddingClient,
    KBIndexer,
    KnowledgeEngine,
    append_daily,
    rename_note,
    write_note,
)
from moonlight.memory import MemoryManager
from moonlight.storage import Storage
from moonlight.tools.kb_memory_tools import build_kb_memory_tools


def _create_tmp_vault(tmp_path: Path) -> Path:
    vault = tmp_path / "obsidian_vault"
    (vault / ".git").mkdir(parents=True)
    (vault / ".git" / "config.md").write_text("# secret git md\n", encoding="utf-8")
    (vault / ".obsidian").mkdir()
    (vault / ".obsidian" / "workspace.md").write_text("# workspace\n", encoding="utf-8")
    (vault / ".trash").mkdir()
    (vault / ".trash" / "deleted.md").write_text("# trashed\n", encoding="utf-8")
    (vault / "skills").mkdir()
    (vault / "skills" / "ignored_skill.md").write_text("# skill\n", encoding="utf-8")
    (vault / "templates").mkdir()
    (vault / "templates" / "日记模板.md").write_text(
        """---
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

## 今日完成（Done）
- **工作与项目**：

## 思考与收获（Insights）
- 

## 明日待办（Next）
- [ ] 

> [!note]- 原始流水记录
> - 
""",
        encoding="utf-8",
    )

    research = vault / "research"
    topic_dir = research / "06_大模型强化学习算法调研"
    assets_dir = topic_dir / "assets" / "media"
    assets_dir.mkdir(parents=True)
    (assets_dir / "grpo_loss.png").write_bytes(b"fake-png-formula")
    (assets_dir / "arch.png").write_bytes(b"fake-png-diagram")

    (topic_dir / "大模型强化学习算法调研.md").write_text(
        """---
title: "大模型强化学习算法调研"
category: "AI 技术调研"
date: 2026-12-20
status: "已整理"
images: 2
tags:
  - RL
  - GRPO
summary: "对比 PPO、GRPO 与 GSPO 的核心目标函数"
---

# 大模型强化学习算法调研

> [!info]- 相关笔记
> [[research/索引|Research 知识库索引]] · [[research/03_Harness-RL/Harness-RL|Harness-RL]]

## 1. GRPO 算法原理

GRPO（Group Relative Policy Optimization）取消了 Critic 网络，通过组内奖励归一化计算优势函数。
公式如下：
![formula|120](assets/media/grpo_loss.png)

架构图：
![GRPO 架构图](assets/media/arch.png)

## 2. GSPO 改进点

GSPO 在序列级别计算重要性采样比率，降低长输出方差。
""",
        encoding="utf-8",
    )

    h_dir = research / "03_Harness-RL"
    h_dir.mkdir(parents=True)
    (h_dir / "Harness-RL.md").write_text(
        """---
title: "Harness-RL 技术方向调研"
category: "AI 技术调研"
date: 2026-12-21
tags:
  - Harness-RL
  - MLX
---

# Harness-RL 技术方向调研

## 1. 本地 MLX 训练链路

支持 Apple Silicon 统一内存上的小批量 GRPO 训练。
""",
        encoding="utf-8",
    )

    (research / "索引.md").write_text(
        """---
title: "Research 知识库索引"
category: "索引"
date: 2026-12-25
tags:
  - MOC
---

# Research 知识库索引

## AI 大模型技术调研

- [[research/06_大模型强化学习算法调研/大模型强化学习算法调研|06 · 大模型强化学习算法调研]]
- [[research/03_Harness-RL/Harness-RL|03 · Harness-RL 技术方向调研]]
""",
        encoding="utf-8",
    )
    return vault


def _make_config(tmp_path: Path, vault_root: Path, *, research_root: Path | None = None) -> MoonlightConfig:
    rc_root = research_root or (tmp_path / "fake_research_cli")
    rc_root.mkdir(parents=True, exist_ok=True)
    return MoonlightConfig(
        research_cli_root=rc_root,
        rsi_cli_root=DEFAULT_RSI_CLI_ROOT,
        outputs_root=rc_root / "outputs",
        kb_mounts=[
            KBMountConfig(
                name="obsidian-personal",
                path=str(vault_root),
                vault_id="",
                index_file="research/索引.md",
                daily_dir="daily",
                daily_template="templates/日记模板.md",
                is_default=True,
            )
        ],
    )


def _mock_embed_transport(online: bool = True) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if not online:
            raise httpx.ConnectError("Connection refused", request=request)
        if request.url.path.endswith("/health"):
            return httpx.Response(200, json={"ok": True})
        if request.url.path.endswith("/embeddings"):
            body = json.loads(request.content.decode("utf-8"))
            inputs = body.get("input", [])
            data = []
            for idx, txt in enumerate(inputs):
                low = str(txt).lower()
                # Deterministic 4-dim semantic vector distinguishing RL/GRPO vs MLX/Harness vs Daily
                vec = [
                    1.0 if ("grpo" in low or "强化学习" in low or "critic" in low) else 0.1,
                    1.0 if ("mlx" in low or "harness" in low or "apple" in low) else 0.1,
                    1.0 if ("日记" in low or "daily" in low) else 0.1,
                    0.2 + 0.01 * idx,
                ]
                data.append({"index": idx, "embedding": vec})
            return httpx.Response(200, json={"data": data})
        return httpx.Response(404)

    return httpx.MockTransport(handler)


# ----------------------------------------------------------------------
# 1. Knowledge Base 4-Layer Retrieval & Incremental FAISS/Numpy Index
# ----------------------------------------------------------------------


def test_kb_four_layer_retrieval_and_offline_fallback(
    tmp_path: Path, moonlight_paths: MoonlightPaths
) -> None:
    vault = _create_tmp_vault(tmp_path)
    cfg = _make_config(tmp_path, vault)

    # Offline :8104 client (must degrade cleanly without spawning any service)
    offline_client = HTTPEmbeddingClient(transport=_mock_embed_transport(online=False))
    kb = KnowledgeEngine(config=cfg, paths=moonlight_paths, embed_client=offline_client)

    # L1 locate: skips .git/.obsidian/.trash/skills/templates
    idx = kb.get_index()
    rel_paths = {n["path"] for n in idx["notes"]}
    assert "research/06_大模型强化学习算法调研/大模型强化学习算法调研.md" in rel_paths
    assert not any(
        p.startswith((".git/", ".obsidian/", ".trash/", "skills/", "templates/"))
        for p in rel_paths
    )

    loc = kb.locate("GRPO 强化学习")
    assert loc["candidates"]
    top_path = loc["candidates"][0]["path"]
    assert "大模型强化学习算法调研.md" in top_path

    # L2 search degrades cleanly to keyword_fallback when :8104 is unreachable
    res = kb.search("GRPO Critic 网络")
    assert res["mode"] == "keyword_fallback"
    assert res["hits"]
    assert "GRPO" in res["hits"][0]["snippet"]

    # L2 outline
    outline = kb.outline(top_path)
    assert any("GRPO" in h["title"] for h in outline)

    # L3 read_section by heading and by line range
    sec = kb.read_section(top_path, heading="2. GSPO 改进点")
    assert "GSPO" in sec["content"]
    assert "Critic 网络" not in sec["content"]

    slice_sec = kb.read_section(top_path, start_line=1, end_line=12)
    assert "大模型强化学习算法调研" in slice_sec["content"]

    with pytest.raises(PermissionError):
        kb.read_section("../outside.md")

    # L4 follow_links distinguishes formula vs diagram & resolves wikilinks
    links = kb.follow_links(top_path)
    assert len(links["formulas"]) == 1
    assert links["formulas"][0]["alt"].startswith("formula")
    assert links["formulas"][0]["exists"] is True
    assert len(links["diagrams"]) == 1
    assert links["diagrams"][0]["alt"] == "GRPO 架构图"
    assert any(w["resolved_path"] == "research/03_Harness-RL/Harness-RL.md" for w in links["wikilinks"])


def test_kb_incremental_faiss_and_numpy_hybrid_search(
    tmp_path: Path, moonlight_paths: MoonlightPaths
) -> None:
    vault = _create_tmp_vault(tmp_path)
    cfg = _make_config(tmp_path, vault)

    embed_calls: list[int] = []
    base_client = HTTPEmbeddingClient(transport=_mock_embed_transport(online=True))

    class CountingClient:
        def embed(self, texts: list[str], *, is_query: bool = False) -> list[list[float]] | None:
            embed_calls.append(len(texts))
            return base_client.embed(texts, is_query=is_query)

    indexer = KBIndexer(paths=moonlight_paths, embed_client=CountingClient(), use_faiss=True)
    kb = KnowledgeEngine(config=cfg, paths=moonlight_paths, indexer=indexer)

    first = kb.reindex()
    assert first["ok"] is True
    assert first["mode"] == "hybrid"
    assert first["backend"] == "faiss"
    assert first["changed_files"] == 3
    assert (moonlight_paths.kb_index_dir / "obsidian-personal" / "index.faiss").is_file()

    # Second reindex with no changes must reuse cached vectors (0 embed calls!)
    calls_before = len(embed_calls)
    second = kb.reindex()
    assert second["unchanged_files"] == 3
    assert second["changed_files"] == 0
    assert len(embed_calls) == calls_before

    # Hybrid search uses FAISS
    hits_res = kb.search("GRPO 算法")
    assert hits_res["mode"] == "hybrid"
    assert hits_res["hits"]

    # Pure-numpy cosine fallback when FAISS disabled
    np_indexer = KBIndexer(paths=moonlight_paths, embed_client=base_client, use_faiss=False)
    np_res = np_indexer.reindex(kb.get_mount(), force=True)
    assert np_res["backend"] == "numpy"
    sem = np_indexer.semantic_search(kb.get_mount(), "MLX 训练")
    assert sem is not None and len(sem) >= 1

    # Multi-vault mount addition
    second_vault = tmp_path / "extra_vault"
    second_vault.mkdir()
    (second_vault / "notes.md").write_text("# Extra Vault\n\nSecond mount content.\n", encoding="utf-8")
    kb.add_mount(KBMountConfig(name="work-notes", path=str(second_vault), index_file="索引.md"), persist=True)
    assert len(kb.list_mounts()) == 2
    assert kb.search("Second mount", mount_name="work-notes")["hits"]


# ----------------------------------------------------------------------
# 2. Obsidian Write-back & Incremental Daily Journal
# ----------------------------------------------------------------------


def test_kb_daily_journal_incremental_append_and_note_ops(
    tmp_path: Path, moonlight_paths: MoonlightPaths
) -> None:
    vault = _create_tmp_vault(tmp_path)
    cfg = _make_config(tmp_path, vault)
    kb = KnowledgeEngine(config=cfg, paths=moonlight_paths)

    # First append creates daily/2026/2026-12/2026-12-31.md from template
    r1 = append_daily(kb, "完成 M5 知识库检索模块实现", section="done", date="2026-12-31")
    assert r1["created"] is True
    assert r1["path"] == "daily/2026/2026-12/2026-12-31.md"

    # Second append to same & different sections must preserve existing entry!
    r2 = append_daily(kb, "验证 Harness-RL 离线测试通过", section="done", date="2026-12-31")
    assert r2["created"] is False
    append_daily(kb, "四层渐进式查询能大幅节省上下文", section="insights", date="2026-12-31")
    append_daily(kb, "补充端到端集成测试", section="next", date="2026-12-31")
    append_daily(kb, "20:10 运行 pytest 全绿", section="log", date="2026-12-31")

    daily_text = (vault / r1["path"]).read_text(encoding="utf-8")
    assert "完成 M5 知识库检索模块实现" in daily_text
    assert "验证 Harness-RL 离线测试通过" in daily_text
    assert "[[research/03_Harness-RL/Harness-RL|Harness-RL]]" in daily_text
    assert "四层渐进式查询能大幅节省上下文" in daily_text
    assert "- [ ] 补充端到端集成测试" in daily_text
    assert "> - 20:10 运行 pytest 全绿" in daily_text
    assert 'summary: "' in daily_text or "summary:" in daily_text

    # Write compliant note & update research/索引.md
    w = write_note(
        kb,
        "research/21_TestTopic/测试笔记.md",
        title="测试调研笔记",
        category="AI 技术调研",
        body="## 核心结论\n\n这是一个测试调研结论。\n",
        tags=["测试", "Moonlight"],
        date="2026-12-31",
    )
    assert w["index_updated"] is True
    note_text = (vault / "research/21_TestTopic/测试笔记.md").read_text(encoding="utf-8")
    assert "# 测试调研笔记" in note_text
    assert "> [!info]- 相关笔记" in note_text
    assert "[[research/21_TestTopic/测试笔记|测试调研笔记]]" in (vault / "research/索引.md").read_text(encoding="utf-8")

    # Rename note updates wikilinks in index
    ren = rename_note(
        kb,
        "research/21_TestTopic/测试笔记.md",
        "research/21_TestTopic/测试笔记_重命名.md",
        use_obsidian_cli=False,
    )
    assert ren["ok"] is True
    assert "research/索引.md" in ren["updated_files"]
    assert "[[research/21_TestTopic/测试笔记_重命名|测试调研笔记]]" in (vault / "research/索引.md").read_text(
        encoding="utf-8"
    )


# ----------------------------------------------------------------------
# 3. 5-Layer MemoryManager CRUD & Export to KB
# ----------------------------------------------------------------------


def test_memory_five_layers_crud_and_kb_export(
    tmp_path: Path, moonlight_paths: MoonlightPaths, storage: Storage
) -> None:
    vault = _create_tmp_vault(tmp_path)
    cfg = _make_config(tmp_path, vault)
    ensure_home_dirs(moonlight_paths)

    offline_client = HTTPEmbeddingClient(transport=_mock_embed_transport(online=False))
    kb = KnowledgeEngine(config=cfg, paths=moonlight_paths, embed_client=offline_client)
    mem = MemoryManager(storage, config=cfg, paths=moonlight_paths, embed_client=offline_client, kb_engine=kb)

    # Layer 1: working
    sess = storage.create_session(title="Memory Test Session", cwd=str(tmp_path / "proj"))
    storage.add_message(sess.id, role="user", content="请使用 uv 管理依赖")
    working = mem.get_working_memory(sess.id)
    assert len(working["messages"]) == 1

    # Layer 2: episodic CRUD + offline keyword/TF-IDF search
    m1 = mem.add(
        title="Apple Silicon 内存护栏",
        content="32GB Mac 下不要同时加载 Qwen3.5-9B 和 mflux-image",
        layer="episodic",
        scope_cwd=sess.cwd,
        source_session_id=sess.id,
        pinned=True,
    )
    m2 = mem.add(
        title="Python 环境隔离",
        content="mlx-audio 和 mlx-audio-plus 必须隔离在不同 venv",
        layer="episodic",
        scope_cwd=sess.cwd,
    )
    assert len(mem.list(layer="episodic")) == 2

    search_res = mem.search("mflux-image 内存")
    assert search_res["mode"] == "keyword_fallback"
    assert search_res["items"][0]["id"] == m1.id

    mem.update(m2.id, title="Python 严格环境隔离", pinned=True)
    assert mem.get(m2.id).pinned is True

    # Layer 3: user_profile (preserves unmanaged text, syncs update & delete)
    mem.update_user_profile("# Custom Unmanaged Header\nKeep me intact.\n")
    up_mem = mem.add(
        title="代码风格偏好", content="始终使用 Python 类型注解与 pytest", layer="user_profile"
    )
    assert "始终使用 Python 类型注解" in mem.get_user_profile()
    assert "Keep me intact." in mem.get_user_profile()
    mem.update(up_mem.id, title="代码风格偏好 v2", content="优先使用 Pydantic v2 与 pytest")
    prof_after_upd = mem.get_user_profile()
    assert "优先使用 Pydantic v2 与 pytest" in prof_after_upd
    assert "始终使用 Python 类型注解与 pytest" not in prof_after_upd
    assert "Keep me intact." in prof_after_upd
    assert mem.delete(up_mem.id) is True
    prof_after_del = mem.get_user_profile()
    assert "优先使用 Pydantic v2 与 pytest" not in prof_after_del
    assert "Keep me intact." in prof_after_del

    # Layer 4: project (syncs update & delete while preserving unmanaged text)
    proj_dir = Path(sess.cwd)
    proj_dir.mkdir(parents=True, exist_ok=True)
    (proj_dir / "AGENTS.md").write_text("# Project Agents Rules\n", encoding="utf-8")
    mem.update_project_memory(proj_dir, "项目约定：测试优先使用 tmp_path")
    pm_rec = mem.add(
        title="分支规范",
        content="禁止 force push main",
        layer="project",
        scope_cwd=str(proj_dir),
    )
    assert "禁止 force push main" in mem.get_project_memory(proj_dir)["memory_md"]
    mem.update(pm_rec.id, content="严禁 force push 任何受保护分支")
    pm_after_upd = mem.get_project_memory(proj_dir)["memory_md"]
    assert "严禁 force push 任何受保护分支" in pm_after_upd
    assert "禁止 force push main" not in pm_after_upd
    assert "测试优先使用 tmp_path" in pm_after_upd
    assert mem.delete(pm_rec.id) is True
    pm_after_del = mem.get_project_memory(proj_dir)["memory_md"]
    assert "严禁 force push 任何受保护分支" not in pm_after_del
    assert "测试优先使用 tmp_path" in pm_after_del
    proj_mem = mem.get_project_memory(proj_dir)
    assert "Project Agents Rules" in proj_mem["agents_md"]
    assert "测试优先使用 tmp_path" in proj_mem["memory_md"]

    # Layer 5: export_to_kb promotes memory to Obsidian Vault
    exported = mem.export_to_kb(m1.id)
    assert exported["ok"] is True
    assert Path(exported["abs_path"]).is_file()
    assert mem.get(m1.id).layer == "kb_archive"

    # Delete
    assert mem.delete(m2.id) is True
    assert mem.get(m2.id) is None


# ----------------------------------------------------------------------
# 4. Evolution L1 Reflect + Approve + Rollback
# ----------------------------------------------------------------------


def test_evolution_l1_reflect_approve_and_rollback(
    tmp_path: Path, moonlight_paths: MoonlightPaths, storage: Storage
) -> None:
    vault = _create_tmp_vault(tmp_path)
    cfg = _make_config(tmp_path, vault)
    ensure_home_dirs(moonlight_paths)

    mem = MemoryManager(storage, config=cfg, paths=moonlight_paths)
    mem.update_user_profile("# Initial User Profile\n")
    evo = EvolutionManager(storage, config=cfg, paths=moonlight_paths, memory_manager=mem)

    sess = storage.create_session(title="Reflect Session", cwd=str(tmp_path))
    storage.add_message(sess.id, role="user", content="记住以后所有接口测试优先使用 httpx MockTransport")
    storage.add_message(sess.id, role="assistant", content="好的，已理解。")

    props = evo.reflect_session(sess.id)
    assert len(props) >= 1
    prop = props[0]
    assert prop.tier == "L1"
    assert prop.status == "pending"

    approved = evo.approve_proposal(prop.id)
    assert approved.status == "approved"
    assert Path(approved.snapshot_path).is_file()
    assert "MockTransport" in mem.get_user_profile()

    rolled = evo.rollback_proposal(prop.id)
    assert rolled.status == "rolled_back"
    assert mem.get_user_profile().strip() == "# Initial User Profile"


# ----------------------------------------------------------------------
# 5. Evolution L2 Trace + Skill-Opt Diff + Regression + Approve + Rollback
# ----------------------------------------------------------------------


def test_evolution_l2_skill_optimization_and_non_destructive_override(
    tmp_path: Path, moonlight_paths: MoonlightPaths, storage: Storage
) -> None:
    vault = _create_tmp_vault(tmp_path)
    fake_rc = tmp_path / "fake_research"
    skill_dir = fake_rc / "skills" / "demo-skill"
    skill_dir.mkdir(parents=True)
    orig_skill_md = "---\nname: demo-skill\ndescription: Demo skill\n---\n\n# Demo Skill\n\nRun step 1.\n"
    (skill_dir / "SKILL.md").write_text(orig_skill_md, encoding="utf-8")

    cfg = _make_config(tmp_path, vault, research_root=fake_rc)
    ensure_home_dirs(moonlight_paths)
    evo = EvolutionManager(storage, config=cfg, paths=moonlight_paths)

    # Record failing & high-step traces
    evo.record_trace(
        session_id="s1",
        turn_id="t1",
        skill_name="demo-skill",
        engine="native",
        model_used="qwen35-9b",
        tool_sequence=[{"tool": "run_shell"}],
        errors=["FileNotFoundError: missing input.json"],
        step_count=7,
        duration_ms=1200,
        feedback=-1,
    )
    evo.record_trace(
        session_id="s1",
        turn_id="t2",
        skill_name="demo-skill",
        engine="native",
        model_used="qwen35-9b",
        tool_sequence=[{"tool": "read_file"}],
        errors=[],
        step_count=2,
        duration_ms=400,
        feedback=1,
    )

    prop = evo.propose_skill_optimization("demo-skill")
    assert prop.tier == "L2"
    assert prop.status == "pending"
    assert "+## Guardrails & Trace-Learned Rules" in prop.diff_text
    assert prop.metrics_before["pass_rate"] == 0.5
    assert prop.metrics_after["pass_rate"] > prop.metrics_before["pass_rate"]
    assert prop.metrics_after["regression_passed"] is True

    # Approve writes to MOONLIGHT_HOME/skills/demo-skill/SKILL.md — NEVER mutates fake_rc/skills/
    approved = evo.approve_proposal(prop.id)
    assert approved.status == "approved"
    override_md = moonlight_paths.skills_dir / "demo-skill" / "SKILL.md"
    assert override_md.is_file()
    assert "Guardrails & Trace-Learned Rules" in override_md.read_text(encoding="utf-8")
    assert (skill_dir / "SKILL.md").read_text(encoding="utf-8") == orig_skill_md

    # Rollback removes newly created override
    rolled = evo.rollback_proposal(prop.id)
    assert rolled.status == "rolled_back"
    assert not override_md.exists()

    # L2 gates: reject regression_passed=False, frontmatter_valid=False, pass_rate regression, & outside-skills path
    reg_fail = evo.propose_skill_optimization(
        "demo-skill",
        eval_runner=lambda _s, _c, _cand, _t: {
            "pass_rate": 0.9,
            "frontmatter_valid": True,
            "regression_passed": False,
        },
    )
    with pytest.raises(PermissionError, match="regression gate"):
        evo.approve_proposal(reg_fail.id)

    fm_fail = evo.propose_skill_optimization(
        "demo-skill",
        eval_runner=lambda _s, _c, _cand, _t: {
            "pass_rate": 0.9,
            "frontmatter_valid": False,
            "regression_passed": True,
        },
    )
    with pytest.raises(PermissionError, match="frontmatter gate"):
        evo.approve_proposal(fm_fail.id)

    pr_fail = evo.propose_skill_optimization(
        "demo-skill",
        eval_runner=lambda _s, _c, _cand, _t: {
            "pass_rate": 0.1,
            "frontmatter_valid": True,
            "regression_passed": True,
        },
    )
    with pytest.raises(PermissionError, match="pass_rate gate"):
        evo.approve_proposal(pr_fail.id)

    outside_prop = storage.create_proposal(
        tier="L2",
        target_type="skill",
        target_path=str(tmp_path / "outside_skills" / "demo-skill" / "SKILL.md"),
        summary="escape skills dir",
        diff_text="",
        metrics_before={"pass_rate": 0.5},
        metrics_after={"pass_rate": 0.9, "regression_passed": True, "frontmatter_valid": True},
    )
    staging = moonlight_paths.evolution_dir / "staging" / outside_prop.id
    staging.mkdir(parents=True, exist_ok=True)
    (staging / "SKILL.md").write_text("---\nname: demo-skill\n---\n", encoding="utf-8")
    with pytest.raises(PermissionError, match="outside MOONLIGHT_HOME/skills"):
        evo.approve_proposal(outside_prop.id)


# ----------------------------------------------------------------------
# 6. Evolution L3 RSI-CLI Isolation, AST Safety, Holdout Gate & Harness-RL
# ----------------------------------------------------------------------


def test_evolution_l3_rsi_isolation_safety_and_harness_rl(
    tmp_path: Path, moonlight_paths: MoonlightPaths, storage: Storage
) -> None:
    vault = _create_tmp_vault(tmp_path)
    cfg = _make_config(tmp_path, vault)
    ensure_home_dirs(moonlight_paths)

    evo = EvolutionManager(storage, config=cfg, paths=moonlight_paths)

    # AST safety audit blocks unsafe code
    bad_audit = evo.rsi.audit_code("import os\ndef solve(p):\n    return eval('1+1')\n")
    assert bad_audit["passed"] is False
    assert bad_audit["violations"]

    good_audit = evo.rsi.audit_code("def solve(problem: dict) -> int:\n    return sum(problem.get('nums', []))\n")
    assert good_audit["passed"] is True

    # Run RSI in isolated MOONLIGHT_HOME/evolution/rsi/ (either real rsi-cli mock provider or mocked runner)
    prop = evo.run_rsi("demo_knapsack", generations=1, candidates=2, provider="mock")
    assert prop.tier == "L3"
    assert prop.status == "pending"
    proj_dir = evo.rsi.project_dir("demo_knapsack")
    assert proj_dir.is_relative_to(moonlight_paths.evolution_dir / "rsi")
    assert not proj_dir.is_relative_to(DEFAULT_RSI_CLI_ROOT)
    assert prop.metrics_after["ast_passed"] is True
    assert prop.metrics_after["require_human_approval"] is True

    # Holdout regression gate blocks candidate worse than baseline
    bad_holdout_prop = evo.run_rsi(
        "holdout_fail",
        runner_fn=lambda _d: {
            "candidate_code": "def solve(problem):\n    return 0\n",
            "initial_holdout": 0.9,
            "best_holdout": 0.4,
        },
    )
    with pytest.raises(PermissionError, match="holdout gate"):
        evo.approve_proposal(bad_holdout_prop.id)

    # Non-finite holdout_score (NaN/inf) and holdout_passed=False must be rejected
    nan_prop = evo.run_rsi(
        "nan_holdout",
        runner_fn=lambda _d: {
            "candidate_code": "def solve(problem):\n    return 1\n",
            "metrics_before": {"holdout_score": 0.2},
            "metrics_after": {"holdout_score": float("nan"), "ast_passed": True, "holdout_passed": True},
        },
    )
    with pytest.raises(PermissionError, match="Non-finite"):
        evo.approve_proposal(nan_prop.id)

    flag_false_prop = evo.run_rsi(
        "flag_false_holdout",
        runner_fn=lambda _d: {
            "candidate_code": "def solve(problem):\n    return 1\n",
            "metrics_before": {"holdout_score": 0.2},
            "metrics_after": {"holdout_score": 0.9, "ast_passed": True, "holdout_passed": False},
        },
    )
    with pytest.raises(PermissionError, match="holdout_passed"):
        evo.approve_proposal(flag_false_prop.id)

    # AST gate blocks unsafe candidate even if holdout improved
    unsafe_prop = evo.run_rsi(
        "ast_fail",
        runner_fn=lambda _d: {
            "candidate_code": "import subprocess\ndef solve(problem):\n    return 1\n",
            "initial_holdout": 0.1,
            "best_holdout": 0.9,
        },
    )
    with pytest.raises(PermissionError, match="AST safety gate"):
        evo.approve_proposal(unsafe_prop.id)

    # Approve valid RSI proposal & rollback
    clean_prop = evo.run_rsi(
        "clean_proj",
        runner_fn=lambda _d: {
            "candidate_code": "def solve(problem: dict) -> int:\n    return 42\n",
            "initial_holdout": 0.2,
            "best_holdout": 0.95,
        },
    )
    orig_solver = Path(clean_prop.target_path).read_text(encoding="utf-8")
    approved_rsi = evo.approve_proposal(clean_prop.id)
    assert approved_rsi.status == "approved"
    assert "return 42" in Path(clean_prop.target_path).read_text(encoding="utf-8")
    evo.rollback_proposal(clean_prop.id)
    assert Path(clean_prop.target_path).read_text(encoding="utf-8") == orig_solver

    # Harness-RL memory budget check refuses heavy concurrent models
    busy_mem: dict[str, Any] = {
        "active_services": ["qwen35-9b"],
        "active_local_models_gb": 7.5,
        "local_models_budget_gb": 16.0,
    }
    evo_busy = EvolutionManager(
        storage,
        config=cfg,
        paths=moonlight_paths,
        memory_checker=lambda: busy_mem,
    )
    with pytest.raises(MemoryBudgetError):
        evo_busy.run_harness_rl("rl_proj")

    # Harness-RL succeeds when memory is free, creates LoRA proposal, approves & rolls back
    free_mem: dict[str, Any] = {
        "active_services": [],
        "active_local_models_gb": 1.5,
        "local_models_budget_gb": 16.0,
    }
    evo_free = EvolutionManager(
        storage,
        config=cfg,
        paths=moonlight_paths,
        memory_checker=lambda: free_mem,
    )
    lora_prop = evo_free.run_harness_rl(
        "rl_proj",
        steps=3,
        runner_fn=lambda run_dir: {
            "adapter_path": str(run_dir / "adapters" / "final"),
            "metrics_before": {"reward": 0.4},
            "metrics_after": {"reward": 0.88},
        },
    )
    assert lora_prop.tier == "L3"
    assert lora_prop.target_type == "lora_adapter"
    evo_free.approve_proposal(lora_prop.id)
    assert evo_free.harness_rl.lora_binding_path.is_file()
    evo_free.rollback_proposal(lora_prop.id)
    assert not evo_free.harness_rl.lora_binding_path.exists()

    # Harness-RL reward regression, eval_passed=False, and outside-harness_rl adapter_path gates
    bad_reward_prop = evo_free.run_harness_rl(
        "rl_bad_reward",
        runner_fn=lambda run_dir: {
            "adapter_path": str(run_dir / "adapters" / "final"),
            "metrics_before": {"reward": 0.8},
            "metrics_after": {"reward": 0.3},
        },
    )
    with pytest.raises(PermissionError, match="reward gate"):
        evo_free.approve_proposal(bad_reward_prop.id)

    bad_eval_prop = evo_free.run_harness_rl(
        "rl_bad_eval",
        runner_fn=lambda run_dir: {
            "adapter_path": str(run_dir / "adapters" / "final"),
            "metrics_before": {"reward": 0.4},
            "metrics_after": {"reward": 0.9, "eval_passed": False},
        },
    )
    with pytest.raises(PermissionError, match="evaluation gate"):
        evo_free.approve_proposal(bad_eval_prop.id)

    outside_lora_prop = evo_free.run_harness_rl(
        "rl_outside_path",
        runner_fn=lambda _run_dir: {
            "adapter_path": str(tmp_path / "escaped_adapters" / "final"),
            "metrics_before": {"reward": 0.4},
            "metrics_after": {"reward": 0.9},
        },
    )
    with pytest.raises(PermissionError, match="must resolve inside"):
        evo_free.approve_proposal(outside_lora_prop.id)


# ----------------------------------------------------------------------
# 7. Built-in KB / Memory / Evolution Tools
# ----------------------------------------------------------------------


def test_kb_memory_evolution_tools_bundle(
    tmp_path: Path, moonlight_paths: MoonlightPaths, storage: Storage
) -> None:
    vault = _create_tmp_vault(tmp_path)
    fake_rc = tmp_path / "fake_rc_tools"
    (fake_rc / "skills" / "t-skill").mkdir(parents=True)
    (fake_rc / "skills" / "t-skill" / "SKILL.md").write_text(
        "---\nname: t-skill\ndescription: Tool test skill\n---\n\n# T-Skill\n",
        encoding="utf-8",
    )
    cfg = _make_config(tmp_path, vault, research_root=fake_rc)
    ensure_home_dirs(moonlight_paths)

    offline_client = HTTPEmbeddingClient(transport=_mock_embed_transport(online=False))
    kb = KnowledgeEngine(config=cfg, paths=moonlight_paths, embed_client=offline_client)
    mem = MemoryManager(storage, config=cfg, paths=moonlight_paths, embed_client=offline_client, kb_engine=kb)
    evo = EvolutionManager(storage, config=cfg, paths=moonlight_paths, memory_manager=mem)

    tools = build_kb_memory_tools(
        storage=storage,
        config=cfg,
        paths=moonlight_paths,
        kb_engine=kb,
        memory_manager=mem,
        evolution_manager=evo,
    )
    by_name = {spec.name: spec for spec in tools}
    expected = {
        "memory_search",
        "memory_save",
        "memory_update",
        "memory_delete",
        "kb_locate",
        "kb_search",
        "kb_read_section",
        "kb_write_note",
        "kb_append_daily",
        "evolution_reflect",
        "evolution_propose_skill_patch",
    }
    assert set(by_name.keys()) == expected

    saved = json.loads(
        by_name["memory_save"].func(title="Tool Memory", content="Verify tool bundle works")
    )["memory"]
    assert json.loads(by_name["memory_search"].func("Tool Memory"))["items"][0]["id"] == saved["id"]
    assert json.loads(by_name["memory_update"].func(saved["id"], pinned=True))["ok"] is True
    assert json.loads(by_name["kb_locate"].func("GRPO"))["candidates"]
    assert json.loads(by_name["kb_search"].func("GRPO"))["mode"] == "keyword_fallback"
    sec_out = json.loads(
        by_name["kb_read_section"].func(
            "research/06_大模型强化学习算法调研/大模型强化学习算法调研.md",
            heading="GSPO",
        )
    )
    assert "GSPO" in sec_out["content"]
    assert (
        json.loads(
            by_name["kb_write_note"].func(
                "research/22_ToolsNote/note.md",
                title="Tools Note",
                category="项目笔记",
                body="Generated via kb_write_note tool.",
            )
        )["ok"]
        is True
    )
    assert (
        json.loads(by_name["kb_append_daily"].func("Completed tool smoke test", date="2026-12-31"))[
            "ok"
        ]
        is True
    )

    sess = storage.create_session(title="Tool Reflect", cwd=str(tmp_path))
    storage.add_message(sess.id, role="user", content="以后默认运行 pytest -v")
    assert json.loads(by_name["evolution_reflect"].func(sess.id))["count"] >= 1
    assert json.loads(by_name["evolution_propose_skill_patch"].func("t-skill"))["ok"] is True
    assert json.loads(by_name["memory_delete"].func(saved["id"]))["ok"] is True

    # Verify seamless registration into ToolRegistry via build_default_registry
    from moonlight.tools.registry import build_default_registry

    registry = build_default_registry(
        storage=storage,
        config=cfg,
        paths=moonlight_paths,
        kb_engine=kb,
        memory_manager=mem,
        evolution_manager=evo,
    )
    for name in expected:
        assert name in registry


@pytest.mark.parametrize(
    "payload",
    [
        [],
        None,
        "not-a-dict",
        {"data": None},
        {"data": ["bad-row"]},
        {"data": [{"index": True, "embedding": [0.1, 0.2]}]},
        {"data": [{"index": "0", "embedding": [0.1, 0.2]}]},
        {"data": [{"index": 0, "embedding": []}]},
        {"data": [{"index": 0, "embedding": ["bad-float"]}]},
        {"data": [{"index": 0, "embedding": [True, 0.2]}]},
        {"data": [{"index": 0, "embedding": [float("nan"), 0.2]}]},
    ],
)
def test_embedding_client_malformed_http_200_falls_back_cleanly(
    tmp_path: Path, moonlight_paths: MoonlightPaths, payload: Any
) -> None:
    vault = _create_tmp_vault(tmp_path)
    cfg = _make_config(tmp_path, vault)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/embeddings"):
            return httpx.Response(200, content=json.dumps(payload).encode("utf-8"))
        return httpx.Response(200, json={"ok": True})

    client = HTTPEmbeddingClient(transport=httpx.MockTransport(handler))
    assert client.embed(["hello world"], is_query=True) is None

    kb = KnowledgeEngine(config=cfg, paths=moonlight_paths, embed_client=client)
    res = kb.search("GRPO Critic 网络")
    assert res["mode"] == "keyword_fallback"
    assert res["hits"]
