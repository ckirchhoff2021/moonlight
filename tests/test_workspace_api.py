"""Unit & integration tests for Workspace folder browser, file tree explorer, and safe file preview APIs."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from moonlight.config import MoonlightConfig, MoonlightPaths
from moonlight.daemon.app import create_app


def _make_app(tmp_path: Path) -> TestClient:
    rc_root = tmp_path / "research-cli"
    (rc_root / "outputs").mkdir(parents=True)
    paths = MoonlightPaths.from_env(tmp_path / "moonlight_home")
    cfg = MoonlightConfig(research_cli_root=rc_root, outputs_root=rc_root / "outputs")
    app = create_app(config=cfg, paths=paths, manage_lifecycle=False, start_idle_reaper=False)
    return TestClient(app)


def test_workspace_browse_tree_search_and_preview(tmp_path: Path) -> None:
    proj = tmp_path / "demo_project"
    (proj / ".git").mkdir(parents=True)
    (proj / "src").mkdir()
    (proj / "node_modules" / "pkg").mkdir(parents=True)
    (proj / "assets").mkdir()

    (proj / "README.md").write_text("# Demo Project\n\nHello workspace!", encoding="utf-8")
    (proj / "src" / "main.py").write_text("def hello():\n    return 'world'\n", encoding="utf-8")
    (proj / "node_modules" / "pkg" / "index.js").write_text("module.exports = 1;\n", encoding="utf-8")
    (proj / "assets" / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\nfake-png-bytes")
    (proj / "assets" / "data.bin").write_bytes(b"\x00\x01\x02\x03binary")
    (proj / ".env").write_text("API_KEY=sk-top-secret\n", encoding="utf-8")

    with _make_app(tmp_path) as tc:
        # 1. Browse parent directory -> sees demo_project marked as git repo
        browse = tc.get("/api/v1/workspace/browse", params={"path": str(tmp_path)})
        assert browse.status_code == 200
        bdata = browse.json()
        assert bdata["path"] == str(tmp_path.resolve())
        dirs = {d["name"]: d for d in bdata["directories"]}
        assert "demo_project" in dirs
        assert dirs["demo_project"]["is_git_repo"] is True

        # 2. Root tree listing hides .git, node_modules, .env by default
        tree = tc.get("/api/v1/workspace/tree", params={"cwd": str(proj)})
        assert tree.status_code == 200
        tdata = tree.json()
        names = [e["name"] for e in tdata["entries"]]
        assert "src" in names
        assert "assets" in names
        assert "README.md" in names
        assert ".git" not in names
        assert "node_modules" not in names
        assert ".env" not in names

        # Hidden toggle shows ignored folders/files
        tree_hidden = tc.get(
            "/api/v1/workspace/tree", params={"cwd": str(proj), "show_hidden": "true"}
        )
        assert tree_hidden.status_code == 200
        hnames = [e["name"] for e in tree_hidden.json()["entries"]]
        assert "node_modules" in hnames
        assert ".env" in hnames

        # 3. Subdirectory listing
        sub = tc.get("/api/v1/workspace/tree", params={"cwd": str(proj), "rel_path": "src"})
        assert sub.status_code == 200
        assert [e["rel_path"] for e in sub.json()["entries"]] == ["src/main.py"]

        # 4. Recursive filename query search
        search = tc.get("/api/v1/workspace/tree", params={"cwd": str(proj), "query": "main.py"})
        assert search.status_code == 200
        assert [e["rel_path"] for e in search.json()["entries"]] == ["src/main.py"]

        # 5. Code file preview
        py_prev = tc.get(
            "/api/v1/workspace/file", params={"cwd": str(proj), "rel_path": "src/main.py"}
        )
        assert py_prev.status_code == 200
        py_data = py_prev.json()
        assert py_data["kind"] == "code"
        assert py_data["language"] == "python"
        assert py_data["line_count"] == 2
        assert "def hello" in py_data["content"]

        # 6. Markdown file preview
        md_prev = tc.get(
            "/api/v1/workspace/file", params={"cwd": str(proj), "rel_path": "README.md"}
        )
        assert md_prev.status_code == 200
        assert md_prev.json()["kind"] == "markdown"

        # 7. Image preview & raw serving
        img_prev = tc.get(
            "/api/v1/workspace/file", params={"cwd": str(proj), "rel_path": "assets/logo.png"}
        )
        assert img_prev.status_code == 200
        img_data = img_prev.json()
        assert img_data["kind"] == "image"
        assert img_data["preview_url"]
        raw_img = tc.get(img_data["preview_url"])
        assert raw_img.status_code == 200
        assert raw_img.headers["content-type"].startswith("image/png")

        # 8. Binary file detection
        bin_prev = tc.get(
            "/api/v1/workspace/file", params={"cwd": str(proj), "rel_path": "assets/data.bin"}
        )
        assert bin_prev.status_code == 200
        assert bin_prev.json()["kind"] == "binary"
        assert bin_prev.json()["content"] is None

        # 9. Security: .env preview blocked, path traversal blocked, raw non-media blocked
        env_prev = tc.get("/api/v1/workspace/file", params={"cwd": str(proj), "rel_path": ".env"})
        assert env_prev.status_code == 403

        escape = tc.get(
            "/api/v1/workspace/file", params={"cwd": str(proj), "rel_path": "../secret.txt"}
        )
        assert escape.status_code == 403

        raw_code = tc.get(
            "/api/v1/workspace/raw", params={"cwd": str(proj), "rel_path": "src/main.py"}
        )
        assert raw_code.status_code == 403

        # 10. Codex standard: session workspace cwd is locked once created
        sess = tc.post("/api/v1/sessions", json={"title": "Test", "cwd": str(tmp_path)}).json()
        assert sess["cwd"] == str(tmp_path.resolve())

        locked_resp = tc.patch(f"/api/v1/sessions/{sess['id']}", json={"cwd": str(proj)})
        assert locked_resp.status_code == 400
        assert "locked" in locked_resp.json()["detail"].lower()

        # Idempotent PATCH with identical cwd + other field updates still succeed
        same_resp = tc.patch(
            f"/api/v1/sessions/{sess['id']}",
            json={"title": "Renamed", "cwd": str(tmp_path)},
        )
        assert same_resp.status_code == 200
        assert same_resp.json()["title"] == "Renamed"
        assert same_resp.json()["cwd"] == str(tmp_path.resolve())
