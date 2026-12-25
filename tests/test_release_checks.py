from receipt_support import adopt
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from pulla.packs.onboarding import EXPENSE, RELEASE
from pulla.server.app import create_app


def test_onboarding_real_files_and_receipt(tmp_path, backend, monkeypatch):
    from pulla.packs.onboarding import FILES, TITLES, install_templates

    monkeypatch.delenv("PULLA_ALLOW_INSECURE_HEADER_AUTH", raising=False)
    app = create_app(tmp_path)
    client = TestClient(app)
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/api/me", headers={"X-Pulla-Actor": "admin"}).status_code == 401
    response = client.post(
        "/api/auth/setup", json={"name": "first", "password": "example-local-password"}
    )
    assert response.status_code == 201, response.text
    assert "HttpOnly" in response.headers["set-cookie"]
    setup = client.get("/api/auth/setup-status").json()
    assert setup == client.get("/api/auth/setup").json()
    assert "initial_password_hint" not in setup

    # Onboarding API exposes the clean 2-step flow (model + start real work) and dismiss.
    initial = client.get("/api/onboarding/status").json()
    assert initial == {"visible": True, "model_ok": False, "started": False}
    started = client.post("/api/onboarding", json={"op": "start"}).json()
    assert started == {"visible": True, "model_ok": False, "started": True}

    # Verify work-order file deliverables, downstream reset, and concurrent confirm locking.
    work = app.state.work
    install_templates(app.state.templates)
    rel_order = work.open("first", RELEASE, TITLES[RELEASE], {"route": "standard", "goal": "standard"}, approved_goal="standard")
    for step in ["changes", "notes", "summary"]:
        work.put("first", RELEASE, rel_order["order_id"], step, uploads={FILES[step]: (step + " document").encode()})
    rel_view = work.read("first", RELEASE, rel_order["order_id"])
    assert rel_view["goal_met"]
    step0 = rel_view["steps"][0]
    path = f"/api/work/{RELEASE}/{rel_order['order_id']}/artifacts/{step0['files'][0]['sha256']}/text"
    assert client.get(path).json()["text"] == "changes document"

    work.put("first", RELEASE, rel_order["order_id"], "changes", uploads={FILES["changes"]: b"amended source"})
    amended = work.read("first", RELEASE, rel_order["order_id"])
    assert not amended["goal_met"]
    assert amended["steps"][1]["state"] == "todo"

    exp_order = work.open("first", EXPENSE, TITLES[EXPENSE], {"route": "standard", "goal": "standard"}, approved_goal="standard")
    adopt(work, "first", work.capture("first", EXPENSE, exp_order["order_id"], "balance"))
    prepared = work.prepare_action("first", EXPENSE, exp_order["order_id"], "book", {})

    def confirm():
        try:
            work.submit_action("first", EXPENSE, exp_order["order_id"], "book", token=prepared["token"], user_confirmed=True)
            return 200
        except Exception:
            return 409

    with ThreadPoolExecutor(max_workers=2) as tp:
        assert sorted(tp.map(lambda _: confirm(), range(2))) == [200, 409]
    done_exp = adopt(work, "first", work.read("first", EXPENSE, exp_order["order_id"]))
    assert done_exp["goal_met"]
    assert "DEMO-" in json.dumps(done_exp["steps"][-1]["evidence"])
    with app.state.work.store(EXPENSE).tx(False) as db:
        assert db.execute("SELECT count(*) FROM work").fetchone()[0] == 1
    if backend == "postgres":
        assert list((tmp_path / "work" / "objects").glob("*/*"))

    assert client.post("/api/onboarding", json={"op": "dismiss"}).json() == {"visible": False}
    reopened = TestClient(create_app(tmp_path), cookies=client.cookies)
    assert reopened.get("/api/onboarding/status").json() == {"visible": False}


def test_public_connector_examples_and_encryption(tmp_path, backend):
    app = create_app(tmp_path)
    service = app.state.templates.connectors
    for path in sorted(
        (Path(__file__).resolve().parents[1] / "examples" / "connectors").glob(
            "*.connector.json"
        )
    ):
        bundle = json.loads(path.read_text())
        assert service.import_pack("admin", bundle, False)["capabilities"]
        item = service.import_pack("admin", bundle, True)
        assert service.export(item["id"])["connector"] == {"personal_credential_fields": [], "allow_insecure_http":False, "skip_tls_verify":False,
                                                          "common_source":"", **bundle["connector"]}
    box = app.state.harness.secrets
    for put, get in (
        (lambda: box.put_model(api_key="local-test-credential"), box.get_model),
        (
            lambda: box.put_mcp("user", "sync", {"api_key": "local-test-credential"}),
            lambda: box.get_mcp("user", "sync"),
        ),
        (
            lambda: box.put_json(
                "work-prod-demo", {"api_key": "local-test-credential"}
            ),
            lambda: box.get_json("work-prod-demo"),
        ),
    ):
        put()
        assert get()["api_key"] == "local-test-credential"
    assert all(
        b"local-test-credential" not in p.read_bytes() for p in box.root.rglob("*.json")
    )


def test_fifty_step_delivery_route(tmp_path, backend):
    from pulla.work.declaration import load_pack
    from pulla.work.registry import Registry
    from pulla.work.service import WorkService

    steps = [f"file_{i:02d}" for i in range(1, 51)]
    pack = load_pack(
        {
            "kind": "long_delivery",
            "title": "Release bundle",
            "goals": {"standard": "Archive all 50 files"},
            "slots": [
                {
                    "id": s,
                    "label": s,
                    "description": s,
                    "kind": "delivery",
                    "expected_files": [s + ".md"],
                }
                for s in steps
            ],
            "routes": [
                {"id": "standard", "label": "Delivery", "steps": steps, "confirm": []}
            ],
        }
    )
    work = WorkService(tmp_path / "work", Registry([pack]))
    oid = work.open(
        "user",
        pack.kind,
        "Document delivery",
        {"goal": "standard"},
        approved_goal="standard",
    )["order_id"]
    for step in steps:
        work.put("user", pack.kind, oid, step, uploads={step + ".md": step.encode()})
    order = work.read("user", pack.kind, oid)
    assert order["goal_met"] and all(s["files"] for s in order["steps"])


def test_oss_export_injects_release_metadata_and_media_anchors(tmp_path):
    import importlib.util
    import shutil
    import subprocess

    repo_root = Path(__file__).resolve().parents[1]
    export_path = repo_root / "scripts/release/export.py"
    if not export_path.is_file():
        pytest.skip("release export tooling is unavailable in this checkout")
    spec = importlib.util.spec_from_file_location("pulla_release_export", export_path)
    export_mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(export_mod)

    # 1. Without media assets: anchors cleanly removed, metadata injected across install.sh/README/QUICKSTART/LICENSE.
    tree = tmp_path / "no_assets"
    tree.mkdir()
    for rel in ("install.sh", "README.md", "README_CN.md", "LICENSE", "docs/QUICKSTART.md", "web/package.json", "pyproject.toml"):
        dest = tree / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(repo_root / rel, dest)
    export_mod.prepare_metadata(
        tree,
        "acme/pulla",
        cn_registry="registry.cn-hangzhou.aliyuncs.com/acme",
        copyright_holder="Acme Labs",
    )
    installer = (tree / "install.sh").read_text()
    assert 'DEFAULT_REPO="acme/pulla"' in installer
    assert 'DEFAULT_CN_REGISTRY="registry.cn-hangzhou.aliyuncs.com/acme"' in installer
    assert "$registry/postgres:16-alpine" in installer
    assert subprocess.run(["sh", "-n", str(tree / "install.sh")], check=False).returncode == 0
    assert (tree / "LICENSE").read_text().splitlines()[1] == "Copyright 2026 Acme Labs"
    readme_en = (tree / "README.md").read_text()
    readme_cn = (tree / "README_CN.md").read_text()
    assert "<!-- PULLA_HERO_MEDIA -->" not in readme_en and "<!-- PULLA_SCREENSHOTS -->" not in readme_en
    assert "<!-- PULLA_HERO_MEDIA -->" not in readme_cn and "<!-- PULLA_SCREENSHOTS -->" not in readme_cn
    assert "curl -fsSL https://raw.githubusercontent.com/acme/pulla/main/install.sh | sh" in readme_en
    assert "curl -fsSL https://raw.githubusercontent.com/acme/pulla/main/install.sh | MIRROR=cn sh" in readme_cn
    assert "docs/assets/demo.gif" not in readme_en and "docs/assets/demo.gif" not in readme_cn
    quickstart_out = (tree / "docs/QUICKSTART.md").read_text()
    assert "acme/pulla" in quickstart_out
    assert "registry.example.cn" not in quickstart_out
    assert "MIRROR=cn PULLA_DIR=./pulla-cn sh install.sh" in quickstart_out

    # 2. With media assets: hero media embedded above comparison table, screenshots below features.
    tree_media = tmp_path / "with_assets"
    tree_media.mkdir()
    for rel in ("install.sh", "README.md", "README_CN.md", "LICENSE", "docs/QUICKSTART.md", "web/package.json", "pyproject.toml"):
        dest = tree_media / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(repo_root / rel, dest)
    (tree_media / "docs/assets").mkdir(parents=True)
    for img in ("demo.gif", "architecture-vs-workflow.png", "work-order.png"):
        (tree_media / "docs/assets" / img).write_bytes(b"img")
    export_mod.prepare_metadata(tree_media, "acme/pulla")
    md_en = (tree_media / "README.md").read_text()
    md_cn = (tree_media / "README_CN.md").read_text()
    assert md_en.index("docs/assets/demo.gif") < md_en.index("## Why Pulla?")
    assert md_en.index("## Built for Real Teams") < md_en.index("## Screenshots") < md_en.index("docs/assets/work-order.png")
    assert md_cn.index("docs/assets/demo.gif") < md_cn.index("## 为什么不是又一个 Workflow 编排器？")
    assert md_cn.index("## 为真实企业落地的核心底座") < md_cn.index("## 界面一览") < md_cn.index("docs/assets/work-order.png")


def test_runner_dockerfile_uses_open_source_chromium_and_third_party_notices():
    repo_root = Path(__file__).resolve().parents[1]
    dockerfile = (repo_root / "docker/runner/Dockerfile").read_text()
    assert "google-chrome-stable" not in dockerfile
    assert "dl.google.com/linux/direct/google-chrome" not in dockerfile
    assert "apt-get install -y --no-install-recommends chromium" in dockerfile
    assert "/etc/chromium/policies/managed/pulla.json" in dockerfile

    launcher = (repo_root / "src/pulla/browser/worker/launch_environment.mjs").read_text()
    assert launcher.index("'/usr/bin/chromium'") < launcher.index("'/usr/bin/google-chrome-stable'")

    notices = (repo_root / "THIRD_PARTY_NOTICES.md").read_text()
    for expected in ("claude-agent-sdk", "Anthropic Commercial Terms", "Debian Chromium", "LGPL-3.0", "MPL-2.0", "puppeteer-extra-plugin-stealth"):
        assert expected in notices
    assert "THIRD_PARTY_NOTICES.md" in (repo_root / "README.md").read_text()
    assert "THIRD_PARTY_NOTICES.md" in (repo_root / "README_CN.md").read_text()


def test_windows_docker_host_paths_and_installer_support(tmp_path, monkeypatch):
    import subprocess
    import pytest
    from pulla.container.docker import ContainerError, ContainerManager, DockerConfig, _join_host_path, _normalize_host_data_dir
    from pulla.container.file_guard import _abi_masks

    assert _normalize_host_data_dir(r"C:\pulla-work\data") == "C:/pulla-work/data"
    assert _normalize_host_data_dir("D:/pulla/data/") == "D:/pulla/data"
    assert _normalize_host_data_dir("/srv/pulla/data/") == "/srv/pulla/data"
    assert _join_host_path("C:/pulla-work/data", Path("accounts/alice/sessions")) == "C:/pulla-work/data/accounts/alice/sessions"
    with pytest.raises(ContainerError):
        _normalize_host_data_dir("relative/pulla/data")

    monkeypatch.setenv("PULLA_HOST_DATA_DIR", r"C:\pulla-work\data")
    captured = []
    mgr = ContainerManager(
        tmp_path,
        config=DockerConfig(bin="docker", context=None, image="pulla-runner:latest"),
        runner=lambda cmd, **kw: (captured.append(cmd), type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})())[1],
    )
    mgr._create("alice")
    run_cmd = " ".join(captured[-1])
    assert "C:/pulla-work/data/accounts/" in run_cmd
    assert ":/pulla/sessions" in run_cmd
    assert "\\" not in run_cmd

    repo_root = Path(__file__).resolve().parents[1]
    installer = (repo_root / "install.sh").read_text()
    assert "MSYS_NO_PATHCONV=1" in installer and "cygpath -m" in installer
    assert subprocess.run(["sh", "-n", str(repo_root / "install.sh")], check=False).returncode == 0
    assert "except OSError:" in (repo_root / "docker/server-entrypoint.py").read_text()
    with pytest.raises(RuntimeError, match="wsl --update"):
        _abi_masks(0)
