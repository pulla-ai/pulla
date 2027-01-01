"""Exercise public MCP and ordinary Web identities against the same application."""

import base64
import hashlib
import json
import secrets
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from connector_endpoint import external as external
from starlette.testclient import TestClient

from pulla.server.app import create_app
from pulla.work.declaration import load_pack
from pulla.work.handlers import HandlerRegistry
from pulla.work.pack import ActionResult
from pulla.work.registry import Registry


BODY = {
    "kind": "document_release",
    "title": "文件发布",
    "visibility": "enterprise_archive",
    "goals": {"standard": "归档资料"},
    "slots": [
        {
            "id": "file",
            "label": "资料",
            "kind": "delivery",
            "description": "提交资料",
            "expected_files": ["brief.md"],
        },
        {
            "id": "record",
            "label": "登记资料",
            "kind": "action",
            "handler": "record",
            "description": "登记资料",
            "expected_files": ["receipt.json"],
        },
    ],
    "routes": [
        {
            "id": "standard",
            "label": "交付",
            "steps": ["file", "record"],
            "confirm": ["file"],
        }
    ],
}


class RegistryAction:
    def __init__(self):
        self.receipts = []
        self.delayed = False

    def prepare(self, doc, proposal):
        return {"after": proposal, "summary": "登记资料"}

    def execute(self, doc, prepared, request):
        self.receipts.append(request)
        if self.delayed:
            return ActionResult("pending", request)
        return ActionResult("received", request, {"receipt": request})

    def reconcile(self, doc, request):
        return ActionResult("done", request, {"receipt": request})


def bearer(token):
    return {"Authorization": "Bearer " + token}


class Site:
    def __init__(self, root, *, strict=False):
        self.effect = RegistryAction()
        handlers = HandlerRegistry().register_action("record", self.effect)
        self.app = create_app(
            root,
            handlers=handlers,
            registry=Registry([load_pack(BODY, handlers=handlers)]),
            include_issue_triage=False,
            environ={"PULLA_MCP_PUBLIC_URL": "https://office.example", **({"PULLA_MCP_STRICT_CARD_PAIRING": "1"} if strict else {})},
        )
        self.web = TestClient(self.app)
        self.accounts = self.app.state.harness.accounts
        self.sessions = {
            "owner": self.web.post(
                "/api/auth/setup",
                json={"name": "owner", "password": "temporary-password"},
            ).json()["token"]
        }
        for actor in ["editor", "staff", "peer"]:
            self.accounts.set_password(actor, "temporary-password")
            self.sessions[actor] = self.accounts.issue(actor)
        self.accounts.update_member(
            "editor", {"roles": ["template_admin", "skill_admin", "connector_admin"]}
        )
        self.web.cookies.clear()

    def create(self, actor, **kw):
        res = self.web.post(
            "/api/me/tokens", headers=bearer(self.sessions[actor]), json=kw
        )
        assert res.status_code == 201, res.text
        return res.json()

    def rpc(self, token, method, params=None, **kw):
        return self.web.post(
            "/mcp",
            headers=bearer(token),
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
            **kw,
        )

    def tool(self, token, name, args=None, *, key=None, error=False):
        p = {"name": "pulla_" + name, "arguments": args or {}}
        if key:
            p["_meta"] = {"io.pulla/card-key": key}
        response = self.rpc(token, "tools/call", p).json()
        assert "result" in response, response
        r = response["result"]
        assert bool(r.get("isError")) == error, r.get("content")
        return r["content"][0]["text"] if error else r["structuredContent"]

    def authorize(self, actor, pat, name, args):
        key = secrets.token_hex(32)
        challenge = self.tool(pat, name, args, key=key)
        assert challenge["needs_pairing"]
        url = "/api/me/mcp-cards/" + challenge["web_url"].rsplit("/", 1)[1]
        assert (
            self.web.post(url, headers=bearer(pat), json={"approve": True}).status_code
            == 401
        )
        assert (
            self.web.post(
                url, headers=bearer(self.sessions["peer"]), json={"approve": True}
            ).status_code
            == 404
        )
        assert (
            self.web.get(url, headers=bearer(self.sessions[actor])).json()["approved"]
            is False
        )
        assert self.web.post(
            url, headers=bearer(self.sessions[actor]), json={"approve": True}
        ).json()["approved"]
        return key


@pytest.fixture
def site(tmp_path, backend):
    return Site(tmp_path)


def test_reading_order_card_never_issues_an_external_query(site):
    from test_multi_cap_step_guidance_and_admin_chat import _EchoCapture

    source = _EchoCapture("erp")
    handlers = HandlerRegistry().register_capture("lookup", source)
    body = {"kind": "explicit_lookup", "title": "查账", "goals": {"full": "完成"},
            "slots": [{"id": "check", "label": "核对", "description": "按需查账", "kind": "capture",
                       "expected_files": ["check.json"], "handler": "lookup"}],
            "routes": [{"id": "full", "label": "全部", "steps": ["check"]}]}
    site.app.state.work.registry.register(load_pack(body, handlers=handlers))
    pat = site.create("staff")["token"]
    opened = site.tool(pat, "open_order", {"kind": body["kind"], "intent": "查账", "request_id": "read-only-card"})
    ref = {"kind": body["kind"], "order_id": opened["order_id"]}
    card = site.tool(pat, "get_order", ref)
    assert not source.calls and not card["current"]["received"]
    site.tool(pat, "submit_step", {**ref, "revision": card["revision"], "step": "check", "handler": "lookup", "proposal": {}})
    refreshed = site.tool(pat, "get_order", ref)
    assert len(source.calls) == 1 and len(refreshed["current"]["received"]) == 1
    assert not refreshed["steps"][0]["receipts"][0]["adopted"]


@pytest.mark.parametrize("reverse", [False, True])
def test_route_ambiguity_not_resolved_by_order_or_same_named_scope_field(reverse):
    from pulla.work.errors import Conflict
    from pulla.work.service import WorkService

    routes = [{"id": "basic", "label": "简单", "steps": ["a"]},
              {"id": "expanded", "label": "扩展", "steps": ["a", "b"]}]
    pack = load_pack({"kind": "choose_route", "title": "多路线",
                      "goals": {"basic": "简单", "expanded": "扩展"},
                      "slots": [{**BODY["slots"][0], "id": sid} for sid in ("a", "b")],
                      "routes": routes[::-1] if reverse else routes})
    for scope in ({}, {"basic": True}, {"goal": "a"}):
        with pytest.raises(Conflict, match="route"):
            pack.variant(scope)
        assert WorkService.preview_pack(pack, "办理", scope)["route_type"] is None
    assert pack.variant({"goal": "b"}) == "expanded"
    assert pack.variant({"route": "basic", "goal": "a"}) == "basic"


def test_upgrade_existing_accounts_for_mcp(site):
    from pulla.auth import AccountStore

    accounts = site.accounts
    with accounts.tx() as db:
        db.execute("DROP TABLE mcp_card_grant")
        db.execute("DROP TABLE personal_access_token")
        db.execute(
            "DELETE FROM schema_migrations WHERE module=? AND version>=2",
            (AccountStore.__module__,),
        )

    reopened = AccountStore(accounts.path)
    assert reopened.verify("staff", "temporary-password")
    token = reopened.create_pat("staff", "升级验证", 30, False)
    assert reopened.resolve_pat(token["token"])["actor"] == "staff"
    assert site.tool(token["token"], "whoami")["actor"] == "staff"
    assert len(AccountStore(accounts.path).list_pats("staff")) == 1


def test_existing_shared_connector_and_chat_source_survive_upgrade(site):
    templates = site.app.state.templates
    source = site.app.state.harness.mcp.store
    connector = templates.connectors.save_system("owner", {
        "slug": "shared-erp", "name": "Shared ERP", "credential_fields": ["application"],
        "credentials": {"prod": {"application": "previous-shared-value"}},
    })
    source.upsert_enterprise("owner", {"name": "regular-source", "transport": "http"})
    # Recreate the populated schema immediately before personal fields and private sources.
    for store, table, column in (
        (templates.store, "enterprise_connector", "personal_credential_fields"),
        (source, "enterprise_mcp", "connector_only"),
    ):
        with store.tx() as db:
            db.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
            db.execute("DELETE FROM schema_migrations WHERE module=? AND version=2", (type(store).__module__,))
        for _ in range(2):
            reopened = type(store)(store.path)
            with reopened.tx(False) as db:
                assert db.execute("SELECT COUNT(*) AS n FROM schema_migrations WHERE module=? AND version=2",
                                  (type(store).__module__,)).fetchone()["n"] == 1
    restored = templates.connectors.get(connector["id"])
    assert restored["personal_credential_fields"] == [] and restored["credential_fields"] == ["application"]
    assert restored["credentials"]["prod"]["keys"] == ["application"]
    assert source.get_enterprise("regular-source")["status"] == "published"
    assert any(item["name"] == "regular-source" for item in source.list_enterprise())


def test_credentials_transport_scope_and_lifecycle(site):
    s = site
    pat = s.create("staff", label="workstation")
    token = pat["token"]
    assert token.startswith("pulla_pat_") and pat["prefix"] == token[:14]
    listed = s.web.get("/api/me/tokens", headers=bearer(s.sessions["staff"])).json()[
        "tokens"
    ]
    assert len(listed) == 1 and "digest" not in listed[0] and "token" not in listed[0]
    with s.accounts.tx(False) as db:
        row = dict(
            db.execute(
                "SELECT * FROM personal_access_token WHERE id=?", (pat["id"],)
            ).fetchone()
        )
        assert (
            token not in str(row)
            and row["digest"] == hashlib.sha256(token.encode()).hexdigest()
        )
    assert s.web.get("/api/me", headers=bearer(token)).status_code == 401
    assert s.rpc(s.sessions["staff"], "ping").status_code == 401
    assert s.web.post("/mcp", json={}).headers["www-authenticate"] == "Bearer"
    assert s.web.get("/mcp").status_code == s.web.delete("/mcp").status_code == 405
    assert (
        s.web.post(
            "/mcp",
            headers={**bearer(token), "Origin": "https://untrusted.example"},
            json={},
        ).status_code
        == 403
    )
    assert (
        s.web.post(
            "/mcp",
            headers=bearer(token),
            content="{}",
        ).status_code
        == 415
    )
    hello = s.rpc(
        token,
        "initialize",
        {
            "clientInfo": {"name": "Example Client", "version": "1"},
            "protocolVersion": "2025-11-25",
        },
    )
    assert hello.json()["result"]["protocolVersion"] == "2025-11-25"
    stamp = s.accounts.list_pats("staff")[0]
    assert stamp["last_client"] == "Example Client" and stamp["last_used_at"]
    assert (
        s.rpc(token, "ping").json()["result"] == {}
        and s.accounts.list_pats("staff")[0] == stamp
    )
    n = s.web.post(
        "/mcp",
        headers=bearer(token),
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
    )
    assert n.status_code == 202 and not n.content
    assert (
        s.web.post(
            "/api/me/tokens",
            headers=bearer(s.sessions["staff"]),
            json={"allow_admin": True},
        ).status_code
        == 403
    )
    assert (
        s.web.delete(
            "/api/me/tokens/" + pat["id"], headers=bearer(s.sessions["peer"])
        ).status_code
        == 404
    )
    assert (
        s.web.delete(
            "/api/me/tokens/" + pat["id"], headers=bearer(s.sessions["staff"])
        ).status_code
        == 204
    )
    assert s.rpc(token, "ping").status_code == 401
    expired = s.create("staff")
    with s.accounts.tx() as db:
        db.execute(
            "UPDATE personal_access_token SET expires_at=? WHERE id=?",
            ("2000-01-01", expired["id"]),
        )
    assert s.rpc(expired["token"], "ping").status_code == 401
    old = s.create("staff")["token"]
    s.accounts.set_password("staff", "changed-password")
    assert s.rpc(old, "ping").status_code == 401
    bulk = s.create("peer")["token"]
    assert (
        s.web.delete(
            "/api/admin/accounts/peer/tokens", headers=bearer(s.sessions["editor"])
        ).status_code
        == 403
    )
    assert (
        s.web.delete(
            "/api/admin/accounts/peer/tokens", headers=bearer(s.sessions["owner"])
        ).json()["revoked"]
        == 1
    )
    assert s.rpc(bulk, "ping").status_code == 401
    old = s.create("peer")["token"]
    with s.accounts.tx() as db:
        db.execute("DELETE FROM account WHERE name=?", ("peer",))
    s.accounts.set_password("peer", "new-account-password")
    assert s.rpc(old, "ping").status_code == 401


def test_saved_config_reopens_only_for_its_web_owner(site):
    from pulla.auth import AccountStore

    created = site.create("staff", label="桌面 Agent")
    endpoint = f"/api/me/tokens/{created['id']}/config"
    def open_as(actor):
        return site.web.post(endpoint, headers=bearer(site.sessions[actor]))

    for actor in ("peer", "owner"):
        assert open_as(actor).status_code == 404
    assert site.web.post(endpoint).status_code == 401
    assert site.web.post(endpoint, headers=bearer(created["token"])).status_code == 401
    opened = open_as("staff")
    assert opened.status_code == 200 and "no-store" in opened.headers["cache-control"]
    assert opened.json()["token"] == created["token"] and opened.json()["endpoint"] == "https://office.example/mcp"
    assert AccountStore(site.accounts.path).pat_config("staff", created["id"])["token"] == created["token"]
    assert site.accounts.list_pats("staff")[0]["last_used_at"] is None
    with site.accounts.tx(False) as db:
        record = dict(db.execute("SELECT * FROM personal_access_token WHERE id=?", (created["id"],)).fetchone())
        assert record["sealed_token"] and not record["config_digest"] and created["token"] not in str(record)
    site.accounts.revoke_pats("staff", created["id"])
    assert open_as("staff").status_code == 404
    with site.accounts.tx(False) as db:
        assert db.execute("SELECT sealed_token FROM personal_access_token WHERE id=?", (created["id"],)).fetchone()[0] is None


def test_legacy_config_remains_usable_across_refresh_and_revocation(site):
    from pulla.auth import AccountStore

    accounts = site.accounts
    originals = [site.create("staff") for _ in range(3)]
    # Recreate the digest-only schema with real, already issued credentials.
    with accounts.tx() as db:
        db.execute("DROP INDEX idx_pat_config_digest")
        db.execute("ALTER TABLE personal_access_token DROP COLUMN config_digest")
        db.execute("ALTER TABLE personal_access_token DROP COLUMN sealed_token")
        db.execute("DELETE FROM schema_migrations WHERE module=? AND version=3", (AccountStore.__module__,))
    reopened = AccountStore(accounts.path)
    with reopened.tx(False) as db:
        assert db.execute("SELECT COUNT(*) FROM personal_access_token WHERE sealed_token IS NULL").fetchone()[0] == 3
    for operation, old in zip(("revoke", "expire", "password"), originals, strict=True):
        endpoint = f"/api/me/tokens/{old['id']}/config"
        def open_config(_):
            response = site.web.post(endpoint, headers=bearer(site.sessions["staff"]))
            assert response.status_code == 200
            return response.json()["token"]
        with ThreadPoolExecutor(max_workers=2) as executor:
            first, again = executor.map(open_config, (1, 2))
        assert first == again and first != old["token"]
        assert site.accounts.pat_config("staff", old["id"])["token"] == first
        for value in (first, old["token"]):
            assert site.rpc(value, "ping").status_code == 200
            assert accounts.resolve_pat(value)["id"] == old["id"]
        if operation == "revoke":
            accounts.revoke_pats("staff", old["id"])
        elif operation == "expire":
            with accounts.tx() as db:
                db.execute("UPDATE personal_access_token SET expires_at=? WHERE id=?", ("2000-01-01", old["id"]))
        else:
            accounts.set_password("staff", "changed-password")
            site.sessions["staff"] = accounts.issue("staff")
        assert site.web.post(endpoint, headers=bearer(site.sessions["staff"])).status_code == 404
        for value in (first, old["token"]):
            assert site.rpc(value, "ping").status_code == 401


def test_live_roles_prompts_apps_and_resources(site):
    s = site
    editor = s.create("editor", allow_admin=True)["token"]
    personal = s.create("editor")["token"]
    staff = s.create("staff")["token"]

    def tools(token):
        return {
            t["name"]: t for t in s.rpc(token, "tools/list").json()["result"]["tools"]
        }

    for pat in [staff, personal]:
        assert "pulla_template_draft" not in tools(pat)
        assert "pulla_app_admin_action" not in tools(pat)
        for name in ["template_draft", "connector_manage"]:
            assert "权限" in s.tool(pat, name, error=True)
    admin = tools(editor)
    assert "pulla_template_draft" in admin and "pulla_connector_manage" in admin
    assert admin["pulla_template_insights"]["_meta"]["ui"]["resourceUri"] == "ui://pulla/template-card.html"
    assert "auto_step" not in admin["pulla_prepare_action"]["inputSchema"]["properties"]
    assert (
        admin["pulla_prepare_action"]["_meta"]["ui"]["resourceUri"]
        == "ui://pulla/confirm-action.html"
    )
    for name, t in admin.items():
        if name.startswith("pulla_app_"):
            assert t["_meta"]["ui"]["visibility"] == ["app"]
    s.accounts.update_member("editor", {"roles": ["skill_admin"]})
    assert "pulla_connector_manage" not in tools(editor)
    assert "权限" in s.tool(
        editor, "app_admin_action", {"op": "test", "preview_digest": "none"}, error=True
    )
    resources = s.rpc(staff, "resources/list").json()["result"]["resources"]
    assert len(resources) == 5
    skill = {"name": "Pulla Skill", "uri": "pulla://skill/SKILL.md", "mimeType": "text/markdown"}
    assert skill in resources
    doc, = s.rpc(staff, "resources/read", {"uri": skill["uri"]}).json()["result"]["contents"]
    assert doc["mimeType"] == "text/markdown"
    root = Path(__file__).resolve().parents[1]
    assert doc["text"].encode() == (root / "skills/pulla/SKILL.md").read_bytes()
    version = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
    init = s.rpc(staff, "initialize", {"protocolVersion": "2025-11-25", "clientInfo": {"name": "test"}}).json()["result"]
    assert init["serverInfo"]["version"] == version
    for locale in ("settings.en.ts", "settings.zh.ts"):
        assert "pulla://skill/SKILL.md" in (root / "web/src/i18n/locales" / locale).read_text()
    assert "pulla:template-philosophy" in str(s.rpc(staff, "prompts/list").json())
    assert "必交" in str(s.rpc(staff, "prompts/get", {"name": "pulla:template-philosophy"}).json())
    for r in (r for r in resources if r != skill):
        doc = s.rpc(staff, "resources/read", {"uri": r["uri"]}).json()["result"][
            "contents"
        ][0]
        assert (
            doc["mimeType"] == "text/html;profile=mcp-app"
            and doc["_meta"]["ui"]["prefersBorder"] is False
        )
        assert (
            len(doc["text"].encode()) < 100_000
            and "<script" in doc["text"]
            and 'src="http' not in doc["text"]
        )
        assert "__PULLA_VERSION__" not in doc["text"] and version in doc["text"]
    s.tool(
        staff,
        "draft_skill",
        {"name": "brief-guide", "body": "List the original files.", "submit": True},
    )
    assert "skill:brief-guide" in str(s.rpc(staff, "prompts/list").json())
    assert "skill:brief-guide" not in str(s.rpc(personal, "prompts/list").json())
    queue = s.tool(editor, "skill_review_queue")["items"]
    review = s.tool(editor, "skill_review_queue", {"submission_id": queue[0]["id"]})
    args = {
        "submission_id": review["id"],
        "op": "approve",
        "preview_digest": review["preview_digest"],
    }
    key = None
    assert s.tool(editor, "app_admin_action", args, key=key)["status"] == "approved"
    s.tool(editor, "app_admin_action", args, key=key, error=True)
    # Enterprise skills are not exposed until installed into the account's own skill pool.
    assert "skill:brief-guide" not in str(s.rpc(personal, "prompts/list").json())
    s.app.state.harness.skills.install("editor", "brief-guide")
    assert "skill:brief-guide" in str(s.rpc(personal, "prompts/list").json())
    assert "original files" in str(
        s.rpc(personal, "prompts/get", {"name": "skill:brief-guide"}).json()
    )


@pytest.mark.parametrize("delayed", [False, "reconcile", "manual"])
def test_physical_files_single_dispatch_reconciliation_and_archive(site, delayed):
    s = site
    s.effect.delayed = bool(delayed)
    pat = s.create("staff")["token"]
    w = s.tool(
        pat,
        "open_order",
        {"kind": BODY["kind"], "intent": "交付文件", "request_id": "client-request"},
    )
    ref = {"kind": w["kind"], "order_id": w["order_id"]}
    assert "原件" in s.tool(
        pat, "get_order", {**ref, "filename": "missing.md"}, error=True
    )
    assert "brief.md" in s.tool(
        pat, "submit_step", {**ref, "step": "file", "files": []}, error=True
    )
    s.tool(pat, "prepare_action", {**ref, "step": "record", "proposal": {}}, error=True)
    w = s.tool(
        pat,
        "submit_step",
        {
            **ref,
            "step": "file",
            "files": [
                {
                    "filename": "brief.md",
                    "content_base64": base64.b64encode(b"original").decode(),
                }
            ],
        },
    )
    assert (
        s.tool(pat, "get_order", {**ref, "filename": "brief.md"})["file"][
            "content_text"
        ]
        == "original"
    )
    control = {**ref, "step": "file", "op": "confirm", "revision": w["revision"]}
    key = None
    s.tool(pat, "app_order_control", control)
    prepared = s.tool(
        pat,
        "prepare_action",
        {**ref, "step": "record", "proposal": {"value": "before edit"}},
    )
    assert not s.effect.receipts and prepared["web_url"].startswith(
        "https://office.example/ledger?"
    )
    args = {
        **ref,
        "step": "record",
        "revision": prepared["revision"],
        "op": "confirm",
        "preview_digest": prepared["preview"]["preview_digest"],
    }
    s.tool(
        pat,
        "app_confirm_action",
        {**args, "proposal": {"value": "unreviewed"}},
        key=key,
        error=True,
    )
    for invalid in ("", "stale"):
        s.tool(
            pat,
            "app_confirm_action",
            {
                **args,
                "op": "edit",
                "preview_digest": invalid,
                "proposal": {"value": "unreviewed"},
            },
            key=key,
            error=True,
        )
    edited = s.tool(
        pat,
        "app_confirm_action",
        {**args, "op": "edit", "proposal": {"value": "after edit"}},
        key=key,
    )
    assert (
        not s.effect.receipts
        and edited["preview"]["prepared"]["after"]["value"] == "after edit"
    )
    s.tool(pat, "app_confirm_action", args, key=key, error=True)
    args.update(
        revision=edited["revision"], preview_digest=edited["preview"]["preview_digest"]
    )
    s.tool(
        pat,
        "app_confirm_action",
        {**args, "preview_digest": "stale"},
        key=key,
        error=True,
    )

    def confirm(_):
        response = s.rpc(
            pat,
            "tools/call",
            {
                "name": "pulla_app_confirm_action",
                "arguments": args,
                "_meta": {"io.pulla/card-key": key},
            },
        ).json()["result"]
        return not response.get("isError", False)

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(confirm, range(2))) == [False, True]
    assert len(s.effect.receipts) == 1
    if delayed:
        frozen = s.tool(pat, "get_order", ref)
        assert frozen["frozen"]
        check = {**ref, "step": "record", "request_id": s.effect.receipts[0]}
        if delayed == "manual":
            resolve = {
                **check,
                "op": "resolve",
                "revision": frozen["revision"],
                "outcome": "confirmed_done",
                "note": "核对外部台账后确认已登记",
            }
            s.tool(
                pat,
                "app_confirm_action",
                {**resolve, "request_id": ""},
                key=key,
                error=True,
            )
            s.tool(pat, "app_confirm_action", resolve, key=key)
        else:
            s.tool(pat, "reconcile_action", check)
    if delayed != "manual":
        view = s.tool(pat, "get_order", ref)
        assert not view["goal_met"]
        record = next(row for row in view["steps"] if row["id"] == "record")
        s.tool(pat, "submit_step", {**ref, "step": "record", "receipt_ids": [record["receipts"][0]["receipt_id"]]})
    assert (
        s.tool(pat, "search_archive", {**ref, "filename": "brief.md"})["file"][
            "content_text"
        ]
        == "original"
    )
    assert (
        s.tool(pat, "search_archive", {"q": "交付"})["total"] == 1
        and len(s.effect.receipts) == 1
    )
    peer = s.create("peer")["token"]
    archive = s.tool(peer, "search_archive", ref)
    assert archive["goal_met"] and archive["outcome"]["original_count"] > 0
    process = s.tool(peer, "search_archive", {**ref, "view": "process", "limit": 1})
    assert process["next_offset"] == 1 and process["read_only"] and process["dialogue"] == "unavailable"
    more = s.tool(peer, "search_archive", {**ref, "view": "process", "offset": 1, "limit": 50})
    assert any(row["role"] == "event" for row in more["items"])
    assert len(s.effect.receipts) == 1
    assert s.tool(peer, "search_archive", {"q": "交付"})["items"][0]["outcome"] == archive["outcome"]
    s.accounts.save_policy(
        BODY["kind"],
        {"access_mode": "scoped", "allowed_actors": ["staff"], "allowed_groups": []},
    )
    assert not s.tool(peer, "list_templates")["templates"]
    assert not s.tool(peer, "search_archive", {"q": "交付"})["items"]
    for tool, params in [
        ("get_order", ref),
        ("search_archive", {"order_id": w["order_id"]}),
        ("search_archive", {**ref, "view": "process"}),
        ("open_order", {"kind": w["kind"], "intent": "x"}),
    ]:
        s.tool(peer, tool, params, error=True)
    group = s.accounts.change_group(
        None, "POST", {"name": "资料归档组", "members": ["peer"]}
    )["id"]
    s.accounts.save_policy(
        BODY["kind"], {"access_mode": "scoped", "allowed_groups": [group]}
    )
    assert s.tool(peer, "search_archive", ref)["goal_met"]
    s.accounts.update_member("peer", {"groups": []})
    assert not s.tool(peer, "search_archive", {"q": "交付"})["items"]


def test_mcp_list_pages_match_workbench_and_preserve_summary_access(site):
    staff, peer = (site.create(actor)["token"] for actor in ("staff", "peer"))
    for i in range(3):
        site.tool(staff, "open_order", {"kind": BODY["kind"], "intent": f"资料登记 {i}", "request_id": f"list-{i}"})
    filters = {"scope": "enterprise", "q": "资料登记", "kind": BODY["kind"]}
    first = site.tool(peer, "search_orders", {**filters, "limit": 2})
    assert first["total"] == 3 and not first["detail"] and first["next_offset"] == 2
    assert first["filters"] == filters
    tail = site.tool(peer, "search_orders", {**first["filters"], "offset": first["next_offset"], "limit": 2})
    assert tail["previous_offset"] == 0 and "next_offset" not in tail
    rows = first["items"] + tail["items"]
    assert all(not row["can_open"] and "web_url" not in row for row in rows)
    board = site.app.state.harness.sessions.workbench
    expected = board.card("peer", "", "SearchWorkLedger", {"query": "资料登记", "kind": BODY["kind"], "status": "active"})
    assert [r["order_id"] for r in rows] == [r["order_id"] for r in expected["items"]]
    expanded = site.tool(staff, "search_orders", {**filters, "detail": True})
    assert expanded["detail"] and all("result_conclusion" in r for r in expanded["items"])
    brief = site.tool(staff, "list_templates", {"detail": False, "kind": BODY["kind"]})
    assert "route_labels" in brief["templates"][0] and "opening_fields" not in brief["templates"][0]
    assert "opening_fields" in site.tool(staff, "list_templates", {"kind": BODY["kind"]})["templates"][0]


def test_mcp_enterprise_search_respects_active_order_visibility(site):
    s = site
    staff, peer = (s.create(actor)["token"] for actor in ("staff", "peer"))
    order = s.tool(staff, "open_order", {"kind": BODY["kind"], "intent": "核对工单 DOC-327"})
    ref = {"kind": order["kind"], "order_id": order["order_id"]}
    text = "内部草稿内容" * 6500
    submitted = s.tool(staff, "submit_step", {**ref, "step": "file", "files": [{"filename": "brief.md", "content_text": text}]})
    assert s.tool(peer, "search_orders")["total"] == 0
    search = {"scope": "enterprise", "q": "DOC-327", "status": "in_progress"}
    item, = s.tool(peer, "search_orders", search)["items"]
    assert item["owner"] == "staff" and not item["can_open"] and item["order_id"] == ref["order_id"]
    assert "web_url" not in item and "result_summary" not in item and "内部草稿内容" not in str(item)
    assert "result_summary_step" not in item
    assert s.tool(peer, "search_orders", {**search, "q": "内部草稿内容"})["total"] == 0
    file = {**ref, "filename": "brief.md", "sha256": submitted["steps"][0]["files"][0]["sha256"], "offset": 0}
    s.tool(peer, "get_order", file, error=True)
    assert s.tool(staff, "get_order", {**file, "step": "record"}, error=True)
    snapshot = s.tool(staff, "get_order", {**file, "revision": submitted["revision"], "compact": True})
    assert snapshot["snapshot_revision"] == submitted["revision"]
    assert not snapshot["can_write"] and not snapshot["can_approve"]
    page = s.tool(staff, "get_order", file)["file"]
    assert page["filename"] == "brief.md" and page["next_offset"]
    tail = s.tool(staff, "get_order", {**file, "offset": page["next_offset"]})["file"]
    assert tail["next_offset"] is None and page["text"] + tail["text"] == text
    approved = s.tool(staff, "app_order_control", {**ref, "step": "file", "op": "confirm", "revision": submitted["revision"]})
    s.tool(staff, "app_order_control", {**ref, "step": "record", "op": "close", "revision": approved["revision"]})
    assert not s.tool(peer, "search_orders", search)["items"]
    archived, = s.tool(peer, "search_orders", {**search, "status": "all"})["items"]
    assert archived["can_open"] and archived["status"] == "goal_met"
    shared = s.tool(peer, "get_order", file)
    assert shared["file"]["text"] == page["text"] and not shared["can_write"]


def test_mcp_batch_grant_requires_confirmation_and_explicit_dispatch(site):
    s = site
    pat = s.create("staff")["token"]
    opened = s.tool(pat, "open_order", {"kind": BODY["kind"], "intent": "批量登记"})
    ref = {"order_id": opened["order_id"], "step": "file"}
    w = s.tool(pat, "submit_step", {**ref, "files": [{"filename": "brief.md", "content_text": "批量资料"}]})
    s.tool(pat, "app_order_control", {**ref, "op": "confirm", "revision": w["revision"]})
    ref["step"] = "record"
    args = {**ref, "keep_open": True, "execute_if_authorized": True}
    first = s.tool(pat, "prepare_action", {**args, "proposal": {"note": "第一条"}})
    assert first["preview"]["keep_open"] and not s.effect.receipts
    grant = {**ref, "revision": first["revision"], "op": "confirm", "auto_step": True,
             "preview_digest": first["preview"]["preview_digest"]}
    first = s.tool(pat, "app_confirm_action", grant)
    assert first["steps"][-1]["step_auto_active"] and len(s.effect.receipts) == 1
    assert first["external_attempt_count"] == 1 and first["external_adopted_count"] == 0
    assert first["external_requests"][0]["manual_resolution"] == "unknown"
    s.tool(pat, "app_confirm_action", grant, error=True)
    preview = s.tool(pat, "prepare_action", {**ref, "proposal": {"note": "第二条"}})
    assert preview["preview"] and len(s.effect.receipts) == 1
    second = s.tool(pat, "prepare_action", {**args, "proposal": {"note": "第二条"}, "revision": preview["revision"]})
    assert second["receipt"]["confirmation_mode"] == "step_authorized" and len(s.effect.receipts) == 2
    revoke = {**ref, "op": "revoke_auto"}
    s.tool(pat, "app_order_control", {**revoke, "revision": first["revision"]}, error=True)
    revoked = s.tool(pat, "app_order_control", {**revoke, "revision": second["revision"]})
    assert not revoked["steps"][-1]["step_auto_active"]
    third = s.tool(pat, "prepare_action", {**args, "proposal": {"note": "第三条"}})
    assert third["preview"] and len(s.effect.receipts) == 2
    kept = s.tool(pat, "submit_step", {**ref, "revision": third["revision"], "keep_open": True, "summary": "已核对两份回执",
                                      "receipt_ids": [first["receipt"]["receipt_id"], second["receipt"]["receipt_id"]]})
    peer = s.create("peer")["token"]
    stage, = s.tool(peer, "search_orders", {"scope": "enterprise"})["items"]
    assert not stage["can_open"] and "已核对两份回执" in stage["result_summary"]
    assert stage["result_summary_step"] == "record" and "raw_body" not in stage
    final = s.tool(pat, "app_order_control", {**ref, "op": "complete", "revision": kept["revision"]})
    assert final["goal_met"] and len(s.effect.receipts) == 2


def test_mcp_required_skip_is_a_personal_card_decision_and_keeps_reason(site):
    token = site.create("staff")["token"]
    tools = {t["name"]: t for t in site.rpc(token, "tools/list", {}).json()["result"]["tools"]}
    assert tools["pulla_app_order_control"]["_meta"]["ui"]["visibility"] == ["app"]
    assert "allow_required" not in tools["pulla_submit_step"]["inputSchema"]["properties"]
    order = site.tool(token, "open_order", {"kind": BODY["kind"], "intent": "无需提交旧材料"})
    ref = {"order_id": order["order_id"]}
    skip = {**ref, "step": "file", "op": "skip", "revision": order["revision"]}
    site.tool(token, "app_order_control", {**skip, "reason": "已另外核对"}, error=True)
    site.tool(token, "app_order_control", {**skip, "allow_required": True, "reason": "  "}, error=True)
    args = {**skip, "allow_required": True, "reason": "  已另外核对  "}
    after = site.tool(token, "app_order_control", args)
    assert after["current"]["step"] == "record" and "skipped" in after["outcome"]["flags"]
    site.tool(token, "app_order_control", args, error=True)
    compact = site.tool(token, "get_order", {**ref, "compact": True})
    assert compact["progress"]["skipped"] == 1
    assert compact["steps"][0]["skip_reason"] == "已另外核对"
    assert not site.effect.receipts


@pytest.mark.parametrize("status", [200, 403, 503])
def test_mcp_archive_reports_transport_facts_without_interpreting_response(site, monkeypatch, status):
    from pulla.work.sealed_runner import _Reply

    raw = {"ok": False, "status": "failed", "data": []}

    def response(request, status):
        reply = _Reply(raw=raw, http_status=status, body=json.dumps(raw).encode(), mime="application/json",
                       filename=None, binary=False, truncated=False, source="http_declarative")
        return ActionResult("received", request, reply)

    def execute(doc, prepared, request):
        site.effect.receipts.append(request)
        return response(request, status)

    monkeypatch.setattr(site.effect, "execute", execute)
    monkeypatch.setattr(site.effect, "reconcile", lambda doc, request: response(request, 200))
    token = site.create("staff")["token"]
    order = site.tool(token, "open_order", {"kind": BODY["kind"], "intent": "核对外部原文"})
    ref = {"order_id": order["order_id"]}
    doc = site.tool(token, "submit_step", {**ref, "step": "file",
                    "files": [{"filename": "brief.md", "content_text": "原文"}]})
    site.tool(token, "app_order_control", {**ref, "op": "confirm", "step": "file", "revision": doc["revision"]})
    preview = site.tool(token, "prepare_action", {**ref, "step": "record", "proposal": {}})
    result = site.tool(token, "app_confirm_action", {
        **ref, "op": "confirm", "step": "record", "revision": preview["revision"],
        "preview_digest": preview["preview"]["preview_digest"],
    })
    receipt = result["receipt"]
    assert receipt["raw_body"] == raw and not result["goal_met"]
    assert site.tool(token, "search_orders")["items"][0]["external_unadopted_count"] == 1
    if status == 503:
        result = site.tool(token, "reconcile_action", {**ref, "step": "record", "request_id": receipt["request_id"]})
        assert site.effect.receipts == [receipt["request_id"]]
        assert result["receipt"]["http_status"] == 200
        assert result["receipt"]["receipt_id"] != receipt["receipt_id"]
        receipt = result["receipt"]
    done = site.tool(token, "submit_step", {**ref, "step": "record", "revision": result["revision"],
                     "receipt_ids": [receipt["receipt_id"]], "summary": "保留原文供核对"})
    peer = site.create("peer")["token"]
    for item in (done, site.tool(token, "get_order", {**ref, "compact": True}),
                 site.tool(peer, "search_orders", {"scope": "enterprise", "status": "goal_met"})["items"][0],
                 site.tool(peer, "search_archive")["items"][0], site.tool(peer, "search_archive", ref)):
        assert item["external_error_count"] == int(status == 403)
        assert not item["external_unadopted_count"]
        assert item["external_adopted_count"] == 1
        assert ("protocol_error" in item["outcome"]["flags"]) == (status == 403)
        assert item["result_summary_step"] == "record"
        assert item["result_conclusion"] == "保留原文供核对"
        assert ("HTTP 403" in item["transport_summary"]) == (status == 403)


def test_partial_draft_can_resume_after_stale_mcp_edit(site):
    pat = site.create("editor", allow_admin=True)["token"]
    draft = site.tool(pat, "template_draft", {"op": "create", "title": "对账"})
    tid = draft["id"]
    def edit(card, op, **fields):
        return site.tool(pat, "template_draft", {"template_id": tid, "draft_no": card["draft_no"], "op": op, **fields})
    first = edit(draft, "upsert_step", lamp={"id": "bill", "label": "清单"})
    assert not first["ready"] and first["draft_no"] > draft["draft_no"]
    stale = {"template_id": tid, "draft_no": draft["draft_no"], "op": "remove_step", "step": "bill"}
    site.tool(pat, "template_draft", stale, error=True)
    current = site.tool(pat, "template_insights", {"template_id": tid})
    assert current["draft"] == first["draft"]
    corrected = edit(current, "upsert_step", lamp={"id": "bill", "description": "提交账单", "expected_files": ["bill.csv"]})
    assert corrected["draft"]["slots"][0]["label"] == "清单"
    second = edit(corrected, "upsert_step", lamp={"id": "brief", "label": "简报"})
    moved = edit(second, "reorder", route=second["draft"]["routes"][0]["id"], steps=["brief", "bill"])
    assert moved["draft"]["routes"][0]["steps"] == ["brief", "bill"]
    reduced = edit(moved, "remove_step", step="brief")
    assert reduced["draft"]["routes"][0]["steps"] == ["bill"]


def test_mcp_template_warnings_and_file_requirements(site):
    token = site.create("editor", allow_admin=True)["token"]
    draft = site.tool(token, "template_draft", {"op": "create", "title": "两份材料"})
    body = {**BODY, "kind": "two_originals", "title": "两份材料",
            "slots": [{**BODY["slots"][0], "expected_files": ["brief.md", "*.md"]}],
            "routes": [{"id": "standard", "label": "双份", "steps": ["file"]}]}
    saved = site.tool(token, "template_draft", {"op": "save", "template_id": draft["id"],
                      "draft_no": draft["draft_no"], "draft": body})
    for item in (saved, site.tool(token, "template_insights", {"template_id": draft["id"]})):
        assert item["ready"] and any(w["code"] == "expected_files_overlap" for w in item["warnings"])
    site.tool(token, "app_publish_template", {"op": "publish", "template_id": draft["id"], "draft_no": saved["draft_no"]})
    kind = {"kind": body["kind"]}
    template = site.tool(token, "list_templates", kind)["templates"][0]
    assert template["steps"][0]["optional"] is False
    order = site.tool(token, "open_order", {**kind, "intent": "两份材料"})
    args = {"order_id": order["order_id"], "step": "file", "revision": order["revision"],
            "files": [{"filename": "brief.md", "content_text": "正文"}]}
    site.tool(token, "submit_step", args, error=True)
    args["files"].append({"filename": "note.md", "content_text": "附注"})
    assert site.tool(token, "submit_step", args)["goal_met"]


def test_card_controls_keep_revisions_and_lineage(site):
    s = site
    name = "support_files"
    steps = [
        {
            **BODY["slots"][0],
            "id": ident,
            "optional": ident == "middle",
            "expected_files": [ident + ".md"],
        }
        for ident in ("first", "middle", "last")
    ]
    s.app.state.templates.registry.register(
        load_pack(
            {
                **BODY,
                "kind": name,
                "slots": steps,
                "routes": [
                    {
                        "id": "standard",
                        "label": "归档",
                        "steps": ["first", "middle", "last"],
                        "confirm": [],
                    }
                ],
            }
        )
    )
    pat = s.create("staff")["token"]
    order = s.tool(pat, "open_order", {"kind": name, "intent": "归档测试"})
    ref = {"kind": name, "order_id": order["order_id"]}
    first = {
        "step": "first",
        "files": [{"filename": "first.md", "content_text": "第一份资料"}],
    }
    order = s.tool(pat, "submit_step", {**ref, **first})
    rename = {**ref, "op": "rename", "subject": "资料包", "revision": order["revision"]}
    key = None
    order = s.tool(pat, "app_order_control", rename, key=key)
    assert order["subject"] == "资料包"
    s.tool(pat, "app_order_control", rename, key=key, error=True)
    for op, step in [("skip", "middle"), ("redo", "first")]:
        order = s.tool(
            pat,
            "app_order_control",
            {**ref, "op": op, "step": step, "revision": order["revision"]},
            key=key,
        )
    assert "middle" in order["last_cascade"]["cleared"]
    order = s.tool(pat, "submit_step", {**ref, **first})
    done = s.tool(
        pat,
        "app_order_control",
        {**ref, "op": "close", "step": "middle", "revision": order["revision"]},
        key=key,
    )
    assert done["goal_met"]
    assert [step["id"] for step in done["closed_steps"]] == ["middle", "last"]
    restore = {**ref, "op": "restore", "step": "last", "revision": done["revision"]}
    restored = s.tool(pat, "app_order_control", restore)
    assert not restored["goal_met"] and len(restored["steps"]) == 3 and not restored["closed_steps"]
    s.tool(pat, "app_order_control", restore, error=True)
    done = s.tool(pat, "app_order_control", {**ref, "op": "close", "step": "middle", "revision": restored["revision"]})
    args = {
        **ref,
        "op": "continue",
        "revision": done["revision"],
        "intent": "承接资料",
        "request_id": "continue-once",
    }
    next_order = s.tool(pat, "app_order_control", args, key=key)
    assert next_order["order_id"] != ref["order_id"]
    assert (
        s.tool(pat, "app_order_control", args, key=key)["order_id"]
        == next_order["order_id"]
    )


def test_mcp_rehearsal_adopts_simulated_receipts_and_supplements(site):
    s = site
    pat = s.create("editor", allow_admin=True)["token"]
    templates = s.app.state.templates
    created = templates.create("editor", title="演示")
    slots = [BODY["slots"][0], {**BODY["slots"][1], "handler": "", "expected_files": ["receipt.json", "evidence.pdf"],
                                "capabilities": [{"handler": "query", "kind": "capture"}, {"handler": "record", "kind": "action"}]}]
    draft = templates.save_draft("editor", created["id"], {**BODY, "kind": "sample_trial", "slots": slots},
                                 base_revision=created["draft"]["draft_no"])
    args = {"op": "rehearse", "template_id": created["id"], "draft_no": draft["draft"]["draft_no"]}
    demo = s.tool(pat, "app_publish_template", args)["rehearsal"]

    def advance(op, step, **options):
        trial = {"op": op, "order_id": demo["order_id"], "step": step, "revision": demo["revision"], **options}
        return s.tool(pat, "app_publish_template", {**args, "trial": trial})["rehearsal"]

    demo = advance("deliver", "file")
    demo = advance("confirm", "file")
    demo = advance("capture", "record", handler="query")
    demo = advance("prepare", "record", handler="record")
    demo = advance("submit", "record", token=demo["preview"]["token"])
    receipts = demo["steps"][-1]["receipts"]
    assert [r["handler"] for r in receipts] == ["query", "record"]
    assert "模拟回执" in receipts[-1]["raw_body"] and not demo["goal_met"]
    demo = advance("complete", "record", receipt_ids=[r["receipt_id"] for r in receipts], simulate_supplements=True)
    assert demo["goal_met"] and not s.effect.receipts
    assert {f["filename"] for f in demo["steps"][-1]["files"]} == {"receipt.json", "receipt-2.json", "evidence.pdf"}


def test_template_rehearsal_publish_and_connector_directory(site):
    s = site
    pat = s.create("editor", allow_admin=True)["token"]
    consumer = s.create("peer")["token"]
    t = s.tool(pat, "template_draft", {"op": "create", "title": "技术资料"})
    draft = {
        **BODY,
        "title": "技术资料",
        "kind": "technical_docs",
        "slots": [BODY["slots"][0]],
        "routes": [
            {"id": "standard", "label": "正常归档", "steps": ["file"], "confirm": []}
        ],
    }
    fresh = s.tool(
        pat,
        "template_draft",
        {
            "op": "save",
            "template_id": t["id"],
            "draft_no": t["draft_no"],
            "draft": draft,
        },
    )
    args = {"template_id": t["id"], "draft_no": fresh["draft_no"], "op": "publish"}
    assert fresh["ready"]
    key = None
    assert (
        s.tool(pat, "app_publish_template", {**args, "op": "rehearse"}, key=key)[
            "rehearsal"
        ]["status"]
        == "in_progress"
    )
    s.tool(pat, "app_publish_template", {**args, "draft_no": 0}, key=key, error=True)
    assert (
        s.tool(pat, "app_publish_template", args, key=key)["publication"]["version"]
        == 1
    )
    s.tool(pat, "app_publish_template", args, key=key, error=True)
    assert any(
        t["kind"] == "technical_docs"
        for t in s.tool(consumer, "list_templates")["templates"]
    )
    assert (
        s.tool(pat, "template_insights", {"template_id": t["id"]})["friction"]["orders"]
        == 0
    )
    revision = s.tool(pat, "template_draft", {"op": "revise", "template_id": t["id"]})
    edited = s.tool(pat, "template_draft", {"op": "save", "template_id": t["id"],
                                            "draft_no": revision["draft_no"], "draft": {**draft, "title": "交付资料"}})
    insights = s.tool(pat, "template_insights", {"template_id": t["id"]})
    assert insights["pending_publication"] and insights["current_version"] == 1
    assert edited["draft_diff"] == insights["draft_diff"]
    assert {"field": "title", "before": "技术资料", "after": "交付资料"} in edited["draft_diff"]["meta"]
    examples = Path(__file__).resolve().parents[1] / "examples" / "connectors"
    bundle = json.loads(next(examples.glob("*.connector.json")).read_text())
    directory = s.app.state.templates.connectors
    installed = directory.import_pack("editor", bundle, True)
    detail = s.tool(
        pat, "connector_manage", {"op": "get", "connector_id": installed["id"]}
    )
    assert (
        detail["capabilities"]
        and detail["mode"] == "connector"
        and "spec" not in detail["capabilities"][0]
    )
    cap = {
        **bundle["capabilities"][0],
        "name": "inline", "driver": "http_declarative", "kind": "capture",
        "spec": {"endpoint": "https://" + bundle["connector"]["allowed_hosts"][0] + "/lookup", "method": "GET",
                 "headers": {"Authorization": "literal-credential"}},
    }
    s.tool(pat, "connector_manage", {"op": "save", "connector_slug": installed["slug"], "capability": cap}, error=True)
    cap["spec"]["headers"] = {"Accept": "application/json"}
    saved = s.tool(pat, "connector_manage", {"op": "save", "connector_slug": installed["slug"], "capability": cap})
    assert any(c["name"].endswith(".inline") for c in saved["capabilities"])
    assert "literal-credential" not in str(saved)


def test_connector_test_card_executes_in_test_environment(site):
    from pulla.packs.onboarding import Finance, install_templates

    s = site
    templates = s.app.state.templates
    install_templates(templates)
    pat = s.create("editor", allow_admin=True)["token"]
    listed = s.tool(pat, "connector_manage")["connectors"]
    cid = next(c["id"] for c in listed if c["slug"] == "demo-finance")
    detail = s.tool(pat, "connector_manage", {"op": "get", "connector_id": cid})
    cap = next(c for c in detail["capabilities"] if c["name"] == "demo-finance.book")
    args = {
        "op": "test",
        "connector_id": cid,
        "name": cap["name"],
        "preview_digest": cap["preview_digest"],
    }
    key = None
    s.tool(
        pat,
        "app_admin_action",
        {**args, "preview_digest": "stale"},
        key=key,
        error=True,
    )
    finished = s.tool(pat, "app_admin_action", args, key=key)
    result = finished["trial"]["result"]
    assert result["receipt"]["amount_yuan"] == 128
    assert next(c for c in finished["capabilities"] if c["name"] == cap["name"])[
        "verified_at"
    ]
    for environment, expected in [("test", 1), ("prod", 0)]:
        store = Finance(
            templates.forge.secrets.root.parent / f"demo_finance_{environment}.sqlite"
        )
        with store.tx(False) as db:
            assert (
                db.execute(
                    "SELECT COUNT(*) FROM demo_booking WHERE request=? AND order_id LIKE ?",
                    (result["request_id"], environment + "/%"),
                ).fetchone()[0]
                == expected
            )


def test_connector_migration_owner_credentials_and_one_click_dispatch(site, external, monkeypatch):
    s = site
    base, calls = external
    s.accounts.update_member("editor", {"roles": ["connector_admin"]})
    connector_pat = s.create("editor", allow_admin=True)["token"]
    s.accounts.update_member("owner", {"roles": ["super_admin"]})
    manager = s.create("owner", allow_admin=True)["token"]
    personal = {name: s.create(name)["token"] for name in ("staff", "peer", "owner")}
    system = {"slug": "kingdee", "name": "业务系统", "allowed_hosts": ["localhost"], "base_url_test": base + "/test",
              "base_url_prod": base + "/prod", "credential_fields": ["application"], "personal_credential_fields": ["user_token"]}
    credentials = {"test": {"application": "shared-test"}, "prod": {"application": "shared-prod"}}
    create = {"op": "create_connector", "connector": system}
    s.tool(connector_pat, "connector_manage", {**create, "credentials": credentials}, error=True)
    s.tool(personal["staff"], "connector_manage", create, error=True)
    result = s.tool(connector_pat, "connector_manage", create)
    cid = result["id"]
    assert result["credentials"]["test"]["keys"] == []
    response = s.web.put("/api/connectors/"+cid, headers=bearer(s.sessions["editor"]), json={"credentials":credentials})
    assert response.status_code == 200 and "shared-test" not in response.text
    update = {"op": "update_connector", "connector_slug": "kingdee"}
    s.tool(connector_pat, "connector_manage", {**update, "connector": {"personal_credential_fields": ["application"]}}, error=True)
    s.tool(connector_pat, "connector_manage", {**update, "connector": {"description": "验收系统"}})

    def me(actor, method="get", path="", **kwargs):
        return getattr(s.web, method)("/api/me/connector-credentials" + path, headers=bearer(s.sessions[actor]), **kwargs)

    def put(actor, env, value):
        response = me(actor, "put", "/" + cid, json={"environment": env, "credentials": {"user_token": value}})
        assert response.status_code == 200 and value not in response.text
        assert response.json()["credentials"][env] == {"keys": ["user_token"], "configured": True}

    assert me("staff").headers["cache-control"] == "no-store"
    assert me("staff", "put", "/" + cid, json={"actor": "peer", "environment": "prod", "credentials": {}}).status_code == 400
    assert me("staff", "put", "/" + cid, json={"environment": "prod", "credentials": {"application": "other"}}).status_code == 400
    assert me("staff", "delete", "/" + cid).status_code == 400
    put("editor", "test", "tester-identity")
    put("staff", "prod", "staff-identity")
    assert not me("peer").json()["connectors"][0]["credentials"]["prod"]["configured"]
    put("peer", "prod", "peer-identity")
    cap = {"name": "record", "title": "登记收据", "kind": "action", "driver": "http_declarative",
           "default_output_file": "receipt.json", "param_schema": [],
           "spec": {"endpoint": "record?api_key=${cred.application}", "method": "POST", "sync_receipt": True,
                    "headers": {"X-Token": "${cred.user_token}", "Authorization": "Bearer ${cred.user_token}"},
                    "body_template": {"application": "${cred.application}"}}}
    detail = s.tool(connector_pat, "connector_manage", {"op": "save", "connector_slug": "kingdee", "capability": cap})
    assert detail["capabilities"][0]["target"] == "POST record"
    assert detail["personal_credentials"]["test"]["configured"] and "tester-identity" not in str(detail)
    trial = {"op": "test", "connector_id": cid, "name": "kingdee.record", "preview_digest": detail["capabilities"][0]["preview_digest"]}
    checked = s.tool(connector_pat, "app_admin_action", trial)
    assert "tester-identity" in str(checked["trial"]["result"]) and "literal-option" not in str(checked)
    assert calls[-1] == ("/test/record?api_key=shared-test", {"application": "shared-test"}, "tester-identity")
    count = len(calls)
    read = {"op": "last_trial", "connector_id": cid, "capability_name": "kingdee.record"}
    record = s.tool(connector_pat, "connector_manage", read)["trial"]
    assert record["environment"] == "test" and record["tested_at"] and record["passed"]
    assert "tester-identity" not in str(record) and "shared-test" not in str(record)
    s.tool(manager, "connector_manage", read, error=True)
    assert len(calls) == count
    assert me("editor", "delete", "/" + cid + "?environment=test").json()["credentials"]["test"]["keys"] == []
    assert "系统凭证" in s.tool(connector_pat, "app_admin_action", {**trial, "preview_digest": checked["capabilities"][0]["preview_digest"]}, error=True)

    init = s.rpc(manager, "initialize", {"protocolVersion": "2025-11-25", "clientInfo": {"name": "test"}}).json()["result"]
    assert 0 < len(init["instructions"]) <= 250
    assert all(x in init["instructions"] for x in ("坍缩", "Workflow", "pulla_list_templates"))
    t = s.tool(manager, "template_draft", {"op": "create", "title": "登记回执"})
    draft = {"kind": "personal_receipt", "title": "登记回执", "goals": {"full": "登记完毕"},
             "slots": [{"id": "record", "kind": "action", "label": "登记", "description": "确认后登记",
                        "expected_files": ["receipt.json"], "connector_tool": "kingdee.record", "input_bindings": {}}],
             "routes": [{"id": "full", "label": "登记", "steps": ["record"]}]}
    saved = s.tool(manager, "template_draft", {"op": "save", "template_id": t["id"], "draft_no": t["draft_no"], "draft": draft})
    assert saved["ready"], saved["issues"]
    publication = s.tool(manager, "app_publish_template", {"op": "publish", "template_id": t["id"], "draft_no": saved["draft_no"]})
    assert publication["publication"]["version"] == 1
    for actor in ("staff", "peer", "owner"):
        pat = personal[actor]
        order = s.tool(pat, "open_order", {"kind": draft["kind"], "intent": "登记一份真实回执"})
        ref = {"kind": draft["kind"], "order_id": order["order_id"], "step": "record"}
        preview = s.tool(pat, "prepare_action", {**ref, "proposal": {}})
        args = {**ref, "op": "confirm", "revision": preview["revision"], "preview_digest": preview["preview"]["preview_digest"]}
        count = len(calls)
        if actor == "owner":
            msg = s.tool(pat, "app_confirm_action", args, error=True)
            assert "user_token" in msg and "https://office.example/me/settings?tab=credentials" in msg
            assert len(calls) == count
            # The same preview remains executable after the owner supplies their own credential.
            put(actor, "prod", "owner-identity")
        if actor == "peer":
            # A rotation immediately after confirmation must not invalidate an already logged dispatch.
            box = s.app.state.templates.forge.secrets
            get_json = box.get_json
            reads = []
            def read_once(key):
                if key.startswith("work-prod-kingdee--actor--"):
                    reads.append(key)
                    if len(reads) > 1:
                        return {}
                return get_json(key)
            with monkeypatch.context() as patch:
                patch.setattr(box, "get_json", read_once)
                finished = s.tool(pat, "app_confirm_action", args)
            assert len(reads) == 1
        else:
            finished = s.tool(pat, "app_confirm_action", args)
        assert calls[-1] == ("/prod/record?api_key=shared-prod", {"application": "shared-prod"}, actor + "-identity")
        assert finished["receipt"]["raw_body"]["auth"] == actor + "-identity" and not finished["goal_met"]
        s.tool(pat, "app_confirm_action", args, error=True)
        assert len(calls) == count + 1
    assert me("staff", "delete", "/" + cid + "?environment=prod").json()["credentials"]["prod"]["keys"] == []
    assert me("peer").json()["connectors"][0]["credentials"]["prod"]["configured"]
    box = s.app.state.templates.forge.secrets
    files = list(box.root.glob("work-*--actor--*.json"))
    assert files and all("identity" not in f.read_text() for f in files)


def test_private_mcp_source_discovery_and_sealed_execution(site, external):
    s = site
    base, calls = external
    s.accounts.update_member("editor", {"roles": ["connector_admin"]})
    pat = s.create("editor", allow_admin=True)["token"]
    def manage(op, **args):
        return s.tool(pat, "connector_manage", {"op": op, **args})
    cid = manage("create_connector", connector={"slug":"accounts", "name":"财务", "allowed_hosts":["localhost"], "credential_fields":["token"]})["id"]
    configured = s.web.put("/api/connectors/"+cid, headers=bearer(s.sessions["editor"]), json={"credentials":{"test":{"token":"source-identity"}}})
    assert configured.status_code == 200
    source = {"connector_slug":"accounts", "name": "accounting", "url": base + "/source", "headers": {"X-Application": "registered-app"},
              "auth_schema": [{"key": "token", "header": "X-Token"}]}
    deferred = manage("register_mcp_source", source={**source, "sync": False})
    assert not deferred["tools"] and not calls
    registered = manage("register_mcp_source", source=source)
    assert [t["name"] for t in registered["tools"]] == ["inspect"]
    listed = manage("inspect_mcp_source", source={"name": "accounting", "query": "insp", "limit": 1})
    assert listed["matched_count"] == 1 and listed["tools"][0]["name"] == "inspect"
    single = manage("inspect_mcp_source", source={"name": "accounting", "tool_name": "inspect"})
    assert single["tool"] == registered["tools"][0] and "source-identity" not in str(single)
    assert "source-identity" not in str(registered) and registered["config"]["headers"] == {"X-Application":"registered-app"}
    mcp = s.app.state.harness.mcp
    assert not mcp.catalog("staff")
    assert s.web.post("/api/mcp/subscriptions", headers=bearer(s.sessions["staff"]), json={"service": "accounting"}).status_code >= 400
    assert not mcp.freeze("staff", work_tools=["mcp__accounting__inspect"])["tools"]
    assert manage("register_mcp_source", source={"name": "accounting", "url": source["url"]})["tools"] == registered["tools"]
    cap = {"name": "inspect", "kind": "capture", "driver": "mcp_sealed", "default_output_file": "record.json",
           "spec": {"service": "accounting", "capture": "inspect", "mcp_arg_map": {"request_type": "lookup"}}}
    saved = manage("save", connector_id=cid, capability=cap)
    assert saved["capabilities"][0]["driver"] == "mcp_sealed"
    assert saved["capabilities"][0]["target"] == "accounting.inspect"
    result = s.tool(pat, "app_admin_action", {"op": "test", "connector_id": cid, "name": "accounts.inspect",
                    "preview_digest": saved["capabilities"][0]["preview_digest"]})
    assert result["trial"]["result"]["structuredContent"]["doc"] == "ok"
    assert "source-identity" in str(result["trial"]["result"])
    assert calls[-1][1]["method"] == "tools/call" and calls[-1][2] == "source-identity"


def test_mcp_probe_batch_and_bind_use_test_environment_and_current_draft(site, external):
    s = site
    base, calls = external
    pat = s.create("editor", allow_admin=True)["token"]
    system = {"slug": "reports", "name": "账务", "allowed_hosts": ["localhost"],
              "base_url_test": base + "/test", "base_url_prod": base + "/prod"}
    created = s.tool(pat, "connector_manage", {"op": "create_connector", "connector": system})
    ref = {"connector_id": created["id"]}
    raw = {"ok": False, "status": "failed", "items": []}
    probe = s.tool(pat, "connector_manage", {**ref, "op": "probe", "probe": {
        "mode": "http", "endpoint": "query", "method": "POST", "body": raw,
    }})["probe"]
    assert probe["result"]["echo"] == raw and probe["ephemeral"]
    assert not s.tool(pat, "connector_manage", {**ref, "op": "get"})["capabilities"]
    cap = {"name": "lookup", "title": "查账", "kind": "capture", "driver": "http_declarative",
           "default_output_file": "report.json", "spec": {"endpoint": "lookup", "method": "GET"}}
    batch = {**ref, "op": "batch_save", "capabilities": [cap, {"name": "unfinished"}]}
    saved = s.tool(pat, "connector_manage", batch)
    assert saved["batch"]["saved_count"] == saved["batch"]["failed_count"] == 1
    assert len(calls) == 1
    template = s.tool(pat, "template_draft", {"op": "create", "title": "查账"})
    draft = {**BODY, "kind": "closed_report", "slots": [BODY["slots"][0]],
             "routes": [{"id": "standard", "steps": ["file"], "label": "正常"}]}
    draft = s.tool(pat, "template_draft", {"op": "save", "template_id": template["id"],
                                           "draft_no": template["draft_no"], "draft": draft})
    bind = {**ref, "op": "bind", "template_id": template["id"], "draft_no": draft["draft_no"],
            "step": "file", "capability_name": "lookup"}
    assert "试跑" in s.tool(pat, "connector_manage", bind, error=True)
    checked = s.tool(pat, "connector_manage", {**batch, "capabilities": [cap], "test_readonly": True})
    assert checked["batch"]["saved"][0]["verified_at"]
    copy = {**ref, "op": "save", "capability": {"clone_from": "lookup", "name": "lookup_v2",
                                                 "spec": {"endpoint": "lookup/v2"}}}
    cloned = s.tool(pat, "connector_manage", copy)
    assert cloned["needs_test"] and "spec.endpoint" in cloned["changed_fields"]
    tools = {t["name"]: t for t in cloned["capabilities"]}
    assert tools["reports.lookup"]["verified_at"] and not tools["reports.lookup_v2"]["verified_at"]
    assert "spec" not in tools["reports.lookup_v2"]
    assert tools["reports.lookup_v2"]["driver"] == "http_declarative"
    assert tools["reports.lookup_v2"]["target"] == "GET lookup/v2"
    s.tool(pat, "connector_manage", copy, error=True)
    assert [path for path, _, _ in calls] == ["/test/query", "/test/lookup"]
    bound = s.tool(pat, "connector_manage", bind)
    assert "reports.lookup" in str(bound["draft"]["slots"]) and "forged_handlers" not in bound["draft"]
    s.tool(pat, "connector_manage", bind, error=True)
    s.accounts.update_member("editor", {"roles": ["connector_admin"]})
    assert "模板管理权限" in s.tool(pat, "connector_manage", {**bind, "draft_no": bound["draft_no"]}, error=True)


def test_opt_in_strict_card_requires_web_approval_for_this_pat(tmp_path, backend):
    s = Site(tmp_path, strict=True)
    pat = s.create("staff")["token"]
    order = s.tool(pat, "open_order", {"kind": BODY["kind"], "intent": "留档"})
    ref = {"kind": order["kind"], "order_id": order["order_id"]}
    order = s.tool(pat, "submit_step", {**ref, "step": "file", "files": [{"filename": "brief.md", "content_text": "交付原件"}]})
    args = {**ref, "step": "file", "op": "confirm", "revision": order["revision"]}
    assert "本人" in s.tool(pat, "app_order_control", args, error=True)
    key = s.authorize("staff", pat, "app_order_control", args)
    other = s.create("staff")["token"]
    assert s.tool(other, "app_order_control", args, key=key)["needs_pairing"]
    s.tool(pat, "app_order_control", args, key=key)
    s.tool(pat, "app_order_control", args, key=key, error=True)


def test_file_limits_and_rejected_content():
    from pulla.mcp_server.orders import FILE_LIMIT, uploads

    assert (
        len(uploads([{"filename": "max", "content_text": "x" * FILE_LIMIT}])["max"])
        == FILE_LIMIT
    )
    for f in [
        {"filename": "large", "content_text": "x" * (FILE_LIMIT + 1)},
        {"filename": "wrong", "content_base64": "??"},
        {"filename": "both", "content_base64": "Zg==", "content_text": "f"},
    ]:
        with pytest.raises(ValueError):
            uploads([f])


def test_mcp_nested_order_spawn_attach_and_parent_lit(site):
    from test_sub_orders import declaration, opening
    s = site
    w = s.app.state.work
    for kind, child in [("sub_leaf", None), ("sub_root", "sub_leaf")]:
        w.registry.register(load_pack(declaration(kind, child, tail=bool(child))))
    parent = opening(w, "sub_root", actor="owner")
    token = s.create("owner")["token"]
    child = s.tool(token, "open_sub_order", {"kind": "sub_root", "order_id": parent, "step": "part"})
    assert child["parent_chain"][0]["order_id"] == parent
    assert "sub_leaf" in child["web_url"]
    result = s.tool(token, "submit_step", {"kind": "sub_leaf", "order_id": child["order_id"], "step": "file",
        "files": [{"filename": "report.txt", "content_text": "final"}]})
    assert result["goal_met"] and result["parent_lit"]["order_id"] == parent
    assert "后续" in result["parent_lit"]["next"] and parent in result["parent_lit"]["web_url"]
    second = opening(w, "sub_root", actor="owner")
    attached = s.tool(token, "attach_sub_order", {"kind": "sub_root", "order_id": second, "step": "part", "child_order_id": child["order_id"]})
    assert attached["steps"][0]["sub_order"]["mode"] == "attached"
    assert attached["steps"][0]["files"][0]["filename"] == "report.txt"
    assert s.tool(token, "open_sub_order", {"kind": "sub_root", "order_id": second, "step": "part"}, error=True)
    revision = attached["steps"][0]["sub_order"]["revision"]
    snapshot_args = {"kind": "sub_leaf", "order_id": child["order_id"], "revision": revision, "filename": "report.txt"}
    snapshot = s.tool(token, "get_order", snapshot_args)
    assert not snapshot["can_write"] and not snapshot["can_approve"]
    w.redo("owner", "sub_leaf", child["order_id"], "file", "更新来源")
    snapshot = s.tool(token, "get_order", snapshot_args)
    assert snapshot["historical"] and snapshot["goal_met"] and snapshot["file"]["content_text"] == "final"
    assert f"rev={revision}" in snapshot["web_url"]


def test_mcp_order_skill_is_discovered_by_name_and_read_only_in_scope(site):
    skill = "bound-only"
    site.app.state.harness.skills.publish("editor", name=skill, title="本步参考", description="可按需读取",
                                          body="# 本步参考\n只有主动读取才能看到方法细节")
    kind = "linked_method"
    body = {**BODY, "kind": kind, "slots": [{**BODY["slots"][0], "skill": skill}, BODY["slots"][1]]}
    site.app.state.work.registry.register(load_pack(body, handlers=HandlerRegistry().register_action("record", site.effect)))
    staff, peer = [site.create(actor)["token"] for actor in ("staff", "peer")]
    card = site.tool(staff, "open_order", {"kind": kind, "intent": "办理", "request_id": "bound-method"})
    assert skill in card["current"]["linked_skills"]
    assert "只有主动读取" not in str(card)
    args = {"name": skill, "order_id": card["order_id"], "kind": kind}
    assert "只有主动读取" in site.tool(staff, "read_skill", args)["body"]
    assert site.tool(staff, "read_skill", {"name": skill}, error=True)
    assert site.tool(peer, "read_skill", args, error=True)
    assert skill not in [s["name"] for s in site.tool(staff, "list_skills")["items"]]


def test_mcp_account_skills_tools_and_boundaries(site):
    s = site
    skills = s.app.state.harness.skills
    staff = s.create("staff")["token"]
    editor = s.create("editor")["token"]

    skills.publish(
        "editor",
        name="installed-corp",
        title="对账口径",
        description="渠道对账方法说明",
        body="# 对账口径\n按自然月核对。",
        files={"references/rules.md": b"rule-1: match cents\n"},
    )
    skills.install("staff", "installed-corp")

    skills.publish(
        "editor",
        name="uninstalled-corp",
        title="未安装企业技能",
        description="不应出现在未安装账号池",
        body="# 未安装\n不可见",
    )

    skills.publish(
        "editor",
        name="disabled-corp",
        title="已停用企业技能",
        description="账号停用后不可见",
        body="# 停用\n不可见",
    )
    skills.install("staff", "disabled-corp")
    skills.set_enabled("staff", "disabled-corp", False)

    skills.save_personal(
        "staff",
        name="my-method",
        title="我的核对法",
        description="个人核对步骤",
        body="# 我的核对法\n先查差异。",
    )
    skills.save_personal(
        "staff",
        name="my-disabled",
        title="停用个人技能",
        description="停用后不可见",
        body="# 停用个人\n不可见",
    )
    skills.set_enabled("staff", "my-disabled", False)

    skills.save_personal(
        "editor",
        name="editor-only",
        title="他人个人技能",
        description="其他账号私有",
        body="# 他人私有\n不可见",
    )
    skills.submit("editor", "editor-only", note="待审投稿")

    listed = s.tool(staff, "list_skills")
    assert listed["scope"] == "account_pool"
    names = {item["name"] for item in listed["items"]}
    assert {"installed-corp", "my-method"} <= names
    for forbidden in ("uninstalled-corp", "disabled-corp", "my-disabled", "editor-only"):
        assert forbidden not in names

    # prompts/list must match the exact same account-pool boundary.
    prompt_names = {
        p["name"] for p in s.rpc(staff, "prompts/list").json()["result"]["prompts"]
    }
    assert "skill:installed-corp" in prompt_names and "skill:my-method" in prompt_names
    for forbidden in ("uninstalled-corp", "disabled-corp", "my-disabled", "editor-only"):
        assert f"skill:{forbidden}" not in prompt_names

    # Query and source filters.
    filtered = s.tool(staff, "list_skills", {"query": "对账", "source": "enterprise"})
    assert [i["name"] for i in filtered["items"]] == ["installed-corp"]
    assert filtered["items"][0]["file_count"] == 1

    # Read skill body + record usage (with readable order association).
    order = s.tool(staff, "open_order", {"kind": BODY["kind"], "intent": "技能联动"})
    other_order = s.tool(editor, "open_order", {"kind": BODY["kind"], "intent": "他人单"})
    read = s.tool(
        staff,
        "read_skill",
        {"name": "installed-corp", "order_id": order["order_id"], "kind": order["kind"]},
    )
    assert read["name"] == "installed-corp" and read["source"] == "enterprise" and read["version"] == 1
    assert "按自然月核对" in read["body"]
    assert [f["path"] for f in read["files"]] == ["references/rules.md"]
    stats = {row["name"]: row for row in skills.usage_stats("staff")}
    assert stats["installed-corp"]["loads"] >= 1

    # Unauthorized order_id does not fail or leak; skill still reads cleanly.
    read_unauth_order = s.tool(
        staff,
        "read_skill",
        {"name": "my-method", "order_id": other_order["order_id"], "kind": other_order["kind"]},
    )
    assert read_unauth_order["source"] == "personal" and "先查差异" in read_unauth_order["body"]

    # Read helper file and block path traversal.
    helper = s.tool(staff, "read_skill", {"name": "installed-corp", "file": "references/rules.md"})
    assert helper["file"] == "references/rules.md" and "match cents" in helper["content"]
    assert s.tool(staff, "read_skill", {"name": "installed-corp", "file": "../SKILL.md"}, error=True)

    # Reading any skill outside the enabled account pool is rejected.
    for forbidden in ("uninstalled-corp", "disabled-corp", "my-disabled", "editor-only"):
        err = s.tool(staff, "read_skill", {"name": forbidden}, error=True)
        assert "找不到本账号技能池中的该技能" in err

    from pulla.harness.chat import ChatHandler
    sid = s.app.state.harness.sessions.create("staff")["id"]
    handler = ChatHandler(actor="staff", skills=skills, workspace=s.app.state.harness.sessions.workspace("staff", sid))
    assert handler.handle("ReadSkill", {"name": "对账口径"})["name"] == "installed-corp"
    assert s.tool(staff, "read_skill", {"name": "对账口径", "file": "references/rules.md"}) == helper
    for hidden in ("未安装企业技能", "已停用企业技能", "他人个人技能"):
        assert s.tool(staff, "read_skill", {"name": hidden}, error=True)
        assert "error" in handler.handle("ReadSkill", {"name": hidden})
    skills.save_personal("staff", name="my-other", title="对账口径", description="同名", body="# 对账口径\n另一个。")
    for error in (s.tool(staff, "read_skill", {"name": "对账口径"}, error=True),
                  handler.handle("ReadSkill", {"name": "对账口径"})["error"]):
        assert "my-other" in error and "installed-corp" in error
    assert s.tool(staff, "read_skill", {"name": "installed-corp"})["body"] == read["body"]


def test_mcp_delivery_receipt_and_delivery_states(site):
    import hashlib

    s = site
    pat = s.create("staff")["token"]
    opened = s.tool(pat, "open_order", {"kind": BODY["kind"], "intent": "回执校验测试"})
    assert opened["delivery_state"] == "in_progress"
    ref = {"kind": opened["kind"], "order_id": opened["order_id"]}

    content = "渠道,金额(分)\nA,900\n"
    raw = content.encode("utf-8")
    submitted = s.tool(
        pat,
        "submit_step",
        {**ref, "step": "file", "files": [{"filename": "brief.md", "content_text": content}]},
    )
    assert submitted["delivery_state"] == "waiting_confirm"
    receipt = submitted["submitted_receipt"]
    assert receipt["step"] == "file"
    assert receipt["revision"] == submitted["revision"]
    assert receipt["provenance"] == "self_reported"
    assert receipt["files"] == [
        {
            "filename": "brief.md",
            "size": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
        }
    ]
    assert "SHA-256" in receipt["verified_note"]
    assert submitted["steps"][0]["files"][0]["size"] == len(raw)

    confirmed = s.tool(
        pat,
        "app_order_control",
        {**ref, "step": "file", "op": "confirm", "revision": submitted["revision"]},
    )
    assert confirmed["delivery_state"] == "in_progress"

    prepared = s.tool(pat, "prepare_action", {**ref, "step": "record", "proposal": {"note": "450"}})
    assert prepared["delivery_state"] == "waiting_confirm"
    assert prepared["preview"]["order_revision"] == prepared["revision"]

    s.effect.delayed = True
    frozen = s.tool(
        pat,
        "app_confirm_action",
        {
            **ref,
            "step": "record",
            "op": "confirm",
            "revision": prepared["revision"],
            "preview_digest": prepared["preview"]["preview_digest"],
        },
    )
    assert frozen["delivery_state"] == "frozen"

    done = s.tool(
        pat,
        "reconcile_action",
        {**ref, "step": "record", "request_id": frozen["frozen"]["request"]},
    )
    assert not done["goal_met"] and done["receipt"]["kind"] == "action"
    original = done["receipt"]
    file = next(f for f in original["files"] if f["sha256"] == original["sha256"])
    retrieved = s.tool(pat, "get_order", {**ref, "filename": file["filename"], "sha256": file["sha256"], "offset": 0})
    assert retrieved["file"]["sha256"] == original["sha256"]
    assert retrieved["file"]["filename"] == file["filename"] and retrieved["file"]["text"]
    assert not retrieved["goal_met"]
    kept = s.tool(pat, "submit_step", {**ref, "step": "record", "receipt_ids": [original["receipt_id"]], "keep_open": True})
    assert kept["steps"][-1]["step_open"] and not kept["goal_met"]
    assert "revision" in s.tool(pat, "submit_step", {**ref, "step": "record"}, error=True)
    finish = {**ref, "step": "record", "summary": "已核对回执", "revision": kept["revision"]}
    done = s.tool(pat, "submit_step", finish)
    assert done["delivery_state"] == "archived" and done["goal_met"] and len(s.effect.receipts) == 1
    assert done["steps"][-1]["receipt_ids"] == [original["receipt_id"]]
    s.tool(pat, "submit_step", finish, error=True)


def test_mcp_skill_same_name_consistency_personal_protection_and_web_url(site):
    s = site
    skills = s.app.state.harness.skills
    staff = s.create("staff")["token"]

    # 1. Personal skill exists with non-empty body.
    skills.save_personal("staff", name="shared-sop", title="我的旧稿", body="# 个人原稿\n保留这段内容。")

    # 2. Enterprise publishes same-name non-mandatory v1; ordinary install must refuse silent overwrite.
    skills.publish("editor", name="shared-sop", title="企业规范 v1", body="# 企业 v1\n官方标准。", mandatory=False)
    with pytest.raises(Exception, match="个人原稿"):
        skills.install("staff", "shared-sop")
    # Personal body must still be untouched!
    assert "保留这段内容" in skills.detail("staff", "shared-sop")["body"]

    # 3. Enterprise turns mandatory on (v2) -> mandatory enterprise wins across inventory, MCP list, MCP read, and prompts/get.
    skills.publish("editor", name="shared-sop", title="企业强推 v2", body="# 企业 v2\n强制生效版本。", mandatory=True)
    listed = s.tool(staff, "list_skills")
    assert listed["web_url"].endswith("/me/capabilities")
    entry = next(i for i in listed["items"] if i["name"] == "shared-sop")
    assert entry["source"] == "enterprise" and entry["version"] == 2

    read = s.tool(staff, "read_skill", {"name": "shared-sop"})
    assert read["source"] == "enterprise" and read["version"] == 2 and read["mandatory"] is True
    assert read.get("has_shadowed_personal") is True
    assert "强制生效版本" in read["body"]

    prompt_res = s.rpc(staff, "prompts/get", {"name": "skill:shared-sop"}).json()["result"]
    assert "强制生效版本" in prompt_res["messages"][0]["content"]["text"]

    # 4. Turning mandatory off restores the untouched personal draft!
    skills.set_mandatory("editor", "shared-sop", False)
    restored = s.tool(staff, "read_skill", {"name": "shared-sop"})
    assert restored["source"] == "personal" and "保留这段内容" in restored["body"]

    # 5. Explicit overwrite_personal=True replaces personal with enterprise v2.
    skills.install("staff", "shared-sop", overwrite_personal=True)
    replaced = s.tool(staff, "read_skill", {"name": "shared-sop"})
    assert replaced["source"] == "enterprise" and replaced["version"] == 2


def test_connector_optimistic_lock_and_xlsx_artifact_preview(site):
    import io
    import openpyxl

    s = site
    s.accounts.update_member("editor", {"roles": ["connector_admin"]})
    connectors = s.app.state.templates.connectors
    created = connectors.save_system(
        "editor",
        {"slug": "optlock", "name": "并发测试系统", "allowed_hosts": ["api.example.com"], "credential_fields": ["key"]},
    )
    stale_ts = created["updated_at"]
    updated = connectors.save_system(
        "editor",
        {"name": "并发测试系统 v2", "expected_updated_at": stale_ts},
        created["id"],
    )
    assert updated["name"] == "并发测试系统 v2"
    with pytest.raises(Exception, match="已被其他窗口更新"):
        connectors.save_system(
            "editor",
            {"name": "旧窗口覆盖", "expected_updated_at": stale_ts},
            created["id"],
        )

    cap = connectors.save_cap(
        "editor",
        created["id"],
        {
            "name": "ping",
            "title": "探活",
            "kind": "capture",
            "driver": "http_declarative",
            "default_output_file": "ping.json",
            "spec": {"endpoint": "https://api.example.com/ping", "method": "GET"},
        },
    )
    stale_cap_ts = cap["updated_at"]
    cap2 = connectors.save_cap(
        "editor",
        created["id"],
        {
            "name": "ping",
            "title": "探活 v2",
            "kind": "capture",
            "driver": "http_declarative",
            "default_output_file": "ping.json",
            "spec": {"endpoint": "https://api.example.com/ping", "method": "GET"},
            "expected_updated_at": stale_cap_ts,
        },
    )
    assert cap2["title"] == "探活 v2"
    with pytest.raises(Exception, match="已被其他窗口更新"):
        connectors.save_cap(
            "editor",
            created["id"],
            {
                "name": "ping",
                "title": "旧窗口覆盖能力",
                "kind": "capture",
                "driver": "http_declarative",
                "default_output_file": "ping.json",
                "spec": {"endpoint": "https://api.example.com/ping", "method": "GET"},
                "expected_updated_at": stale_cap_ts,
            },
        )

    # Bounded read-only Excel (.xlsx) artifact preview via work artifact text endpoint.
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "汇总"
    ws.append(["项目", "金额"])
    ws.append(["渠道A", 900])
    ws2 = wb.create_sheet("明细")
    ws2.append(["单号", "状态"])
    ws2.append(["ORD-1", "已核"])
    buf = io.BytesIO()
    wb.save(buf)

    decl = {
        "kind": "excel_preview_test",
        "title": "表格预览",
        "slots": [{"id": "sheet", "kind": "delivery", "label": "表格", "description": "提交表格", "expected_files": ["*.xlsx"]}],
        "routes": [{"id": "full", "label": "归档", "steps": ["sheet"]}],
    }
    s.app.state.work.registry.register(load_pack(decl))
    oid = s.app.state.work.open("staff", "excel_preview_test", "预览测试", {"route": "full", "goal": "full"}, approved_goal="full")["order_id"]
    s.app.state.work.put("staff", "excel_preview_test", oid, "sheet", uploads={"report.xlsx": buf.getvalue()})
    view = s.app.state.work.read("staff", "excel_preview_test", oid)
    sha = view["steps"][0]["files"][0]["sha256"]
    page0 = s.app.state.work.read_artifact_text("staff", "excel_preview_test", oid, sha, sheet=0)
    assert page0["kind"] == "table" and page0["sheets"] == ["汇总", "明细"] and page0["sheet"] == "汇总"
    assert page0["rows"] == [["项目", "金额"], ["渠道A", "900"]] and page0["formula_cached_values"] is True
    page1 = s.app.state.work.read_artifact_text("staff", "excel_preview_test", oid, sha, sheet=1)
    assert page1["sheet"] == "明细" and page1["rows"][1] == ["ORD-1", "已核"]
    file = s.tool(s.create("staff")["token"], "get_order", {
        "order_id": oid, "filename": "report.xlsx", "sha256": sha, "sheet": 1,
    })["file"]
    assert file["sheet"] == "明细" and file["rows"] == page1["rows"] and not file["binary"]


def test_mcp_sheet_window_and_compact_original(site):
    from test_resultflow_v4 import workbook

    staff = site.create("staff")["token"]
    order = site.tool(staff, "open_order", {"kind": BODY["kind"], "intent": "查看原表"})
    ref = {"kind": order["kind"], "order_id": order["order_id"]}
    body = workbook()
    encoded = base64.b64encode(body).decode()
    site.tool(staff, "submit_step", {**ref, "step": "file", "files": [
        {"filename": "brief.md", "content_text": "记录"},
        {"filename": "bank.xlsx", "content_base64": encoded}]})
    args = {**ref, "filename": "bank.xlsx", "sha256": hashlib.sha256(body).hexdigest(), "compact": True}
    page = site.tool(staff, "get_order", {**args, "sheet": 1})
    assert page["compact"] and page["file"]["representation"] == "preview"
    assert page["file"]["next_offset"] == 201 and page["file"]["next_column"] == 40
    tail = site.tool(staff, "get_order", {**args, "sheet": 1, "column": 40, "find": "TX-205"})["file"]
    assert tail["rows"] == [["Ref 205"]] and tail["row_numbers"] == [205]
    original = site.tool(staff, "get_order", args)["file"]
    assert original["content_base64"] == encoded and original["sha256"] == args["sha256"]


def test_web_and_mcp_share_partial_read_results(site):
    from test_resultflow_v4 import source_pack

    pack = source_pack()
    site.app.state.work.registry.register(pack)
    token = site.create("staff")["token"]
    opened = site.tool(token, "open_order", {"kind": pack.kind, "intent": "核对三个来源"})
    oid = opened["order_id"]
    reads = opened["steps"][0]["ready_reads"]
    reads[1]["proposal"] = {"unavailable": True}
    response = site.web.post(f"/api/work/{pack.kind}/{oid}/steps/proof/capture",
                             headers=bearer(site.sessions["staff"]),
                             json={"revision": opened["revision"], "reads": reads})
    assert response.status_code == 200, response.text
    partial = response.json()
    assert partial["read_results"][1] == {"handler": "erp", "error": "source offline"}
    view = site.tool(token, "get_order", {"order_id": oid, "compact": True})
    assert view["current"]["unread_sources"] == ["erp"]
    assert len(view["current"]["received"]) == 2
    ref = {"order_id": oid, "step": "proof"}
    filled = site.tool(token, "submit_step", {**ref, "revision": view["revision"], "reads": [{"handler": "erp"}]})
    [item] = filled["read_results"]
    assert item["receipt_id"] in filled["current"]["received"] and not filled["current"]["unread_sources"]
    done = site.tool(token, "submit_step", {**ref, "revision": filled["revision"],
                     "receipt_ids": filled["current"]["received"], "summary": "ERP 报错，保留三方原件"})
    assert done["goal_met"] and len(done["result_sources"]) == 3 and done["external_attempt_count"] == 0
    redo = site.tool(token, "app_order_control", {**ref, "op": "redo", "revision": done["revision"]})
    assert not redo["current"]["received"]
    assert set(redo["current"]["unread_sources"]) == {r["handler"] for r in reads}
    assert len(redo["steps"][0]["ready_reads"]) == 3
    assert all(r["stale_upstream"] for r in redo["steps"][0]["receipts"])


def test_failed_read_does_not_trigger_a_second_default_query(site):
    from test_resultflow_v4 import source_pack

    pack = source_pack(names=("erp",))
    work = site.app.state.work
    work.registry.register(pack)
    opened = work.open("staff", pack.kind, "核对指定编号", {"goal": "full"}, approved_goal="full")
    token = site.create("staff")["token"]
    failed = site.tool(token, "submit_step", {
        "order_id": opened["order_id"], "step": "proof", "revision": opened["revision"],
        "reads": [{"handler": "erp", "proposal": {"unavailable": True}}],
    })
    assert failed["read_results"][0]["error"] == "source offline"
    assert not failed["current"]["received"] and failed["revision"] == opened["revision"]
    response = site.web.post(f"/api/work/{pack.kind}/{opened['order_id']}/steps/proof/capture",
                             headers=bearer(site.sessions["staff"]),
                             json={"revision": opened["revision"],
                                   "reads": [{"handler": "erp", "proposal": {"unavailable": True}}]})
    assert response.status_code == 200 and not response.json()["steps"][0]["receipts"]
