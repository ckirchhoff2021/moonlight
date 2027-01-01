"""M0 Foundation tests: config, .env whitelist & redaction, SQLite storage, EventBus, and doctor."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from moonlight.capabilities.doctor import (
    CHECKPOINT_NAMES,
    EXTERNAL_CLI_SPECS,
    VENV_SPECS,
    format_doctor_report,
    run_doctor,
)
from moonlight.config import (
    DEFAULT_RESEARCH_CLI_ROOT,
    KBMountConfig,
    MoonlightConfig,
    MoonlightPaths,
    ensure_home_dirs,
    load_config,
    mask_secret_preview,
    redact_secrets,
    resolve_env_map,
    save_config,
    set_env_secret,
)
from moonlight.events import EventBus, EventType, MoonlightEvent
from moonlight.storage import Storage


def test_isolation_guard_blocks_writes_to_protected_paths() -> None:
    real_home_file = Path("~/.moonlight/should_not_exist.txt").expanduser()
    with pytest.raises(PermissionError, match="Test isolation blocked"):
        real_home_file.write_text("oops", encoding="utf-8")

    real_research_file = DEFAULT_RESEARCH_CLI_ROOT / "should_not_exist.txt"
    with pytest.raises(PermissionError, match="Test isolation blocked"):
        real_research_file.write_text("oops", encoding="utf-8")


def test_load_config_readonly_never_creates_moonlight_home(tmp_path: Path) -> None:
    ro_home = tmp_path / "never_created_home"
    paths = MoonlightPaths.from_env(ro_home)
    assert not ro_home.exists()

    cfg = load_config(paths=paths, readonly=True)
    assert isinstance(cfg, MoonlightConfig)
    assert not ro_home.exists()
    assert not paths.config_toml.exists()
    assert not paths.env_file.exists()


def test_ensure_home_dirs_and_permissions(moonlight_paths: MoonlightPaths) -> None:
    assert not moonlight_paths.home.exists()
    ensure_home_dirs(moonlight_paths)
    assert moonlight_paths.home.is_dir()
    assert stat.S_IMODE(moonlight_paths.home.stat().st_mode) == 0o700
    for sub in (
        moonlight_paths.memory_dir,
        moonlight_paths.kb_index_dir,
        moonlight_paths.evolution_dir,
        moonlight_paths.skills_dir,
        moonlight_paths.logs_dir,
        moonlight_paths.attachments_dir,
        moonlight_paths.voices_dir,
    ):
        assert sub.is_dir()


def test_env_whitelist_fallback_and_precedence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    moonlight_paths: MoonlightPaths,
) -> None:
    fake_research = tmp_path / "fake_research"
    fake_research.mkdir()
    (fake_research / ".env").write_text(
        "BRAIN_API_KEY=sk-research-secret-1111\n"
        "OPENAI_API_KEY=sk-research-openai-2222\n"
        "NON_WHITELISTED_SECRET=super-private-nonwhitelist\n"
        "RANDOM_DEBUG_FLAG=1\n",
        encoding="utf-8",
    )

    fake_repo = tmp_path / "fake_repo"
    fake_repo.mkdir()
    (fake_repo / ".env").write_text(
        "OPENAI_API_KEY=sk-repo-openai-3333\n",
        encoding="utf-8",
    )

    # Clear process env keys that might exist in host environment
    for key in ("BRAIN_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "NON_WHITELISTED_SECRET"):
        monkeypatch.delenv(key, raising=False)

    set_env_secret("OPENAI_API_KEY", "sk-moonlight-openai-4444", paths=moonlight_paths)
    assert stat.S_IMODE(moonlight_paths.env_file.stat().st_mode) == 0o600

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-process-5555")

    values, sources = resolve_env_map(
        paths=moonlight_paths,
        research_cli_root=fake_research,
        repo_root=fake_repo,
    )

    # Whitelisted key inherited from research-cli/.env
    assert values["BRAIN_API_KEY"] == "sk-research-secret-1111"
    assert sources["BRAIN_API_KEY"] == "research_env"

    # Non-whitelisted keys in research-cli/.env MUST NOT be inherited
    assert "NON_WHITELISTED_SECRET" not in values
    assert "RANDOM_DEBUG_FLAG" not in values

    # MOONLIGHT_HOME/.env overrides repo/.env and research-cli/.env
    assert values["OPENAI_API_KEY"] == "sk-moonlight-openai-4444"
    assert sources["OPENAI_API_KEY"] == "moonlight_env"

    # Process env has highest precedence
    assert values["ANTHROPIC_API_KEY"] == "sk-ant-process-5555"
    assert sources["ANTHROPIC_API_KEY"] == "process_env"


def test_set_env_secret_validation_and_update(moonlight_paths: MoonlightPaths) -> None:
    set_env_secret("DEEPSEEK_API_KEY", "sk-first-123456", paths=moonlight_paths)
    set_env_secret("DEEPSEEK_API_KEY", "sk-second-789012", paths=moonlight_paths)
    vals, _ = resolve_env_map(paths=moonlight_paths)
    assert vals["DEEPSEEK_API_KEY"] == "sk-second-789012"

    with pytest.raises(ValueError):
        set_env_secret("INVALID-KEY", "val", paths=moonlight_paths)
    with pytest.raises(ValueError):
        set_env_secret("VALID_KEY", "line1\nline2", paths=moonlight_paths)


def test_save_and_load_config_strips_secrets(tmp_path: Path, moonlight_paths: MoonlightPaths) -> None:
    fake_research = tmp_path / "custom_research"
    cfg = MoonlightConfig(research_cli_root=fake_research)
    cfg.daemon.port = 4899
    cfg.runtime.default_engine = "native"
    saved_path = save_config(cfg, paths=moonlight_paths)
    toml_text = saved_path.read_text(encoding="utf-8")

    assert "4899" in toml_text
    assert "api_key =" not in toml_text
    assert "secret =" not in toml_text

    reloaded = load_config(paths=moonlight_paths, readonly=True)
    assert reloaded.daemon.port == 4899
    assert reloaded.runtime.default_engine == "native"
    assert reloaded.research_cli_root == fake_research
    assert reloaded.outputs_root == fake_research / "outputs"


def test_redact_secrets_and_mask_preview() -> None:
    raw = (
        "Using sk-proj-abc123456789 and AIzaSyD1234567890abcdef and "
        'Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig and OPENAI_API_KEY="mysecret999"'
    )
    redacted = redact_secrets(raw, ["custom-secret-value"])
    assert "sk-proj-abc123456789" not in redacted
    assert "AIzaSyD1234567890abcdef" not in redacted
    assert "eyJhbGciOiJIUzI1NiJ9" not in redacted
    assert "mysecret999" not in redacted
    assert "***REDACTED***" in redacted

    assert mask_secret_preview("sk-1234567890abcd") == "sk-****abcd"
    assert mask_secret_preview("short") == "****"
    assert mask_secret_preview("") == ""


def test_storage_all_9_tables_redaction_and_reconciliation(
    tmp_path: Path,
    moonlight_paths: MoonlightPaths,
) -> None:
    secret_val = "very-secret-token-xyz123"
    escaped_secret = 'sec"ret\\slash-token-999'
    ensure_home_dirs(moonlight_paths)
    db = Storage(
        moonlight_paths.db_path,
        secret_values_provider=lambda: [secret_val, escaped_secret],
    )
    try:
        # 1. Sessions
        sess = db.create_session(
            title=f"Debug {secret_val}",
            cwd=str(tmp_path),
            engine="deepagents",
            mode="accept-edits",
        )
        assert secret_val not in sess.title
        assert "***REDACTED***" in sess.title
        assert db.get_session(sess.id) is not None
        assert len(db.list_sessions()) == 1

        updated = db.update_session(sess.id, pinned=True, mode="auto")
        assert updated is not None and updated.pinned is True and updated.mode == "auto"

        # 2. Messages
        msg = db.add_message(
            sess.id,
            role="assistant",
            content=f"Key is {secret_val} and sk-1234567890abcdef",
            thinking="Thinking with Bearer abcdefghij12345",
            tool_calls=[{"name": "run_shell", "args": {"cmd": f"export KEY={secret_val}"}}],
        )
        assert secret_val not in msg.content
        assert "sk-1234567890abcdef" not in msg.content
        assert "abcdefghij12345" not in msg.thinking
        assert secret_val not in json.dumps(msg.tool_calls)
        assert db.update_message_feedback(msg.id, 1)
        fetched_msg = db.get_message(msg.id)
        assert fetched_msg is not None and fetched_msg.feedback == 1

        # 3. Events (including JSON-escaped quotes/backslashes)
        ev = db.append_event(
            sess.id,
            event_type=EventType.ASSISTANT_TEXT_DELTA.value,
            payload={"delta": f"leaked {secret_val}", "escaped": f"nested {escaped_secret}"},
            turn_id="t1",
        )
        assert secret_val not in json.dumps(ev.payload)
        assert escaped_secret not in json.dumps(ev.payload)
        assert "***REDACTED***" in ev.payload["escaped"]
        assert len(db.list_events(sess.id)) == 1

        # 4. Approvals (including JSON-escaped quotes/backslashes in args)
        appr = db.create_approval(
            sess.id,
            tool_name="run_shell",
            args={
                "cmd": "curl -H 'Authorization: Bearer mytoken1234567'",
                "token": escaped_secret,
                escaped_secret: "key-also-redacted",
            },
            command_preview=f"echo {secret_val}",
        )
        assert "mytoken1234567" not in json.dumps(appr.args)
        assert escaped_secret not in json.dumps(appr.args)
        assert appr.args["token"] == "***REDACTED***"
        assert "***REDACTED***" in appr.args
        assert secret_val not in appr.command_preview

        # 5. Tasks
        task = db.create_task(
            session_id=sess.id,
            cli_name="codex",
            command=["codex", "exec", secret_val],
            cwd=str(tmp_path),
            status="running",
        )
        assert secret_val not in json.dumps(task.command)
        task_upd = db.update_task(task.id, summary=f"Result {secret_val}")
        assert task_upd is not None and secret_val not in task_upd.summary

        # 6. Artifacts
        art = db.create_artifact(
            session_id=sess.id,
            task_id=task.id,
            kind="image",
            path=str(tmp_path / "out.png"),
            mime_type="image/png",
            title=f"Preview {secret_val}",
        )
        assert secret_val not in art.title
        assert len(db.list_artifacts(session_id=sess.id)) == 1

        # 7. Memories
        mem = db.create_memory(
            title=f"Pref {secret_val}",
            content=f"Remember {secret_val}",
            layer="episodic",
            pinned=True,
        )
        assert secret_val not in mem.title and secret_val not in mem.content
        db.increment_memory_hit(mem.id)
        assert db.get_memory(mem.id).hit_count == 1  # type: ignore[union-attr]
        assert len(db.list_memories(query="Pref")) == 1
        assert db.delete_memory(mem.id) is True

        # 8. Traces
        trace = db.create_trace(
            session_id=sess.id,
            turn_id="t1",
            skill_name="local-image-generator",
            engine="deepagents",
            errors=[f"Failed with {secret_val}"],
            step_count=3,
            duration_ms=420,
        )
        assert secret_val not in json.dumps(trace.errors)
        assert db.get_trace(trace.id) is not None
        assert db.update_trace_feedback(trace.id, -1)

        # 9. Evolution Proposals
        prop = db.create_proposal(
            tier="L2",
            target_type="skill",
            target_path="skills/demo/SKILL.md",
            summary=f"Patch {secret_val}",
            diff_text=f"+ use {secret_val}",
        )
        assert secret_val not in prop.summary and secret_val not in prop.diff_text
        resolved_prop = db.resolve_proposal(prop.id, status="approved", snapshot_path="/tmp/snap")
        assert resolved_prop is not None and resolved_prop.status == "approved"

        # Crash reconciliation marks running/queued tasks failed and pending approvals deny
        reconciled = db.reconcile_stale_state()
        assert reconciled["tasks_reconciled"] == 1
        assert reconciled["approvals_reconciled"] == 1
        assert db.get_task(task.id).status == "failed"  # type: ignore[union-attr]
        assert db.get_approval(appr.id).status == "deny"  # type: ignore[union-attr]

        # Raw SQLite file bytes should not contain any plaintext secret
        raw_db_bytes = moonlight_paths.db_path.read_bytes()
        assert secret_val.encode("utf-8") not in raw_db_bytes
        assert escaped_secret.encode("utf-8") not in raw_db_bytes
        assert escaped_secret.replace("\\", "\\\\").replace('"', '\\"').encode("utf-8") not in raw_db_bytes
    finally:
        db.close()


def test_event_bus_and_envelope() -> None:
    async def _run() -> None:
        bus = EventBus()
        seen_sync: list[MoonlightEvent] = []
        bus.add_listener(seen_sync.append)

        async with bus.subscribe("session:s1") as q:
            ev1 = MoonlightEvent(
                session_id="s1",
                turn_id="t1",
                type=EventType.TURN_STARTED,
                data={"mode": "accept-edits"},
            )
            ev2 = MoonlightEvent(
                session_id="s2",
                turn_id="t2",
                type=EventType.ASSISTANT_TEXT_DELTA,
                data={"delta": "hello"},
            )
            await bus.publish(ev1)
            await bus.publish(ev2)

            got = await asyncio.wait_for(q.get(), timeout=1.0)
            assert got.id == ev1.id
            assert q.empty()  # s2 event was not delivered to session:s1
            assert len(seen_sync) == 2

            parsed = json.loads(ev1.to_ndjson())
            assert parsed["type"] == "turn.started"
            assert parsed["session_id"] == "s1"

    asyncio.run(_run())
    assert len(EventType) == 18


def test_doctor_all_7_groups_readonly_and_masked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ro_home = tmp_path / "doctor_ro_home"
    paths = MoonlightPaths.from_env(ro_home)

    # Build a synthetic research-cli, rsi-cli, and Obsidian vault in tmp_path
    fake_research = tmp_path / "research_cli"
    for venv_name, _purpose, pkgs in VENV_SPECS:
        py = fake_research / venv_name / "bin" / "python"
        py.parent.mkdir(parents=True, exist_ok=True)
        py.write_text("#!/bin/sh\n", encoding="utf-8")
        site = fake_research / venv_name / "lib" / "python3.12" / "site-packages"
        site.mkdir(parents=True, exist_ok=True)
        for pkg in pkgs:
            (site / pkg).mkdir(parents=True, exist_ok=True)

    for ckpt in CHECKPOINT_NAMES:
        (fake_research / "checkpoints" / ckpt).mkdir(parents=True, exist_ok=True)

    skill_opt = fake_research / "skills" / "skill-optimizer"
    skill_opt.mkdir(parents=True, exist_ok=True)
    (skill_opt / "SKILL.md").write_text("---\nname: skill-optimizer\n---\n", encoding="utf-8")
    (fake_research / "harness_rl").mkdir(parents=True, exist_ok=True)

    fake_rsi = tmp_path / "rsi_cli"
    (fake_rsi / "src").mkdir(parents=True, exist_ok=True)

    fake_vault = tmp_path / "obsidian_vault"
    (fake_vault / "research").mkdir(parents=True, exist_ok=True)
    (fake_vault / "research" / "索引.md").write_text("# Index\n", encoding="utf-8")
    (fake_vault / "templates").mkdir(parents=True, exist_ok=True)
    (fake_vault / "templates" / "日记模板.md").write_text("# Daily\n", encoding="utf-8")
    (fake_vault / "daily").mkdir(parents=True, exist_ok=True)

    secret_api_key = "sk-doctor-super-secret-value-9999"
    monkeypatch.setenv("OPENAI_API_KEY", secret_api_key)
    monkeypatch.setenv("RESEARCH_CLI_ROOT", str(fake_research))
    monkeypatch.setenv("RSI_CLI_ROOT", str(fake_rsi))
    monkeypatch.setenv("OBSIDIAN_VAULT_ROOT", str(fake_vault))

    # Fake external CLIs in tmp_path/bin and prepend to PATH
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    for name, _aliases, _cands, _vargs in EXTERNAL_CLI_SPECS:
        exe = fake_bin / name
        exe.write_text("#!/bin/sh\necho '" + name + " 1.0.0'\n", encoding="utf-8")
        os.chmod(exe, 0o755)
    monkeypatch.setenv("PATH", str(fake_bin))

    report = run_doctor(paths=paths, probe_clis=True, cli_timeout_sec=2.0)

    # Strictly read-only guarantee
    assert not ro_home.exists()
    assert report.moonlight_home_exists is False
    assert set(report.groups.keys()) == {
        "hardware",
        "research_cli_venvs",
        "checkpoints",
        "external_clis",
        "obsidian_vault",
        "evolution_bases",
        "api_keys",
    }

    assert report.groups["research_cli_venvs"].status == "ok"
    assert report.groups["checkpoints"].status == "ok"
    assert report.groups["external_clis"].status == "ok"
    assert report.groups["obsidian_vault"].status == "ok"
    assert report.groups["evolution_bases"].status == "ok"

    # Secret must NEVER appear unmasked in JSON or formatted Rich output
    report_json = report.model_dump_json()
    formatted = format_doctor_report(report)
    assert secret_api_key not in report_json
    assert secret_api_key not in formatted
    assert "sk-****9999" in report_json
    assert "sk-****9999" in formatted


def test_doctor_missing_configured_obsidian_mount_reports_warn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ro_home = tmp_path / "doctor_missing_kb_home"
    paths = MoonlightPaths.from_env(ro_home)
    missing_vault = tmp_path / "does_not_exist_vault"
    monkeypatch.delenv("OBSIDIAN_VAULT_ROOT", raising=False)

    cfg = MoonlightConfig(
        kb_mounts=[
            KBMountConfig(
                name="custom-missing",
                path=str(missing_vault),
                vault_id="missing123",
                is_default=True,
            )
        ]
    )

    report = run_doctor(paths=paths, config=cfg, probe_clis=False)
    kb_group = report.groups["obsidian_vault"]
    assert kb_group.status == "warn"
    root_item = next(i for i in kb_group.items if i.id == "kb_vault_root")
    assert root_item.status == "warn"
    assert root_item.path == str(missing_vault)
    assert "missing vault directory" in root_item.message
    assert not ro_home.exists()


def test_python_m_moonlight_doctor_json_cli(tmp_path: Path) -> None:
    ro_home = tmp_path / "cli_ro_home"
    env = dict(os.environ)
    env["MOONLIGHT_HOME"] = str(ro_home)

    proc = subprocess.run(
        [sys.executable, "-m", "moonlight", "doctor", "--json", "--no-probe-clis"],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["moonlight_home"] == str(ro_home.resolve())
    assert payload["moonlight_home_exists"] is False
    assert not ro_home.exists()
    assert set(payload["groups"].keys()) == {
        "hardware",
        "research_cli_venvs",
        "checkpoints",
        "external_clis",
        "obsidian_vault",
        "evolution_bases",
        "api_keys",
    }
