"""Regression tests for connector capability timeout range validation."""

import pytest
from starlette.testclient import TestClient

from pulla.server.app import create_app


@pytest.fixture
def admin_client(tmp_path, backend):
    app = create_app(tmp_path, environ={"PULLA_CONNECTOR_ADMINS": "root"})
    accounts = app.state.harness.accounts
    accounts.setup_first_admin("root", "local-test-password")
    return TestClient(app, headers={"Authorization": "Bearer " + accounts.issue("root")})


def test_capability_save_rejects_timeout_outside_5_to_120(admin_client):
    r = admin_client.post("/api/connectors", json={
        "name": "超时校验测试系统", "slug": "qa_timeout_sys", "base_url": "https://example.com",
        "credential_fields": [], "personal_credential_fields": [],
    })
    assert r.status_code in (200, 201), r.text
    cid = r.json().get("id")
    assert cid

    for bad in (999, 4, 0, 3.5, 5.5, True, "abc"):
        resp = admin_client.post(f"/api/connectors/{cid}/capabilities", json={
            "name": "bad_timeout_cap", "title": "坏超时能力", "kind": "capture",
            "driver": "http_declarative", "default_output_file": "snapshot.json", "param_schema": [],
            "spec": {"endpoint": "/api/ping", "method": "GET", "timeout_seconds": bad},
            "create_only": True,
        })
        assert resp.status_code == 400, f"timeout={bad!r} expected 400, got {resp.status_code}: {resp.text}"
        assert "5" in resp.json().get("error", "") and "120" in resp.json().get("error", "")

    ok = admin_client.post(f"/api/connectors/{cid}/capabilities", json={
        "name": "good_timeout_cap", "title": "正常超时能力", "kind": "capture",
        "driver": "http_declarative", "default_output_file": "snapshot.json", "param_schema": [],
        "spec": {"endpoint": "/api/ping", "method": "GET", "timeout_seconds": 30},
        "create_only": True,
    })
    assert ok.status_code in (200, 201), ok.text
    assert ok.json()["spec"]["timeout_seconds"] == 30
