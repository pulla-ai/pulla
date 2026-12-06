"""需求 6: model presets, two layers, connectivity test, session switch; keys never echo."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

pytest.importorskip("starlette")
pytest.importorskip("httpx")

from starlette.testclient import TestClient

from pulla.secrets import SecretBox
from pulla.server.app import create_app
from pulla.settings.service import SettingsService
from pulla.templates.access import Access

GOOD = "fixture-key-good-0123456789abcdef"
ENT = "fixture-key-enterprise-secret-9999"


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("content-length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        key = self.headers.get("x-api-key") or (self.headers.get("authorization") or "").replace("Bearer ", "")
        if key != GOOD:
            payload = {"error": {"type": "authentication_error", "message": f"bad key {key}"}}
            code = 401
        elif body.get("model") != "m-ok":
            payload = {"error": {"type": "not_found_error", "message": "model not found"}}
            code = 404
        else:
            assert body.get("max_tokens") == 1
            payload = {"content": [{"type": "text", "text": "p"}], "stop_reason": "max_tokens"}
            code = 200
        raw = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


@pytest.fixture()
def fake_endpoint():
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def _app(tmp_path, environ=None):
    return create_app(tmp_path, access=Access(admins=frozenset({"admin"})), include_issue_triage=False, environ=environ or {})


def test_legacy_model_json_migrates_to_enterprise_default(tmp_path):
    box = SecretBox(tmp_path / "secrets")
    box.put_model(api_key=ENT, base_url="https://ark.cn-beijing.volces.com/api/plan", model="deepseek-v4.1-flash")
    settings = SettingsService(box, environ={})
    cred = settings.credential("anyone")
    assert cred is not None and cred.model == "deepseek-v4.1-flash" and cred.auth == "auth_token"
    view = settings.models_overview("anyone", False)
    preset = view["enterprise"]["presets"][0]
    assert preset["provider"] == "ark" and preset["has_key"] and view["enterprise"]["default"] == preset["id"]
    public = json.dumps(view)
    assert ENT not in public
    assert "key_mask" not in preset
    assert "api_key" not in preset
    assert ENT[-4:] not in public
    # legacy file untouched
    assert box.get_model()["api_key"] == ENT


def test_two_layers_crud_and_resolution(tmp_path):
    app = _app(tmp_path)
    admin = TestClient(app, headers={"X-Pulla-Actor": "admin"})
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    bob = TestClient(app, headers={"X-Pulla-Actor": "bob"})

    # members cannot write the enterprise layer
    assert alice.post("/api/settings/models/enterprise/presets", json={"model": "x", "base_url": "https://a.example"}).status_code == 403
    made = admin.post(
        "/api/settings/models/enterprise/presets",
        json={"name": "企业快速", "model": "ent-fast", "base_url": "https://a.example/", "api_key": ENT, "tier": "fast"},
    )
    assert made.status_code == 201
    ent = made.json()
    assert ENT not in made.text and ent["base_url"] == "https://a.example" and ent["has_key"]
    strong = admin.post(
        "/api/settings/models/enterprise/presets",
        json={"name": "企业推理", "model": "ent-pro", "base_url": "https://a.example", "api_key": ENT, "tier": "reasoning"},
    ).json()
    assert alice.get("/api/settings/model").json()["model"] == "ent-fast"

    # personal override only affects alice
    mine = alice.post(
        "/api/settings/models/personal/presets",
        json={"name": "我的", "model": "my-model", "base_url": "https://b.example", "api_key": GOOD},
    ).json()
    assert alice.put("/api/settings/models/personal", json={"default": mine["id"]}).status_code == 200
    assert alice.get("/api/settings/model").json()["model"] == "my-model"
    assert alice.get("/api/settings/model").json()["layer"] == "personal"
    assert bob.get("/api/settings/model").json()["model"] == "ent-fast"
    # bob cannot point at alice's preset
    assert bob.put("/api/settings/models/personal", json={"default": mine["id"]}).status_code == 400

    # update without key keeps key; never echoed
    updated = alice.put(f"/api/settings/models/personal/presets/{mine['id']}", json={"model": "my-model-2", "api_key": ""}).json()
    assert updated["has_key"] and updated["model"] == "my-model-2"
    overview = alice.get("/api/settings/models").json()
    dumped = json.dumps(overview)
    assert GOOD not in dumped and ENT not in dumped
    assert "key_mask" not in dumped
    assert GOOD[-4:] not in dumped and ENT[-4:] not in dumped
    assert all("api_key" not in p for p in overview["personal"]["presets"] + overview["enterprise"]["presets"])
    assert overview["can_edit_enterprise"] is False

    # session switch: session > personal > enterprise
    session = alice.post("/api/sessions", json={"title": "t"}).json()
    assert session["model"]["model"] == "my-model-2"
    choices = alice.get("/api/settings/models/choices").json()["choices"]
    ids = {c["id"] for c in choices}
    assert {"@reasoning", "@fast", mine["id"], strong["id"]} <= ids
    switched = alice.put(f"/api/sessions/{session['id']}/model", json={"preset": "@reasoning"}).json()
    assert switched["model_preset"] == "@reasoning" and switched["model"]["model"] == "ent-pro"
    assert app.state.harness.settings.credential("alice", "@reasoning").model == "ent-pro"
    assert alice.put(f"/api/sessions/{session['id']}/model", json={"preset": "p-nothere"}).status_code == 400
    cleared = alice.put(f"/api/sessions/{session['id']}/model", json={"preset": ""}).json()
    assert cleared["model"]["model"] == "my-model-2"
    # bob cannot switch alice's session
    assert bob.put(f"/api/sessions/{session['id']}/model", json={"preset": "@fast"}).status_code == 404

    # delete personal → falls back to enterprise
    assert alice.delete(f"/api/settings/models/personal/presets/{mine['id']}").status_code == 200
    assert alice.get("/api/settings/model").json()["model"] == "ent-fast"
    assert admin.delete(f"/api/settings/models/enterprise/presets/{ent['id']}").status_code == 200
    assert admin.get("/api/settings/models").json()["enterprise"]["default"] == strong["id"]


def test_connectivity_probe_reports_without_leaking(tmp_path, fake_endpoint):
    app = _app(tmp_path)
    alice = TestClient(app, headers={"X-Pulla-Actor": "alice"})
    ok = alice.post("/api/settings/models/test", json={"base_url": fake_endpoint, "model": "m-ok", "api_key": GOOD}).json()
    assert ok["ok"] is True and isinstance(ok["latency_ms"], int)
    bad = alice.post("/api/settings/models/test", json={"base_url": fake_endpoint, "model": "m-ok", "api_key": "fixture-key-wrong-key-123456789"}).json()
    assert bad["ok"] is False and bad["status"] == 401 and "密钥" in bad["message"]
    assert "fixture-key-wrong-key-123456789" not in json.dumps(bad)
    missing = alice.post("/api/settings/models/test", json={"base_url": fake_endpoint, "model": "nope", "api_key": GOOD}).json()
    assert missing["status"] == 404
    down = alice.post("/api/settings/models/test", json={"base_url": "http://127.0.0.1:9", "model": "m", "api_key": GOOD}).json()
    assert down["ok"] is False and down["message"]
    # saved preset: test by id records last_test, key stays hidden
    mine = alice.post("/api/settings/models/personal/presets", json={"model": "m-ok", "base_url": fake_endpoint, "api_key": GOOD}).json()
    by_id = alice.post("/api/settings/models/test", json={"preset_id": mine["id"]}).json()
    assert by_id["ok"] is True
    listed = alice.get("/api/settings/models").json()["personal"]["presets"][0]
    assert listed["last_test"]["ok"] is True
    assert GOOD not in json.dumps(listed)


def test_env_sits_between_personal_and_enterprise(tmp_path):
    box = SecretBox(tmp_path / "secrets")
    settings = SettingsService(box, environ={"PULLA_API_KEY": "fixture-key-env-abcdef123456", "PULLA_MODEL": "env-model"})
    settings.presets.create("enterprise", "admin", {"model": "ent", "base_url": "https://a.example", "api_key": ENT})
    assert settings.public_model("alice")["model"] == "env-model"
    mine = settings.presets.create("personal", "alice", {"model": "mine", "base_url": "https://b.example", "api_key": GOOD})
    settings.presets.set_slots("personal", "alice", {"default": mine["id"]})
    assert settings.credential("alice").model == "mine"
    assert settings.credential("bob").model == "env-model"


def test_personal_default_can_reference_enterprise_model(tmp_path):
    settings = SettingsService(SecretBox(tmp_path / "secrets"), environ={})
    enterprise = settings.presets.create("enterprise", "admin", {"model": "shared", "base_url": "https://a.example", "api_key": ENT})
    settings.presets.set_slots("personal", "alice", {"default": enterprise["id"]})
    settings.presets.create("personal", "alice", {"model": "other", "base_url": "https://b.example", "api_key": GOOD})
    chosen = settings.resolve("alice")
    assert chosen["source"] == "personal" and chosen["scope"] == "enterprise"
    assert chosen["item"]["id"] == enterprise["id"]
    assert settings.resolve("bob")["source"] == "enterprise"
    settings.presets.set_slots("personal", "alice", {"default": None})
    assert settings.resolve("alice")["source"] == "enterprise"
    settings.presets.set_slots("personal", "alice", {"default": enterprise["id"]})
    settings.presets.delete("enterprise", "admin", enterprise["id"])
    assert settings.presets.raw_layers("alice")[1]["default"] is None
