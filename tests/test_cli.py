"""Typer CLI, NDJSON -p streaming, read-only doctor, and TUI slash/mention tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from rich.console import Console
from typer.testing import CliRunner

from moonlight.cli.app import app as cli_app
from moonlight.cli.app import set_test_overrides
from moonlight.cli.client import DaemonClient
from moonlight.cli.tui import REPLState, handle_slash_command, parse_mention, parse_slash_command
from moonlight.events import EventType
from tests.test_daemon_api import _build_test_app


@pytest.fixture
def cli_env(tmp_path: Path):
    fastapi_app, paths, storage, _da_engine, _native_engine, _ = _build_test_app(tmp_path)
    set_test_overrides(fastapi_app=fastapi_app)
    try:
        yield fastapi_app, paths, storage
    finally:
        set_test_overrides(fastapi_app=None, client_factory=None)
        storage.close()


def test_doctor_cli_strictly_readonly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    nonexistent = tmp_path / "nonexistent_doctor_home"
    monkeypatch.setenv("MOONLIGHT_HOME", str(nonexistent))
    set_test_overrides(fastapi_app=None, client_factory=None)

    runner = CliRunner()
    res = runner.invoke(cli_app, ["doctor", "--json", "--no-probe-clis"])
    assert res.exit_code == 0, res.output
    data = json.loads(res.stdout)
    assert data["moonlight_home_exists"] is False
    assert not nonexistent.exists()
    assert "hardware" in data["groups"]
    assert "api_keys" in data["groups"]

    # capabilities --json & test capabilities --quick --json must also leave MOONLIGHT_HOME uncreated
    cap_res = runner.invoke(cli_app, ["capabilities", "--json"])
    assert cap_res.exit_code == 0, cap_res.output
    assert not nonexistent.exists()

    quick_res = runner.invoke(cli_app, ["test", "capabilities", "--quick", "--json"])
    assert quick_res.exit_code == 0, quick_res.output
    assert not nonexistent.exists()


def test_cli_print_stream_json_ndjson_and_json(cli_env) -> None:
    runner = CliRunner()
    res = runner.invoke(
        cli_app,
        ["-p", "Analyze moonlight", "--output-format", "stream-json", "--local"],
    )
    assert res.exit_code == 0, res.output
    lines = [ln for ln in res.stdout.splitlines() if ln.strip()]
    assert len(lines) >= 2
    valid_types = {et.value for et in EventType}
    parsed = []
    for ln in lines:
        ev = json.loads(ln)
        assert {"id", "session_id", "turn_id", "type", "timestamp", "data"} <= set(ev.keys())
        assert ev["type"] in valid_types
        parsed.append(ev)
    assert parsed[0]["type"] == "turn.started"
    assert parsed[-1]["type"] == "turn.completed"

    # --output-format json
    res_json = runner.invoke(
        cli_app,
        ["-p", "Hello JSON", "--output-format", "json", "--engine", "native", "--local"],
    )
    assert res_json.exit_code == 0, res_json.output
    payload = json.loads(res_json.stdout)
    assert payload["status"] == "completed"
    assert "Echo(native): Hello JSON" in payload["text"]

    # --output-format text
    res_text = runner.invoke(
        cli_app,
        ["-p", "Hello Text", "--output-format", "text", "--local"],
    )
    assert res_text.exit_code == 0
    assert "Echo(deepagents): Hello Text" in res_text.stdout


def test_cli_capabilities_and_tests(cli_env) -> None:
    runner = CliRunner()
    cap_res = runner.invoke(cli_app, ["capabilities", "--json", "--local"])
    assert cap_res.exit_code == 0, cap_res.output
    cap = json.loads(cap_res.stdout)
    assert len(cap["services"]) == 7
    assert any(c["name"] == "echo-cli" for c in cap["clis"])
    assert any(s["name"] == "demo-skill" for s in cap["skills"])
    assert any(st["id"] == "image_studio" for st in cap["studios"])

    q_res = runner.invoke(cli_app, ["test", "capabilities", "--quick", "--json", "--local"])
    assert q_res.exit_code == 0, q_res.output
    q_data = json.loads(q_res.stdout)
    assert q_data["status"] == "completed"
    assert len(q_data["results"]) >= 5

    s_res = runner.invoke(
        cli_app,
        ["test", "capabilities", "--target", "demo-skill", "--json", "--local"],
    )
    assert s_res.exit_code == 0, s_res.output
    s_data = json.loads(s_res.stdout)
    assert s_data["results"][0]["id"] == "demo-skill"
    assert s_data["results"][0]["ok"] is True


def test_cli_service_dispatch_models_config(cli_env, tmp_path: Path) -> None:
    runner = CliRunner()

    # Service list / start / stop
    slist = runner.invoke(cli_app, ["service", "list", "--json", "--local"])
    assert slist.exit_code == 0
    assert len(json.loads(slist.stdout)["services"]) == 7

    sstart = runner.invoke(cli_app, ["service", "start", "embedding", "--local"])
    assert sstart.exit_code == 0
    assert json.loads(sstart.stdout)["status"] == "ready"

    sstop = runner.invoke(cli_app, ["service", "stop", "embedding", "--local"])
    assert sstop.exit_code == 0
    assert json.loads(sstop.stdout)["status"] == "stopped"

    # Dispatch & tasks
    disp = runner.invoke(
        cli_app,
        ["dispatch", "echo-cli", "print(42)", "--cwd", str(tmp_path), "--json", "--local"],
    )
    assert disp.exit_code == 0, disp.output
    assert json.loads(disp.stdout)["status"] == "succeeded"

    tlist = runner.invoke(cli_app, ["tasks", "list", "--json", "--local"])
    assert tlist.exit_code == 0
    assert len(json.loads(tlist.stdout)) >= 1

    # Models & Config
    mlist = runner.invoke(cli_app, ["models", "list", "--json", "--local"])
    assert mlist.exit_code == 0
    assert "providers" in json.loads(mlist.stdout)

    mrole = runner.invoke(cli_app, ["models", "set-role", "lite", "local_qwen/qwen35-4b", "--local"])
    assert mrole.exit_code == 0
    assert json.loads(mrole.stdout)["lite"]["primary"] == "local_qwen/qwen35-4b"

    cset = runner.invoke(cli_app, ["config", "set", "runtime.default_mode", "auto"])
    assert cset.exit_code == 0
    assert json.loads(cset.stdout)["saved"] is True


def test_cli_kb_memory_and_evolve(cli_env) -> None:
    _fastapi_app, _paths, storage = cli_env
    runner = CliRunner()

    # KB
    klist = runner.invoke(cli_app, ["kb", "list", "--json", "--local"])
    assert klist.exit_code == 0
    assert len(json.loads(klist.stdout)["notes"]) >= 1

    ksearch = runner.invoke(cli_app, ["kb", "search", "GRPO", "--json", "--local"])
    assert ksearch.exit_code == 0
    assert len(json.loads(ksearch.stdout)["hits"]) >= 1

    kdaily = runner.invoke(cli_app, ["kb", "daily", "CLI daily test entry", "--local"])
    assert kdaily.exit_code == 0
    assert json.loads(kdaily.stdout)["ok"] is True

    # Memory CRUD
    madd = runner.invoke(
        cli_app,
        ["memory", "add", "CLI Rule", "Use ruff check", "--layer", "episodic", "--pin", "--local"],
    )
    assert madd.exit_code == 0, madd.output
    mid = json.loads(madd.stdout)["id"]

    mlist = runner.invoke(cli_app, ["memory", "list", "--json", "--local"])
    assert any(m["id"] == mid for m in json.loads(mlist.stdout))

    medit = runner.invoke(cli_app, ["memory", "edit", mid, "--title", "Updated Rule", "--local"])
    assert medit.exit_code == 0
    assert json.loads(medit.stdout)["title"] == "Updated Rule"

    mpin = runner.invoke(cli_app, ["memory", "pin", mid, "--unpin", "--local"])
    assert mpin.exit_code == 0
    assert json.loads(mpin.stdout)["pinned"] is False

    mdel = runner.invoke(cli_app, ["memory", "delete", mid, "--local"])
    assert mdel.exit_code == 0
    assert json.loads(mdel.stdout)["ok"] is True

    # Evolution
    sess = storage.create_session(title="CLI Evo", cwd="/tmp")
    storage.add_message(sess.id, role="user", content="Always prefer uv sync")
    refl = runner.invoke(cli_app, ["evolve", "reflect", sess.id, "--json", "--local"])
    assert refl.exit_code == 0, refl.output
    pid = json.loads(refl.stdout)["proposals"][0]["id"]

    hist = runner.invoke(cli_app, ["evolve", "history", "--json", "--local"])
    assert any(p["id"] == pid for p in json.loads(hist.stdout))

    app_res = runner.invoke(cli_app, ["evolve", "approve", pid, "--local"])
    assert app_res.exit_code == 0
    assert json.loads(app_res.stdout)["status"] == "approved"

    rb_res = runner.invoke(cli_app, ["evolve", "rollback", pid, "--local"])
    assert rb_res.exit_code == 0
    assert json.loads(rb_res.stdout)["status"] == "rolled_back"


def test_tui_slash_commands_and_cli_mentions(cli_env, tmp_path: Path) -> None:
    fastapi_app, _paths, _storage = cli_env
    with (
        DaemonClient(app=fastapi_app, inprocess=True) as client,
        (tmp_path / "repl.out").open("w", encoding="utf-8") as repl_fh,
    ):
        sess = client.create_session(title="REPL", cwd=str(tmp_path))
        state = REPLState(session_id=sess["id"], cwd=str(tmp_path))
        console = Console(file=repl_fh, force_terminal=False)

        assert parse_slash_command("/mode auto") is not None
        handled, _ = handle_slash_command("/mode auto", client=client, state=state, console=console)
        assert handled and state.mode == "auto"

        handled, _ = handle_slash_command("/engine native", client=client, state=state, console=console)
        assert handled and state.engine == "native"

        handled, _ = handle_slash_command("/model local_qwen/qwen35-9b", client=client, state=state, console=console)
        assert handled and state.model_override == "local_qwen/qwen35-9b"

        handled, skill_prompt = handle_slash_command(
            "/skill demo-skill run test",
            client=client,
            state=state,
            console=console,
        )
        assert handled and skill_prompt and "demo-skill" in skill_prompt

        handled, _ = handle_slash_command("/kb GRPO", client=client, state=state, console=console)
        assert handled

        handled, _ = handle_slash_command("/daily TUI log", client=client, state=state, console=console)
        assert handled

        handled, _ = handle_slash_command("/compact", client=client, state=state, console=console)
        assert handled

        handled, _ = handle_slash_command("/clear", client=client, state=state, console=console)
        assert handled and state.session_id != sess["id"]

        handled, _ = handle_slash_command("/quit", client=client, state=state, console=console)
        assert handled and state.should_quit is True

        # @cli mention parsing
        mention = parse_mention("@codex-cli review this PR")
        assert mention is not None
        assert mention.canonical_name == "codex"
        assert mention.readonly_hint is True
