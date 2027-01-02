"""Regression tests for template JSON import validation and 8-tag limit."""

from starlette.testclient import TestClient

from pulla.server.app import create_app


def test_broken_json_template_import_returns_400_not_500(tmp_path, backend):
    app = create_app(tmp_path, environ={})
    accounts = app.state.harness.accounts
    accounts.setup_first_admin("root", "local-test-password")
    client = TestClient(app, headers={"Authorization": "Bearer " + accounts.issue("root")})

    for bad_text in ('{"kind": "broken",,}', '{"title": }', '[1, 2', '{"a": 1, "b": undefined}'):
        resp = client.post("/api/templates/import-pack", json={"declaration": bad_text})
        assert resp.status_code == 400, f"expected 400 for {bad_text!r}, got {resp.status_code}: {resp.text}"
        assert "JSON 格式错误" in resp.json().get("error", "")

    # Also non-string raw invalid declaration type
    resp2 = client.post("/api/templates/import-pack", json={"declaration": 12345})
    assert resp2.status_code == 400


def test_template_source_format_is_preserved(tmp_path):
    app = create_app(tmp_path, environ={})
    accounts = app.state.harness.accounts
    accounts.setup_first_admin("root", "local-test-password")
    client = TestClient(app, headers={"Authorization": "Bearer " + accounts.issue("root")})
    for payload in [
        {"declaration": "{title: flow, steps: []}"},
        {"declaration": '{"title": foo, steps: []}', "format": "yaml"},
        {"declaration": "title: yaml\nsteps: []", "format": "yaml"},
        {"declaration": '{"title": "valid"}', "format": "json"},
    ]:
        response = client.post("/api/templates/import-pack", json=payload)
        assert response.status_code == 201, response.text
    bad = client.post("/api/templates/import-pack", json={"declaration": "{title: foo}", "format": "json"})
    assert bad.status_code == 400 and bad.json()["code"] == "invalid_template_json"
    broken_yaml = client.post("/api/templates/import-pack", json={"declaration": "title: [", "format": "yaml"})
    assert broken_yaml.status_code == 400 and broken_yaml.json()["code"] == "invalid_template_yaml"


def test_template_access_policy_rejects_invalid_tags_without_truncating(tmp_path, backend):
    app = create_app(tmp_path, environ={"PULLA_DESIGNERS": "root"})
    accounts = app.state.harness.accounts
    accounts.setup_first_admin("root", "local-test-password")
    client = TestClient(app, headers={"Authorization": "Bearer " + accounts.issue("root")})

    # Import a valid minimal template declaration (saves kind)
    resp = client.post("/api/templates/import-pack", json={
        "declaration": {"kind": "tag_limit_test", "title": "标签上限测试模板"},
    })
    assert resp.is_success, resp.text
    tid = resp.json().get("id")
    assert tid

    tags10 = [f"T{i}" for i in range(1, 11)]
    put = client.put(f"/api/templates/{tid}/access", json={
        "access_mode": "all", "allowed_groups": [], "allowed_actors": [], "tags": tags10,
    })
    assert put.status_code == 400 and "最多 8 个标签" in put.text
    assert client.get(f"/api/templates/{tid}/access").json()["tags"] == []
    assert client.put(f"/api/templates/{tid}/access", json={"tags": ["长" * 33]}).status_code == 400
    saved = client.put(f"/api/templates/{tid}/access", json={"tags": [*tags10[:8], " T1 "]})
    assert saved.is_success and saved.json()["tags"] == tags10[:8]

    got = client.get(f"/api/templates/{tid}/access")
    assert got.is_success and got.json()["tags"] == [f"T{i}" for i in range(1, 9)]
