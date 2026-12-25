"""End-to-end tests for first-run setup and persistence:
1. First-login admin setup flow, permanent lockout, and restart persistence.
2. Persistent drill ticket backend preserving writeback receipts and ticket state across restarts.
"""

from __future__ import annotations

from receipt_support import adopt_web
from starlette.testclient import TestClient

from pulla.server.app import create_app
from pulla.templates.access import Access


def _ok(res):
    assert res.is_success, f"{res.status_code}: {res.text}"
    return res.json()


def test_first_login_admin_setup_lockout_and_restart_persistence(tmp_path):
    # Brand-new instance with no --admin / PULLA_ADMINS configured.
    app1 = create_app(tmp_path, access=Access(frozenset()), environ={})
    anon = TestClient(app1)

    st = _ok(anon.get("/api/auth/setup"))
    assert st["initialized"] is False
    assert st["needs_setup"] is True
    assert "initial_password_hint" not in st

    # Reject short passwords (<8 chars).
    bad = anon.post("/api/auth/setup", json={"name": "founder", "password": "short"})
    assert bad.status_code == 400

    # First setup creates admin and returns a valid session token.
    created = anon.post("/api/auth/setup", json={"name": "founder", "password": "FounderPassword123"})
    assert created.status_code == 201, created.text
    payload = created.json()
    assert payload["actor"] == "founder"
    assert payload["is_admin"] is True
    token = payload["token"]

    # Setup endpoint is now permanently locked out (409).
    again = anon.post("/api/auth/setup", json={"name": "attacker", "password": "OtherPassword123"})
    assert again.status_code == 409

    st_after = _ok(anon.get("/api/auth/setup"))
    assert st_after["initialized"] is True
    assert st_after["needs_setup"] is False

    # Token grants admin access immediately.
    authed = TestClient(app1, headers={"Authorization": f"Bearer {token}"})
    me = _ok(authed.get("/api/me"))
    assert me["actor"] == "founder" and me["is_admin"] is True
    assert authed.get("/api/templates").is_success

    # Simulated server restart (still with empty CLI Access): persisted is_admin=1 still works!
    app2 = create_app(tmp_path, access=Access(frozenset()), environ={})
    authed2 = TestClient(app2, headers={"Authorization": f"Bearer {token}"})
    me2 = _ok(authed2.get("/api/me"))
    assert me2["actor"] == "founder" and me2["is_admin"] is True
    assert authed2.get("/api/templates").is_success
    assert TestClient(app2).post("/api/auth/setup", json={"name": "x", "password": "LongPassword1"}).status_code == 409


def test_persistent_drill_ticket_survives_server_restart(tmp_path):
    # Boot instance #1 and submit a pending writeback on INC-900.
    app1 = create_app(tmp_path, access=Access(frozenset({"admin"})), environ={})
    alice1 = TestClient(app1, headers={"X-Pulla-Actor": "alice"})
    sid = _ok(alice1.post("/api/sessions", json={}))["id"]
    card = _ok(
        alice1.post(
            "/api/work/open/preview",
            json={"session_id": sid, "kind": "issue_triage", "intent": "重启回执演练", "scope": {"ticket_id": "INC-900"}},
        )
    )
    view = adopt_web(alice1, _ok(alice1.post("/api/work/open", json={"session_id": sid, "card_id": card["id"]})))
    oid = view["order_id"]
    root = f"/api/work/issue_triage/{oid}"
    _ok(alice1.post(root + "/steps/evidence/skip", json={"reason": "演练跳过"}))
    r_sha = _ok(alice1.post(root + "/artifacts", content=b"# report\n"))["sha256"]
    _ok(
        alice1.post(
            root + "/steps/report/deliver",
            json={"data": {"summary": "核查结论已就绪"}, "files": [{"filename": "report.md", "sha256": r_sha}]},
        )
    )
    prep = _ok(
        alice1.post(
            root + "/actions/writeback/prepare",
            json={"proposal": {"comment": "跨重启持久化写回说明", "simulate_pending": True}},
        )
    )
    frozen = _ok(alice1.post(root + "/actions/writeback/submit", json={"token": prep["token"]}))
    assert frozen["status"] == "pending"

    # Simulate a full backend restart by creating a fresh app on the same data directory.
    app2 = create_app(tmp_path, access=Access(frozenset({"admin"})), environ={})
    alice2 = TestClient(app2, headers={"X-Pulla-Actor": "alice"})

    # Read-only reconcile after restart finds the durable receipt and completes the order!
    done = adopt_web(alice2, adopt_web(alice2, _ok(alice2.post(root + "/actions/writeback/reconcile", json={}))))
    assert done["goal_met"] is True
    verified = done["steps"][-1]
    assert verified["id"] == "verified" and verified["state"] == "done"
    comments = verified["evidence"]["ticket"]["comments"]
    assert any(c["body"] == "跨重启持久化写回说明" for c in comments)
