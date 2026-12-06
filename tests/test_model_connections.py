"""Provider credentials are shared, while model/session identities stay stable."""
import json

import pytest
from starlette.testclient import TestClient

from pulla.secrets import SecretBox
from pulla.settings.service import SettingsService
from pulla.server.app import create_app
from pulla.templates.access import Access


def payload(**extra):
    return {"name": "团队网关", "base_url": "https://gateway.example/anthropic", "provider": "custom", "api_key": "secret-one",
            "models": [{"model": "fast-v1", "name": "快速", "tier": "fast"}, {"model": "pro-v2", "name": "推理", "tier": "reasoning"}], **extra}


def test_v1_migration_groups_only_equal_credentials_and_preserves_choices(tmp_path):
    box = SecretBox(tmp_path)
    def old(id, key, model):
        return {"id": id, "model": model, "name": model, "api_key": key, "base_url": "https://gateway.example/", "provider": "custom"}
    box.put_json("models", {"version": 1, "enterprise": {"presets": [old("e-a", "key-a", "a"), old("e-b", "key-a", "b"), old("e-c", "key-b", "c")], "default": "e-b", "reasoning": "e-c"},
                            "personal": {"alice": {"presets": [old("p-a", "key-a", "a")], "default": "p-a"}}})
    settings = SettingsService(box, environ={})
    view = settings.models_overview("alice", False)
    assert len(view["enterprise"]["connections"]) == 2
    assert len(view["enterprise"]["connections"][0]["models"]) == 2
    assert view["enterprise"]["default"] == "e-b"
    assert settings.credential("bob").model == "b"
    assert settings.credential("alice").model == "a"
    assert settings.credential("alice", "e-c").api_key == "key-b"
    raw = box.get_json("models")
    assert raw["version"] == 2
    assert all("api_key" not in m and "base_url" not in m for m in raw["enterprise"]["presets"])
    assert "key-a" not in json.dumps(view)
    assert settings.models_overview("alice", False) == view


def test_shared_key_rotation_model_identity_and_atomic_validation(tmp_path):
    settings = SettingsService(SecretBox(tmp_path), environ={})
    store = settings.presets
    conn = store.save_connection("enterprise", "admin", payload())
    first, second = conn["models"]
    store.set_slots("enterprise", "admin", {"default": second["id"]})
    store.record_test("enterprise", "admin", first["id"], {"ok": True})
    updated = store.save_connection("enterprise", "admin", {"api_key": "secret-two", "models": conn["models"] + [{"model": "other"}]}, conn["id"])
    assert [m["id"] for m in updated["models"][:2]] == [first["id"], second["id"]]
    assert updated["models"][0]["last_test"] is None
    for m in updated["models"]:
        assert settings.credential("alice", m["id"]).api_key == "secret-two"
    assert settings.credential("alice").model == "pro-v2"
    with pytest.raises(ValueError):
        store.save_connection("enterprise", "admin", {"api_key": "bad-change", "models": [{"model": "a"}, {"model": "a"}]}, conn["id"])
    assert settings.credential("alice").api_key == "secret-two"
    store.update("enterprise", "admin", first["id"], {"api_key": "legacy-rotation"})
    assert settings.credential("alice", second["id"]).api_key == "legacy-rotation"
    store.save_connection("enterprise", "admin", {"models": [updated["models"][0]]}, conn["id"])
    assert store.layer_view("enterprise", "admin")["default"] == first["id"]
    assert settings.public_model("alice", second["id"])["fallback"]


def test_connection_api_permissions_and_session_switch(tmp_path):
    app = create_app(tmp_path, access=Access(admins=frozenset({"admin"})), include_issue_triage=False, environ={})
    admin = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    bob = TestClient(app, headers={"X-Pulla-Actor": "bob"})
    url = "/api/settings/models/enterprise/connections"
    assert alice.post(url, json=payload()).status_code == 403
    made = admin.post(url, json=payload())
    assert made.status_code == 201
    conn = made.json()
    assert "secret-one" not in made.text
    assert alice.put(f"{url}/{conn['id']}", json=payload()).status_code == 403
    personal_url = "/api/settings/models/personal/connections"
    mine = alice.post(personal_url, json=payload(api_key="private-key", name="个人网关", base_url="https://other.example")).json()
    assert bob.put(f"{personal_url}/{mine['id']}", json=payload()).status_code == 404
    assert bob.delete(f"{personal_url}/{mine['id']}").status_code == 404
    public = bob.get("/api/settings/models").json()
    assert public["personal"]["connections"] == []
    session = alice.post("/api/sessions", json={"title": "switch"}).json()
    url_session = f"/api/sessions/{session['id']}/model"
    settings = app.state.harness.settings
    for c in (conn, mine):
        for m in c["models"]:
            response = alice.put(url_session, json={"preset": m["id"]})
            assert response.status_code == 200
            assert response.json()["model"]["model"] == m["model"]
            assert settings.credential("alice", m["id"]).base_url == c["base_url"]
    choices = alice.get("/api/settings/models/choices").json()["choices"]
    assert {x.get("connection_id") for x in choices} >= {conn["id"], mine["id"]}
    assert bob.put(url_session, json={"preset": conn["models"][0]["id"]}).status_code == 404
    with app.state.harness.sessions._lock:
        app.state.harness.sessions._running[session["id"]] = object()
    assert alice.put(url_session, json={"preset": conn["models"][0]["id"]}).status_code == 400
    app.state.harness.sessions._running.pop(session["id"])
    assert alice.delete(f"{personal_url}/{mine['id']}").status_code == 200
    resolved = alice.get(f"/api/sessions/{session['id']}").json()["model"]
    assert resolved["fallback"] and resolved["model"] == "fast-v1"


def test_edit_catalog_reuses_shared_key_without_exposing_it(tmp_path, monkeypatch):
    settings = SettingsService(SecretBox(tmp_path), environ={})
    c = settings.presets.save_connection("personal", "alice", payload())
    calls = []
    def discover(base, key):
        calls.append((base, key))
        return {"models": [{"id": "new-model", "name": "New"}], "message": "ok"}
    monkeypatch.setattr("pulla.settings.presets.discover_models", discover)
    result = settings.test_preset("alice", False, {"preset_id": c["models"][0]["id"]}, discover=True)
    assert calls == [(c["base_url"], "secret-one")]
    assert "secret-one" not in json.dumps(result)
    from pulla.work.errors import Missing
    with pytest.raises(Missing):
        settings.test_preset("bob", False, {"preset_id": c["models"][0]["id"]}, discover=True)


def test_effort_reaches_pinned_sdk_and_routing_is_independent(tmp_path):
    from pulla.harness.runtime import TurnRequest
    from pulla.sdkhost.options import build_options

    settings = SettingsService(SecretBox(tmp_path / "keys"), environ={})
    config = payload(models=[{"model": "alpha", "tier": "opus", "effort": "xhigh"}, {"model": "beta"}])
    conn = settings.presets.save_connection("enterprise", "admin", config)
    req = TurnRequest(actor="admin", session_id="effort", workspace=tmp_path, config_root=tmp_path / "sdk", profile="chat", system_prompt="", text="")
    for choice, expected in [("@opus", "xhigh"), (conn["models"][1]["id"], None)]:
        credential = settings.credential("admin", choice)
        assert build_options(req, credential=credential).effort == expected
