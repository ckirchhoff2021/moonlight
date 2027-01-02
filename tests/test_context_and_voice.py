"""Tests for session context token metering, compaction alerts, and SenseVoice voice transcription API."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from moonlight.config import MoonlightConfig, MoonlightPaths
from moonlight.daemon.app import create_app
from moonlight.runtime.context_meter import (
    compute_session_context_stats,
    estimate_text_tokens,
    infer_context_limit,
    slice_active_context_messages,
)
from moonlight.services.direct_invoke import DirectInvokeResponse


def test_context_meter_estimation_and_compact_slicing() -> None:
    assert estimate_text_tokens("") == 0
    assert estimate_text_tokens("hello world!") >= 3
    assert estimate_text_tokens("你好世界，测试中文上下文长度估算") >= 10
    assert infer_context_limit("local_qwen/qwen35-4b") == 32_768
    assert infer_context_limit("gemini/gemini-2.5-pro") == 200_000
    assert infer_context_limit("deepseek/deepseek-chat") == 128_000

    # Long conversation hitting critical threshold for a 32K local model
    long_chunk = "测试上下文内容 " * 900  # ~4800 tokens per message
    msgs = [
        {"role": "user" if i % 2 == 0 else "assistant", "content": long_chunk}
        for i in range(6)
    ]
    stats = compute_session_context_stats(
        msgs,
        system_prompt="You are Moonlight.",
        model_id="local_qwen/qwen35-4b",
    )
    assert stats["context_limit"] == 32_768
    assert stats["status"] in {"warning", "critical"}
    assert stats["should_compact"] is True
    assert stats["compacted_times"] == 0

    # After /compact appends a [COMPACT SUMMARY] system message, older turns drop out of active context
    msgs_with_summary = [
        *msgs,
        {"role": "system", "content": "[COMPACT SUMMARY]\nConcise summary of earlier turns."},
    ]
    active, compacted_times = slice_active_context_messages(msgs_with_summary, keep_recent=2)
    assert compacted_times == 1
    assert len(active) == 3  # summary + 2 recent turns

    stats_after = compute_session_context_stats(
        msgs_with_summary,
        system_prompt="You are Moonlight.",
        model_id="local_qwen/qwen35-4b",
    )
    assert stats_after["compacted_times"] == 1
    assert stats_after["context_tokens"] < stats["context_tokens"]


def test_session_context_endpoint_and_voice_transcribe_endpoint(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    paths = MoonlightPaths.from_env(tmp_path / "moonlight_home")
    cfg = MoonlightConfig(
        research_cli_root=tmp_path / "rc",
        outputs_root=tmp_path / "outputs",
    )
    app = create_app(config=cfg, paths=paths, manage_lifecycle=False, start_idle_reaper=False)

    async def _fake_invoke(
        service_id: str,
        *,
        instruction: str = "",
        params: dict[str, Any] | None = None,
        execution_mode: str = "auto",
        **_kwargs: Any,
    ) -> DirectInvokeResponse:
        assert service_id == "stt"
        assert params and Path(params["audio_path"]).is_file()
        return DirectInvokeResponse(
            ok=True,
            service_id="stt",
            kind="text",
            execution_mode=execution_mode,
            latency_ms=145.2,
            output_text="<|zh|><|NEUTRAL|><|Speech|><|woitn|>帮我总结一下当前上下文",
            metrics={"language": "zh", "emotion": "neutral"},
            data={"language": "zh", "emotion": "neutral"},
        )

    monkeypatch.setattr(
        "moonlight.daemon.routes.services.invoke_offline_service",
        _fake_invoke,
    )

    with TestClient(app) as tc:
        # 1. Create session and verify context_stats in GET /sessions/{id} and /context
        sess = tc.post(
            "/api/v1/sessions",
            json={"title": "Ctx Test", "cwd": str(tmp_path), "model_override": "local_qwen/qwen35-4b"},
        ).json()
        sid = sess["id"]

        # Seed several messages directly in storage
        for i in range(6):
            app.state.daemon.storage.add_message(
                sid,
                role="user" if i % 2 == 0 else "assistant",
                content=("上下文长度测试文本 " * 400) + f"#{i}",
            )

        detail = tc.get(f"/api/v1/sessions/{sid}").json()
        assert "context_stats" in detail
        ctx = detail["context_stats"]
        assert ctx["context_limit"] == 32_768
        assert ctx["context_tokens"] > 1000
        assert ctx["message_count"] == 6

        ctx_direct = tc.get(f"/api/v1/sessions/{sid}/context").json()
        assert ctx_direct["context_tokens"] == ctx["context_tokens"]

        # Compact endpoint returns updated context_stats with lower active tokens
        comp = tc.post(f"/api/v1/sessions/{sid}/compact").json()
        assert comp["ok"] is True
        assert comp["compacted_count"] == 2
        assert comp["context_stats"]["compacted_times"] == 1
        assert comp["context_stats"]["context_tokens"] < ctx["context_tokens"]

        # 2. Voice transcription via SenseVoice strips <|...|> control tags cleanly
        wav_stub = b"RIFF$\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00\x80>\x00\x00\x00}\x00\x00\x02\x00\x10\x00data\x00\x00\x00\x00"
        v_resp = tc.post(
            "/api/v1/services/stt/transcribe",
            files={"audio": ("voice.wav", wav_stub, "audio/wav")},
            data={"language": "auto", "execution_mode": "auto"},
        )
        assert v_resp.status_code == 200
        v_data = v_resp.json()
        assert v_data["ok"] is True
        assert v_data["text"] == "帮我总结一下当前上下文"
        assert v_data["language"] == "zh"

        # Empty payload rejected with 400
        empty_resp = tc.post(
            "/api/v1/services/stt/transcribe",
            files={"audio": ("empty.wav", b"", "audio/wav")},
        )
        assert empty_resp.status_code == 400


def test_failed_turn_preserves_tool_logs_and_chinese_media_preview_decodes(tmp_path: Path) -> None:
    """Verify failed turns persist partial logs/tools/error into messages, and double-encoded Chinese paths preview 200."""
    import time
    import urllib.parse
    from collections.abc import AsyncIterator

    from moonlight.events import EventType, MoonlightEvent
    from moonlight.runtime.engine import AgentEngine, ApprovalDecision, TurnContext

    class _FailingEngine(AgentEngine):
        engine_id = "failing"

        async def run_turn(self, ctx: TurnContext) -> AsyncIterator[MoonlightEvent]:
            yield MoonlightEvent(
                session_id=ctx.session_id,
                turn_id=ctx.turn_id,
                type=EventType.TURN_STARTED,
                data={"engine": "failing"},
            )
            yield MoonlightEvent(
                session_id=ctx.session_id,
                turn_id=ctx.turn_id,
                type=EventType.ASSISTANT_TEXT_DELTA,
                data={"delta": "Starting video generation..."},
            )
            yield MoonlightEvent(
                session_id=ctx.session_id,
                turn_id=ctx.turn_id,
                type=EventType.TOOL_STARTED,
                data={"tool_call_id": "tc_1", "tool_name": "run_shell", "args": {"command": "media-cli drama"}},
            )
            yield MoonlightEvent(
                session_id=ctx.session_id,
                turn_id=ctx.turn_id,
                type=EventType.TOOL_OUTPUT_DELTA,
                data={"tool_call_id": "tc_1", "delta": "step 1 ok\n"},
            )
            raise RuntimeError("Upstream API timeout after 120s")

        async def resume_approval(
            self,
            ctx: TurnContext,
            approval_id: str,
            decision: ApprovalDecision,
        ) -> AsyncIterator[MoonlightEvent]:
            if False:
                yield MoonlightEvent(session_id=ctx.session_id, turn_id=ctx.turn_id, type=EventType.TURN_COMPLETED)

        async def cancel(self, session_id: str, turn_id: str) -> None:
            return None

    paths = MoonlightPaths.from_env(tmp_path / "moonlight_home")
    outputs_dir = tmp_path / "outputs"
    outputs_dir.mkdir(parents=True)
    img_path = outputs_dir / "宫崎骏风格_夏日乡村.jpg"
    img_path.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF")

    cfg = MoonlightConfig(research_cli_root=tmp_path / "rc", outputs_root=outputs_dir)
    failing = _FailingEngine()
    app = create_app(
        config=cfg,
        paths=paths,
        engines={"deepagents": failing, "native": failing},
        manage_lifecycle=False,
        start_idle_reaper=False,
    )

    with TestClient(app) as tc:
        # 1. Double-encoded Chinese image path still returns 200 OK
        encoded_once = urllib.parse.quote(str(img_path), safe="/")
        prev_resp = tc.get("/api/v1/media/preview", params={"path": encoded_once})
        assert prev_resp.status_code == 200
        assert prev_resp.headers["content-type"].startswith("image/jpeg")

        # 2. Failed turn persists partial output, tool call logs, and error banner into session messages
        sess = tc.post("/api/v1/sessions", json={"title": "Fail Log Test", "cwd": str(tmp_path)}).json()
        sid = sess["id"]
        send_resp = tc.post(
            f"/api/v1/sessions/{sid}/messages",
            json={
                "content": "Create a short video",
                "attachments": [
                    {"id": "a1", "filename": "宫崎骏风格_夏日乡村.jpg", "path": str(img_path), "mime_type": "image/jpeg"}
                ],
            },
        )
        assert send_resp.status_code == 200

        # Wait briefly for background turn to fail and persist
        detail = None
        for _ in range(30):
            detail = tc.get(f"/api/v1/sessions/{sid}").json()
            if len(detail["messages"]) >= 2:
                break
            time.sleep(0.05)

        assert detail is not None and len(detail["messages"]) == 2
        user_msg, asst_msg = detail["messages"][0], detail["messages"][1]
        assert "[Attachments]" in user_msg["content"]
        assert "宫崎骏风格_夏日乡村.jpg" in user_msg["content"]
        assert "Starting video generation..." in asst_msg["content"]
        assert "Upstream API timeout after 120s" in asst_msg["content"]
        assert len(asst_msg["tool_calls"]) == 1
        assert asst_msg["tool_calls"][0]["status"] == "failed"
        assert "step 1 ok" in asst_msg["tool_calls"][0]["output"]

