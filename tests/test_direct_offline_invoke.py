"""Tests for Qwen-Image-2.1 mflux_worker fix and direct offline service invocation (no LLM)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from moonlight.cli.app import app as cli_app
from moonlight.cli.app import set_test_overrides
from moonlight.config import MoonlightConfig, MoonlightPaths
from moonlight.daemon.app import create_app
from moonlight.services.direct_invoke import invoke_offline_service
from moonlight.services.mflux_worker import _is_qwen21_checkpoint
from moonlight.services.supervisor import ServiceSupervisor


def test_is_qwen21_checkpoint_detection(tmp_path: Path) -> None:
    ckpt21 = tmp_path / "Qwen-Image-2.1-mflux-q4"
    (ckpt21 / "processor").mkdir(parents=True)
    assert _is_qwen21_checkpoint(ckpt21) is True

    ckpt_processor_only = tmp_path / "custom_local_model"
    (ckpt_processor_only / "processor").mkdir(parents=True)
    assert _is_qwen21_checkpoint(ckpt_processor_only) is True

    ckpt_legacy = tmp_path / "qwen-image-v1"
    (ckpt_legacy / "tokenizer").mkdir(parents=True)
    assert _is_qwen21_checkpoint(ckpt_legacy) is False


@pytest.mark.asyncio
async def test_direct_invoke_all_offline_services(tmp_path: Path) -> None:
    rc_root = tmp_path / "research-cli"
    outputs_root = rc_root / "outputs"
    outputs_root.mkdir(parents=True)
    paths = MoonlightPaths.from_env(tmp_path / "moonlight_home")
    cfg = MoonlightConfig(research_cli_root=rc_root, outputs_root=outputs_root)

    sample_wav = tmp_path / "sample.wav"
    sample_wav.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt ")
    generated_png = outputs_root / "17_AI图像工作室" / "generated" / "demo.png"
    generated_png.parent.mkdir(parents=True, exist_ok=True)
    generated_png.write_bytes(b"\x89PNG\r\n\x1a\n")
    generated_wav = outputs_root / "25_语音实验室" / "demo.wav"
    generated_wav.parent.mkdir(parents=True, exist_ok=True)
    generated_wav.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt ")

    async def _fake_supervisor_http(
        method: str, url: str, body: dict[str, Any] | None, timeout: float
    ) -> tuple[int, dict[str, Any]]:
        if url.endswith("/v1/models"):
            return 200, {"data": [{"id": "Qwen3.5-9B-OptiQ-4bit"}]}
        if url.endswith("/health"):
            return 200, {"ok": True, "loaded": True}
        if url.endswith("/v1/chat/completions"):
            return 200, {
                "model": "Qwen3.5-9B-OptiQ-4bit",
                "choices": [{"message": {"content": "Apple Silicon 统一内存实现零拷贝共享。"}}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 18},
            }
        return 200, {"ok": True}

    def _mock_transport_handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path == "/generate":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "output_path": str(generated_png),
                    "width": 512,
                    "height": 512,
                    "steps": 8,
                    "seed": 42,
                    "elapsed_sec": 1.2,
                },
            )
        if path == "/transcribe":
            return httpx.Response(
                200,
                json={"ok": True, "text": "你好世界", "language": "zh", "emotion": "neutral", "elapsed_sec": 0.3},
            )
        if path == "/load":
            return httpx.Response(200, json={"ok": True, "loaded": True})
        if path == "/synthesize":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "model": "cosyvoice3",
                    "output_path": str(generated_wav),
                    "duration_sec": 2.4,
                    "elapsed_sec": 1.1,
                    "sample_rate": 24000,
                },
            )
        if path == "/v1/embeddings":
            payload = json.loads(req.content.decode("utf-8"))
            inputs = payload.get("input", [])
            data = []
            for idx, text in enumerate(inputs):
                vec = [1.0, 0.0, 0.0] if "MLX" in text else [0.1, 0.9, 0.0]
                data.append({"index": idx, "embedding": vec})
            return httpx.Response(200, json={"model": "Qwen3-Embedding-0.6B", "data": data})
        if path.endswith("/predict"):
            return httpx.Response(
                200,
                json={"model": "timesfm3-mlx", "result": {"forecast": [40.0, 42.5, 45.0, 48.0]}},
            )
        return httpx.Response(404, json={"error": f"unhandled {path}"})

    supervisor = ServiceSupervisor(cfg, paths=paths, http_requester=_fake_supervisor_http)
    # Mark services ready/attached for mocked HTTP
    for sid in ("qwen35-9b", "mflux-image", "stt", "tts", "embedding", "timeseries"):
        supervisor._entries[sid].status = "ready"
        supervisor._entries[sid].loaded = True

    async with httpx.AsyncClient(transport=httpx.MockTransport(_mock_transport_handler)) as mock_client:
        # 1. Local LLM
        llm_res = await invoke_offline_service(
            "qwen35-9b",
            instruction="解释统一内存",
            params={"max_tokens": 128},
            supervisor=supervisor,
            config=cfg,
            paths=paths,
        )
        assert llm_res.ok is True
        assert llm_res.kind == "text"
        assert "统一内存" in llm_res.output_text

        # 2. Local mflux image
        img_res = await invoke_offline_service(
            "mflux-image",
            instruction="雪地柴犬",
            params={"preset": "fast", "steps": 8},
            supervisor=supervisor,
            config=cfg,
            paths=paths,
            http_client=mock_client,
        )
        assert img_res.ok is True
        assert img_res.kind == "image"
        assert img_res.output_path == str(generated_png)

        # 3. Local STT
        stt_res = await invoke_offline_service(
            "stt",
            instruction=str(sample_wav),
            params={"language": "zh"},
            supervisor=supervisor,
            config=cfg,
            paths=paths,
            http_client=mock_client,
        )
        assert stt_res.ok is True
        assert stt_res.output_text == "你好世界"

        # 4. Local TTS
        tts_res = await invoke_offline_service(
            "tts",
            instruction="欢迎测试语音合成",
            params={"ref_audio": str(sample_wav), "ref_text": "参考文本", "model": "cosyvoice3"},
            supervisor=supervisor,
            config=cfg,
            paths=paths,
            http_client=mock_client,
        )
        assert tts_res.ok is True
        assert tts_res.kind == "audio"
        assert tts_res.output_path == str(generated_wav)

        # 5. Local Embedding ranking
        emb_res = await invoke_offline_service(
            "embedding",
            instruction="Apple MLX 训练",
            params={"documents": "今日天气晴朗\nApple MLX GRPO 强化学习"},
            supervisor=supervisor,
            config=cfg,
            paths=paths,
            http_client=mock_client,
        )
        assert emb_res.ok is True
        assert emb_res.kind == "embedding"
        matches = emb_res.data["matches"]
        assert matches[0]["text"] == "Apple MLX GRPO 强化学习"
        assert matches[0]["score"] > matches[1]["score"]

        # 6. Local Time Series
        ts_res = await invoke_offline_service(
            "timeseries",
            instruction="10, 15, 20, 25, 30, 35",
            params={"horizon": 4, "model": "timesfm3-mlx"},
            supervisor=supervisor,
            config=cfg,
            paths=paths,
            http_client=mock_client,
        )
        assert ts_res.ok is True
        assert ts_res.kind == "forecast"
        assert ts_res.data["forecast"] == [40.0, 42.5, 45.0, 48.0]


def test_daemon_direct_invoke_upload_and_cli(tmp_path: Path) -> None:
    rc_root = tmp_path / "research-cli"
    (rc_root / "outputs").mkdir(parents=True)
    paths = MoonlightPaths.from_env(tmp_path / "moonlight_home")
    cfg = MoonlightConfig(research_cli_root=rc_root, outputs_root=rc_root / "outputs")
    app = create_app(config=cfg, paths=paths, manage_lifecycle=False, start_idle_reaper=False)

    async def _fake_http(
        method: str, url: str, body: dict[str, Any] | None, timeout: float
    ) -> tuple[int, dict[str, Any]]:
        if url.endswith("/v1/models"):
            return 200, {"data": [{"id": "Qwen3.5-4B-OptiQ-4bit"}]}
        if url.endswith("/v1/chat/completions"):
            return 200, {
                "model": "Qwen3.5-4B-OptiQ-4bit",
                "choices": [{"message": {"content": "Direct offline reply OK"}}],
                "usage": {"completion_tokens": 4},
            }
        return 200, {"ok": True}

    with TestClient(app) as tc:
        sup = app.state.daemon.supervisor
        sup._http_requester = _fake_http
        sup._entries["qwen35-4b"].status = "ready"
        sup._entries["qwen35-4b"].loaded = True

        # Upload input file endpoint
        up = tc.post(
            "/api/v1/services/upload-input",
            files={"file": ("voice.wav", b"RIFF1234WAVE", "audio/wav")},
        )
        assert up.status_code == 200
        up_data = up.json()
        assert up_data["ok"] is True
        assert Path(up_data["path"]).is_file()

        # Direct invoke endpoint
        inv = tc.post(
            "/api/v1/services/qwen35-4b/invoke",
            json={"instruction": "Say hi offline", "params": {"max_tokens": 32}},
        )
        assert inv.status_code == 200
        inv_data = inv.json()
        assert inv_data["ok"] is True
        assert inv_data["output_text"] == "Direct offline reply OK"

        # Unknown service returns 404
        missing = tc.post(
            "/api/v1/services/nonexistent/invoke",
            json={"instruction": "hi"},
        )
        assert missing.status_code == 404

    # CLI `moonlight service invoke` (service mode against mocked ready service)
    set_test_overrides(fastapi_app=app)
    try:
        runner = CliRunner()
        res = runner.invoke(
            cli_app,
            ["service", "invoke", "qwen35-4b", "Say hi offline", "--mode", "service", "--json", "--local"],
        )
        assert res.exit_code == 0, res.output
        parsed = json.loads(res.output)
        assert parsed["ok"] is True
        assert parsed["output_text"] == "Direct offline reply OK"
    finally:
        set_test_overrides(fastapi_app=None, client_factory=None)


@pytest.mark.asyncio
async def test_direct_code_inference_zero_deploy_mode(tmp_path: Path) -> None:
    """Verify execution_mode='code' and 'auto' (when stopped) run zero-deploy direct code without spawning HTTP servers."""
    rc_root = tmp_path / "research-cli"
    outputs_root = rc_root / "outputs"
    outputs_root.mkdir(parents=True)
    paths = MoonlightPaths.from_env(tmp_path / "moonlight_home")
    cfg = MoonlightConfig(research_cli_root=rc_root, outputs_root=outputs_root)

    supervisor = ServiceSupervisor(cfg, paths=paths)
    # All services are stopped (NOT deployed!)
    assert supervisor.get_service("embedding").status == "stopped"
    assert supervisor.get_service("mflux-image").status == "stopped"

    calls: list[tuple[str, Path, dict[str, Any]]] = []

    async def _fake_code_runner(
        service_id: str, python_bin: Path, payload: dict[str, Any]
    ) -> dict[str, Any]:
        calls.append((service_id, python_bin, payload))
        if service_id == "embedding":
            return {
                "ok": True,
                "kind": "embedding",
                "output_text": "[0.9800] MLX local inference",
                "metrics": {"dimension": 1024, "execution_mode": "code"},
                "data": {"matches": [{"text": "MLX local inference", "score": 0.98}]},
            }
        if service_id == "mflux-image":
            out_png = outputs_root / "17_AI图像工作室" / "generated" / "code_run.png"
            out_png.parent.mkdir(parents=True, exist_ok=True)
            out_png.write_bytes(b"\x89PNG\r\n\x1a\n")
            return {
                "ok": True,
                "kind": "image",
                "output_text": "generated via direct code",
                "output_path": str(out_png),
                "metrics": {"width": 512, "height": 512, "steps": 4},
                "data": {"output_path": str(out_png)},
            }
        return {"ok": False, "kind": "error", "error": "unexpected"}

    # Auto mode on stopped service should pick direct code without starting HTTP server
    res_auto = await invoke_offline_service(
        "embedding",
        instruction="MLX",
        params={"documents": "MLX local inference"},
        execution_mode="auto",
        supervisor=supervisor,
        config=cfg,
        paths=paths,
        code_runner_fn=_fake_code_runner,
    )
    assert res_auto.ok is True
    assert res_auto.execution_mode == "code"
    assert supervisor.get_service("embedding").status == "stopped"
    assert calls[0][0] == "embedding"
    assert calls[0][1] == rc_root / ".venv" / "bin" / "python"

    # Explicit code mode on mflux-image routes to .venv-mflux without starting server
    res_code = await invoke_offline_service(
        "mflux-image",
        instruction="shiba inu in snow",
        params={"preset": "fast", "steps": 4},
        execution_mode="code",
        supervisor=supervisor,
        config=cfg,
        paths=paths,
        code_runner_fn=_fake_code_runner,
    )
    assert res_code.ok is True
    assert res_code.execution_mode == "code"
    assert res_code.kind == "image"
    assert supervisor.get_service("mflux-image").status == "stopped"
    assert calls[1][1] == rc_root / ".venv-mflux" / "bin" / "python"


def test_code_runner_has_zero_heavy_top_level_imports() -> None:
    """Verify code_runner.py can be imported cleanly in any isolated venv using stdlib only."""
    import subprocess
    import sys

    repo_root = Path(__file__).resolve().parents[1]
    script = (
        "import sys; "
        "import moonlight.services.code_runner as cr; "
        "banned = [m for m in ('fastapi', 'uvicorn', 'pydantic', 'httpx', 'psutil') if m in sys.modules]; "
        "assert not banned, f'Unexpected imports: {banned}'; "
        "print('OK')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    assert "OK" in proc.stdout


def test_discover_local_env_providers_and_inline_comments(tmp_path: Path) -> None:
    """Verify arbitrary <PREFIX>_API_KEY/_API_URL/_MODEL_NAME triplets in local .env are discovered cleanly."""
    from moonlight.config import discover_local_env_providers

    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    env_text = (
        "SEED_2_1_API_KEY=sk-seed-test-1234\n"
        "SEED_2_1_API_URL=https://ark.example.com/api/v3\n"
        "SEED_2_1_MODEL_NAME=ep-seed-21\n"
        "DEEPSEEK_V4_PRO_API_KEY=sk-ds-test-5678\n"
        "DEEPSEEK_V4_PRO_API_URL=https://ark.example.com/api/v3  # inline comment\n"
        "DEEPSEEK_V4_PRO_MODEL_NAME=ep-ds-v4\n"
        "LITE_API_KEY=sk-lite-test-9012\n"
        "LITE_API_URL=https://ark.example.com/api/v3\n"
        "LITE_MODEL_NAME=ep-lite\n"
    )
    (repo_dir / ".env").write_text(env_text, encoding="utf-8")
    paths = MoonlightPaths.from_env(tmp_path / "home")
    discovered = discover_local_env_providers(paths=paths, repo_root=repo_dir)
    assert list(discovered.keys()) == ["env_seed_2_1", "env_deepseek_v4_pro", "env_lite"]
    assert discovered["env_seed_2_1"].display_name == "Seed 2.1"
    assert discovered["env_seed_2_1"].default_model == "ep-seed-21"
    assert discovered["env_seed_2_1"].source == "local_env"
    assert discovered["env_deepseek_v4_pro"].display_name == "DeepSeek V4 Pro"
    assert discovered["env_deepseek_v4_pro"].base_url == "https://ark.example.com/api/v3"
    assert discovered["env_lite"].display_name == "Lite"


def test_media_preview_security_and_image_serving(tmp_path: Path) -> None:
    """Verify /api/v1/media/preview serves images in outputs_root and blocks non-media / secrets."""
    rc_root = tmp_path / "research-cli"
    outputs_root = rc_root / "outputs"
    outputs_root.mkdir(parents=True)
    img = outputs_root / "bamboo.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\nfake-png")
    txt = outputs_root / "secret.txt"
    txt.write_text("not media", encoding="utf-8")

    paths = MoonlightPaths.from_env(tmp_path / "moonlight_home")
    paths.home.mkdir(parents=True, exist_ok=True)
    paths.env_file.write_text("BRAIN_API_KEY=sk-secret-9999\n", encoding="utf-8")

    cfg = MoonlightConfig(research_cli_root=rc_root, outputs_root=outputs_root)
    app = create_app(config=cfg, paths=paths, manage_lifecycle=False, start_idle_reaper=False)

    with TestClient(app) as tc:
        ok_resp = tc.get("/api/v1/media/preview", params={"path": str(img)})
        assert ok_resp.status_code == 200
        assert ok_resp.headers["content-type"].startswith("image/png")

        # Non-media file inside outputs_root is blocked
        non_media = tc.get("/api/v1/media/preview", params={"path": str(txt)})
        assert non_media.status_code == 403

        # .env is strictly blocked
        env_resp = tc.get("/api/v1/media/preview", params={"path": str(paths.env_file)})
        assert env_resp.status_code == 403


def test_session_artifacts_backfill_from_backtick_and_tool_outputs(tmp_path: Path) -> None:
    """Verify GET /api/v1/sessions/{id} backfills generated images (including backtick-quoted paths) into artifacts."""
    rc_root = tmp_path / "research-cli"
    outputs_root = rc_root / "outputs"
    outputs_root.mkdir(parents=True)
    img_path = outputs_root / "dream_bamboo.jpg"
    img_path.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg-bytes")

    paths = MoonlightPaths.from_env(tmp_path / "moonlight_home")
    cfg = MoonlightConfig(research_cli_root=rc_root, outputs_root=outputs_root)
    app = create_app(config=cfg, paths=paths, manage_lifecycle=False, start_idle_reaper=False)

    with TestClient(app) as tc:
        sess_resp = tc.post("/api/v1/sessions", json={"title": "Bamboo Art", "cwd": str(tmp_path)})
        assert sess_resp.status_code == 200
        session_id = sess_resp.json()["id"]

        # Simulate an older assistant turn whose message wrapped the image path in backticks
        app.state.daemon.storage.add_message(
            session_id,
            turn_id="turn-1",
            role="assistant",
            content=f"Generated image saved to `{img_path}`.",
            tool_calls=[
                {
                    "tool_call_id": "tc-1",
                    "tool_name": "dispatch_cli",
                    "status": "completed",
                    "output": json.dumps({"path": str(img_path)}),
                }
            ],
        )

        # GET /api/v1/sessions/{id} should automatically backfill the image into artifacts[]
        detail = tc.get(f"/api/v1/sessions/{session_id}")
        assert detail.status_code == 200
        data = detail.json()
        artifacts = data["artifacts"]
        assert len(artifacts) == 1
        assert artifacts[0]["kind"] == "image"
        assert artifacts[0]["path"] == str(img_path.resolve())
        assert artifacts[0]["metadata"]["turn_id"] == "turn-1"

        # Calling GET again should be idempotent (no duplicates)
        detail2 = tc.get(f"/api/v1/sessions/{session_id}")
        assert len(detail2.json()["artifacts"]) == 1

        # Artifact content endpoint should serve the image with 200 OK
        art_id = artifacts[0]["id"]
        content_resp = tc.get(f"/api/v1/artifacts/{art_id}/content")
        assert content_resp.status_code == 200
        assert content_resp.headers["content-type"].startswith("image/jpeg")
        assert content_resp.content == b"\xff\xd8\xff\xe0fake-jpeg-bytes"
