"""The wire response, selection and delivery are three separate facts."""
import base64
import hashlib
import json
from io import BytesIO
from urllib.error import HTTPError
from http.client import IncompleteRead
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace

import pytest
from receipt_support import adopt
from test_connector_binary_and_signing import work_order
from test_multi_cap_step_guidance_and_admin_chat import _EchoAction, _EchoCapture, _multi_cap_pack

from pulla.executor.surface import EngineSurface
from pulla.harness.adapter import HarnessAdapter
from pulla.harness.prompts import work_context_block
from pulla.mcp.client import ConnectorHub, HttpConnection, StaticConnection, StaticConnector
from pulla.sdkhost.tools import _as_result
from pulla.templates.service import draft_diff
from pulla.work.ledger import Ledger, markdown
from pulla.work.pack import ActionResult
from pulla.work.errors import Conflict, ModifiedReceipt, StaleReceipt
from pulla.work.sealed_runner import SealedHandler
from pulla.work.service import Registry, WorkService


@pytest.fixture(scope="module")
def wire():
    calls = []
    responses = {
        200: ('  {"ok":false, "status":"pending", "error":"库存不足", "request_id":"vendor", '
              '"access_token":"tok_12345678901234567890123456789012", '
              '"Result":{"ResponseStatus":{"IsSuccess":false}}}  \n'.encode(), "application/json"),
        202: (b'{"job":"running"}', "application/json"),
        204: (b"", "text/plain"),
        400: ('{"msg":"参数错"}'.encode(), "application/json"),
        403: (b"<p>forbidden</p>", "text/html"),
        404: (b"missing", "application/json"),
        409: (b'{"version":"v1","conflict":true}', "application/json"),
        500: (bytes([255, 0, 12, 200]), "application/octet-stream"),
        503: (b'{"ok":true,"message":"original"}', "application/json"),
    }

    class Server(BaseHTTPRequestHandler):
        def do_GET(self):
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            status = int(self.path.split("?")[0][1:])
            calls.append(status)
            body, mime = responses[status]
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.end_headers()
            self.wfile.write(body)

        do_POST = do_GET

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Server) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", responses, calls
        finally:
            server.shutdown()
            thread.join()


def service(tmp_path, base, status, kind="capture", *, delivery=False, outputs=None):
    phase = "execute" if kind == "action" else "capture"
    handler = SealedHandler({"kind": kind, "driver": "http_declarative",
                             "allowed_hosts": ["127.0.0.1"], "allow_insecure_http": True,
                             "test": {phase: f"{base}/{status}", "reconcile": base + "/403"}},
                            environment="test", secrets=None, mcp=None)
    return work_order(tmp_path, handler, outputs or ["receipt.json"], delivery=delivery)


@pytest.mark.parametrize("kind", ["capture", "action"])
@pytest.mark.parametrize("status", [200, 202, 204, 400, 403, 404, 409, 500])
def test_every_http_response_is_a_record_not_delivery(tmp_path, wire, kind, status):
    base, responses, calls = wire
    svc, args = service(tmp_path, base, status, kind, outputs=["any_file"])
    body, _ = responses[status]
    step = (*args, "download")
    count = len(calls)
    if kind == "capture":
        result = svc.capture(*args, "download")
        assert svc.read(*args)["revision"] == result["revision"]
    else:
        preview = svc.prepare_action(*step, {})
        result = svc.submit_action(*step, token=preview["token"], user_confirmed=True)
        assert result["receipt"] == result["steps"][0]["receipts"][0]
        assert result["external_unadopted_count"] == 1 and result["external_write_count"] == 0
        with pytest.raises(Conflict, match="重复"):
            svc.prepare_action(*step, {})
    assert calls[count:] == [status]
    row = result["steps"][0]
    assert not result["goal_met"] and not result["frozen"] and row["state"] == "todo" and not row["files"]
    receipt, = row["receipts"]
    assert receipt["http_status"] == status and not receipt["adopted"]
    sha = hashlib.sha256(body).hexdigest()
    assert receipt["sha256"] == sha and svc.get_artifact(*args, sha) == body
    try:
        expected = json.loads(body)
    except ValueError:
        expected = base64.b64encode(body).decode() if status == 500 else body.decode()
    assert receipt["raw_body"] == expected
    if status == 200:
        assert expected["access_token"] in work_context_block(result)
    assert any(e["action"] == "receipt_recorded" for e in svc.history(*args))
    if kind == "action" and status == 202:
        result = svc.reconcile(*step)
        assert result["receipt"]["http_status"] == 403 and not result["frozen"]
        assert len(result["steps"][0]["receipts"]) == 2 and calls[count:] == [202, 403]
    final = adopt(svc, "alice", result)
    assert final["goal_met"] and final["steps"][0]["receipts"][-1]["adopted"]
    assert final["steps"][0]["provenance"] == "system_issued"
    assert final["external_write_count"] == int(kind == "action")


def test_adopted_write_status_is_visible_without_changing_authored_summary(tmp_path, wire):
    svc, args = service(tmp_path, wire[0], 503, "action", outputs=["any_file"])
    step = (*args, "download")
    preview = svc.prepare_action(*step, {})
    receipt = svc.submit_action(*step, token=preview["token"], user_confirmed=True)["receipt"]
    assert receipt["raw_body"] == {"ok": True, "message": "original"}
    # A separate unselected HTTP 403 must not change the adopted receipt's summary.
    assert svc.reconcile(*step)["receipt"]["http_status"] == 403
    done = svc.complete_step(*step, receipt_ids=[receipt["receipt_id"]], summary="保留原文待核实")
    assert done["goal_met"] and done["external_write_count"] == 1
    row = done["steps"][0]
    assert row["summary"] == "保留原文待核实" and row["receipt_summary"] == "保留原文待核实 · HTTP 503"
    archived = Ledger(svc, svc.access).archived(*args)
    assert archived["result_summary"] == row["receipt_summary"]
    assert "已采纳外部写入回执 · HTTP 503" in markdown(archived)
    assert "HTTP 403" not in markdown(archived)


@pytest.mark.parametrize("body", [{"holds": []}, {"status": "failed", "items": []},
                                  {"data": {"ok": False, "rows": []}}, [], None, False,
                                  {"_files": "vendor", "content": [{"type": ["unrecognized"]}]}])
def test_query_payload_is_opaque(tmp_path, wire, body):
    base, responses, _ = wire
    responses[201] = (json.dumps(body).encode(), "application/json")
    svc, args = service(tmp_path, base, 201)
    result = svc.capture(*args, "download")
    assert result["receipt"]["raw_body"] == body and not result["goal_met"]
    done = svc.put(*args, "download", files=result["receipt"]["files"])
    assert done["goal_met"] and done["steps"][0]["provenance"] == "system_issued"


@pytest.mark.parametrize("body", [b'{"ratio":NaN}', b'{"x":1,"x":2}', b'{"id":9007199254740993}',
                                  b'{"total":0.1234567890123456789}', b'{"x":1e9999999999999999999999}'])
def test_lossy_json_projection_keeps_wire_text(tmp_path, wire, body):
    base, responses, _ = wire
    responses[206] = (body, "application/json")
    svc, args = service(tmp_path, base, 206)
    receipt = svc.capture(*args, "download")["receipt"]
    assert receipt["raw_body"] == body.decode()
    assert svc.get_artifact(*args, receipt["sha256"]) == responses[206][0]


def test_opening_context_includes_the_entire_reply(tmp_path, wire):
    base, responses, _ = wire
    text = "a" * 13000 + "末尾标记"
    responses[203] = (text.encode(), "text/plain")
    svc, args = service(tmp_path, base, 203)
    view = svc.capture(*args, "download")
    raw, = view["steps"][0]["receipts"]
    context = work_context_block(view)
    assert text in context and raw["receipt_id"] in context and raw["sha256"] in context
    assert not view["goal_met"] and not view["steps"][0]["files"]


def test_modified_needs_confirmation_and_preserves_both_files(tmp_path, wire):
    svc, args = service(tmp_path, wire[0], 400)
    view = svc.capture(*args, "download")
    opts = dict(uploads={"receipt.json": b"corrected"}, revision=view["revision"])
    with pytest.raises(ModifiedReceipt) as exc:
        svc.put(*args, "download", **opts)
    assert exc.value.code == "receipt_modified_confirm_required"
    svc.put(*args, "download", **opts, confirm_modified_receipt=True, modification_note="加注")
    done = svc.read(*args)
    row = done["steps"][0]
    assert done["goal_met"] and row["receipt_modified"] and row["provenance"] == "modified_receipt"
    assert row["modification_note"] == "加注" and row["original_receipt_ids"] == [view["receipt"]["receipt_id"]]
    assert svc.get_artifact(*args, row["receipts"][0]["sha256"]) == wire[1][400][0]
    assert svc.get_artifact(*args, row["files"][0]["sha256"]) == b"corrected"


@pytest.mark.parametrize("outcome", ["confirmed_done", "confirmed_not_applied"])
def test_manual_resolution_keeps_prior_open_evidence(tmp_path, outcome):
    write = _EchoAction("erp")
    pack = _multi_cap_pack(_EchoCapture("read"), write, _EchoAction("notify"))
    work = WorkService(tmp_path, Registry([pack]))
    oid = work.open("alice", pack.kind, "test", {"goal": "full"}, approved_goal="full")["order_id"]
    step = ("alice", pack.kind, oid, "sync")
    before = adopt(work, "alice", work.capture(*step, handler_name="srm.read"), keep_open=True)["steps"][0]

    def timeout(*args, **kwargs):
        raise TimeoutError

    write.execute = timeout
    prev = work.prepare_action(*step, {"item": "sku"}, handler_name="srm.sku_upsert", keep_open=True)
    frozen = work.submit_action(*step, token=prev["token"], user_confirmed=True, keep_open=True)
    assert frozen["frozen"] and len(frozen["steps"][0]["receipts"]) == 1
    result = work.resolve_pending(*step, outcome=outcome, note="人工核对 ERP 后台")
    row = result["steps"][0]
    assert row["step_open"] and not result["frozen"] and not result["goal_met"] and not row.get("confirmed_by")
    assert row["executions"][:1] == before["executions"] and all(f in row["files"] for f in before["files"])
    if outcome == "confirmed_done":
        assert row["executions"][-1]["provenance"] == "manual_verified"
    else:
        assert row["files"] == before["files"] and row["executions"] == before["executions"]
    prev = work.prepare_action(*step, {"item": "notify"}, handler_name="srm.notify")
    final = adopt(work, "alice", work.submit_action(*step, token=prev["token"], user_confirmed=True))
    assert final["steps"][0]["state"] == "done" and len(final["steps"][0]["executions"]) == len(row["executions"]) + 1
    if outcome == "confirmed_done":
        verified = final["steps"][0]["verification"]
        assert verified["request_id"] == row["executions"][-1]["request_id"]
        assert verified["note"] == "人工核对 ERP 后台"

@pytest.mark.parametrize("kind", ["action", "capture"])
def test_mcp_multi_part_error_is_an_ordinary_reply(tmp_path, kind):
    payload = {"isError": True, "content": [{"type": "text", "text": "原文" * 500},
                                           {"type": "text", "text": "原样保留"}],
               "structuredContent": {"ok": False, "delivery_token": "d" * 64}}
    conn = StaticConnection(results={"submit": payload})
    record = {"name": "erp", "status": "published", "transport": "http", "config": {},
              "tools": [{"name": "submit", "readonly": kind == "capture", "seal_for_work": True}]}
    mcp = SimpleNamespace(store=SimpleNamespace(get_enterprise=lambda *a, **kw: record),
                          hub=ConnectorHub({"erp": StaticConnector(conn)}))
    phase = "execute" if kind == "action" else "capture"
    handler = SealedHandler({"kind": kind, "driver": "mcp_sealed", "service": "erp", phase: "submit"},
                            environment="test", secrets=None, mcp=mcp)
    svc, args = work_order(tmp_path, handler, ["receipt.json"])
    if kind == "action":
        preview = svc.prepare_action(*args, "download", {})
        result = svc.submit_action(*args, "download", token=preview["token"], user_confirmed=True)
    else:
        result = svc.capture(*args, "download")
    assert not result["goal_met"] and not result["frozen"]
    assert result["receipt"]["raw_body"] == payload and result["receipt"]["http_status"] is None
    assert json.loads(svc.get_artifact(*args, result["receipt"]["sha256"])) == payload
    assert "原样保留" in work_context_block(result) and len(conn.calls) == 1


@pytest.mark.parametrize(("tool", "field"), [("CompleteWorkStep", "step"), ("PutWorkSlot", "slot")])
def test_agent_can_correct_after_warning_and_ledger_keeps_original(tmp_path, wire, tool, field):
    svc, args = service(tmp_path, wire[0], 409, "action")
    adapter = HarnessAdapter(EngineSurface(svc), default_kind="verify")
    prev = svc.prepare_action(*args, "download", {})
    got = svc.submit_action(*args, "download", token=prev["token"], user_confirmed=True)
    raw = got["receipt"]
    changes = {"order_id": args[2], field: "download", "receipt_ids": [raw["receipt_id"]],
               "uploads": {"receipt.json": b"supplement"}}
    warning = adapter.handle("alice", tool, changes)
    assert warning["rejected"] and warning["code"] == "receipt_modified_confirm_required"
    assert warning["view"]["revision"] == got["revision"] and not warning["view"]["goal_met"]
    accepted = adapter.handle("alice", tool, {
        **changes, "confirm_modified_receipt": True, "modification_note": "补充说明",
    })
    assert accepted["goal_met"] and accepted["steps"][0]["receipt_modified"]
    ledger = Ledger(svc, svc.access)
    archived = ledger.archived(*args)
    assert "回执被修改过" in markdown(archived) and "补充说明" in markdown(archived)
    assert ledger.artifact(*args, raw["sha256"]) == wire[1][409][0]
    assert ledger.artifact(*args, hashlib.sha256(b"supplement").hexdigest()) == b"supplement"
    assert not svc.read(*args, revision=got["revision"])["steps"][0]["files"]


def test_dispatch_is_durable_but_only_acceptance_locks_earlier_files(tmp_path, wire):
    svc, args = service(tmp_path, wire[0], 400, "action", delivery=True)
    svc.put(*args, "deliver", uploads={"invoice.pdf": b"first"})
    prev = svc.prepare_action(*args, "download", {})
    got = svc.submit_action(*args, "download", token=prev["token"], user_confirmed=True)
    svc.put(*args, "deliver", uploads={"invoice.pdf": b"updated"})
    restored = WorkService(tmp_path / "orders", svc.registry)
    row = restored.read(*args)["steps"][1]
    assert row["receipts"] == [{**got["receipt"], "stale_upstream": True,
                                "baseline_revision": got["revision"] + 1}] and not row["files"]
    with pytest.raises(Conflict, match="重复"):
        restored.prepare_action(*args, "download", {})
    with pytest.raises(StaleReceipt):
        restored.complete_step(*args, "download", receipt_ids=[got["receipt"]["receipt_id"]])
    final = restored.complete_step(*args, "download", receipt_ids=[got["receipt"]["receipt_id"]],
                                   confirm_stale_receipt=True, stale_receipt_note="已另行核对")
    assert final["external_write_count"] == 1
    with pytest.raises(Conflict, match="下游"):
        restored.redo(*args, "deliver")


def test_removed_step_keeps_received_reply_without_claiming_no_dispatch(tmp_path, wire):
    svc, args = service(tmp_path, wire[0], 400, "action", delivery=True)
    svc.put(*args, "deliver", uploads={"invoice.pdf": b"first"})
    prev = svc.prepare_action(*args, "download", {})
    raw = svc.submit_action(*args, "download", token=prev["token"], user_confirmed=True)["receipt"]
    closed = svc.close_step(*args, "download", reason="改为只交材料")
    assert "请核对历史回执" in closed["outcome"]["endpoint"]
    assert closed["closed_steps"][0]["receipts"] == [{**raw, "stale_upstream": True, "baseline_revision": closed["revision"]}]
    assert Ledger(svc, svc.access).artifact(*args, raw["sha256"]) == wire[1][400][0]


def test_only_missing_response_freezes_and_followup_body_always_releases(tmp_path, wire):
    svc, args = service(tmp_path, wire[0], 200, "action")
    handler = svc.registry.get("verify").actions["download"]
    step = (*args, "download")
    handler.execute = lambda *a, **kw: ActionResult("pending", a[2])
    handler.reconcile = lambda doc, req: ActionResult("pending", req)
    prev = svc.prepare_action(*step, {})
    frozen = svc.submit_action(*step, token=prev["token"], user_confirmed=True)
    assert frozen["frozen"] and not frozen["steps"][0]["receipts"]
    from pulla.executor.attention import focus
    assert "已尝试发送" in focus(frozen) and "已发出" not in focus(frozen)
    assert svc.reconcile(*step)["frozen"]
    handler.reconcile = lambda doc, req: ActionResult("pending", req, {"status": "pending"})
    received = svc.reconcile(*step)
    assert not received["frozen"] and not received["goal_met"]
    assert received["receipt"]["raw_body"] == {"status": "pending"}


def test_template_changed_without_editing_any_steps():
    before = {"description": "old", "routes": [{"id": "r", "steps": ["s"], "goal": "old"}]}
    after = {"description": "new", "routes": [{"id": "r", "steps": ["s"], "goal": "new"}],
             "opening_fields": [{"name": "sku", "required": True}]}
    diff = draft_diff(before, after)
    assert diff["meta"] == [
        {"field": "description", "before": "old", "after": "new"},
        {"field": "opening_fields", "before": None, "after": after["opening_fields"]},
        {"field": "routes.r.goal", "before": "old", "after": "new"},
    ]
    assert not any(diff[k] for k in ("order", "changed", "added", "removed"))


class RpcWire:
    """Real MCP session and framing, with the HTTP peer replaced at the socket boundary."""
    def __init__(self, body, status=200):
        self.body, self.status = body, status
        self.methods = []
        self.unavailable = False

    def open(self, req, **kwargs):
        request = json.loads(req.data)
        self.methods.append(request["method"])
        if self.unavailable:
            raise TimeoutError()
        if request["method"] != "tools/call":
            body = json.dumps({"id": request.get("id"), "jsonrpc": "2.0", "result": {}}).encode()
            status = 200
        else:
            status, body = self.status, self.body
        response = BytesIO(body)
        response.status = status
        response.headers = {"content-type": "application/json"}
        if status >= 400:
            raise HTTPError(req.full_url, status, "fixture", response.headers, response)
        return response


def mcp_write(tmp_path, monkeypatch, wire):
    monkeypatch.setattr("urllib.request.build_opener", lambda *args: wire)
    record = {"name": "erp", "transport": "http", "config": {}, "status": "published",
              "tools": [{"name": "submit", "readonly": False, "seal_for_work": True}]}
    source = SimpleNamespace(store=SimpleNamespace(get_enterprise=lambda *a, **kw: record),
                             hub=SimpleNamespace(open=lambda *a: HttpConnection("https://fixture.invalid", {})))
    handler = SealedHandler({"kind": "action", "driver": "mcp_sealed", "service": "erp", "execute": "submit"},
                            environment="test", secrets=None, mcp=source)
    return work_order(tmp_path, handler, ["receipt.json"])


@pytest.mark.parametrize("status,body", [
    (403, b' {"reason":"look here"} '),
    (204, b""),
    (200, b'{"jsonrpc":"2.0","id":2,"error":{"code":-32602,"message":"check","data":[false]}}'),
    (200, b'{"result":"business","error":0,"other":true}'),
    (200, b'not JSON'),
])
def test_mcp_http_wire_reply_is_not_an_unknown_dispatch(tmp_path, monkeypatch, status, body):
    peer = RpcWire(body, status)
    svc, args = mcp_write(tmp_path, monkeypatch, peer)
    prepared = svc.prepare_action(*args, "download", {})
    order = svc.submit_action(*args, "download", token=prepared["token"], user_confirmed=True)
    receipt, = order["steps"][0]["receipts"]
    assert not order["frozen"] and not order["goal_met"] and not receipt["adopted"]
    assert receipt["http_status"] == status
    assert receipt["raw_body"] == (json.loads(body) if body.strip().startswith(b"{") else body.decode())
    assert svc.get_artifact(*args, receipt["sha256"]) == body
    assert peer.methods.count("tools/call") == 1


@pytest.mark.parametrize("value", [None, False, [], 0, "", {"isError": True, "content": []}])
def test_mcp_falsy_result_is_not_coerced(tmp_path, monkeypatch, value):
    peer = RpcWire(json.dumps({"jsonrpc": "2.0", "id": 2, "result": value}).encode())
    svc, args = mcp_write(tmp_path, monkeypatch, peer)
    prepared = svc.prepare_action(*args, "download", {})
    order = svc.submit_action(*args, "download", token=prepared["token"], user_confirmed=True)
    assert json.dumps(order["receipt"]["raw_body"]) == json.dumps(value)
    assert order["receipt"]["http_status"] == peer.status
    assert svc.get_artifact(*args, order["receipt"]["sha256"]) == peer.body
    assert not order["frozen"] and not order["goal_met"]


def test_failed_handshake_can_retry_without_a_false_dispatch(tmp_path, monkeypatch):
    peer = RpcWire(b'{"reason":"returned"}')
    peer.unavailable = True
    svc, args = mcp_write(tmp_path, monkeypatch, peer)
    def submit():
        preview = svc.prepare_action(*args, "download", {})
        return svc.submit_action(*args, "download", token=preview["token"], user_confirmed=True)
    with pytest.raises(Conflict):
        submit()
    waiting = svc.read(*args)
    assert not waiting["frozen"] and not waiting["external_attempted"] and not waiting["steps"][0]["receipts"]
    assert peer.methods == ["initialize"]
    peer.unavailable = False
    assert submit()["receipt"]["raw_body"] == {"reason": "returned"}
    assert peer.methods.count("tools/call") == 1


@pytest.mark.parametrize("text", ["false", "123", '"S-20"', '{"count":2,"count":1}'])
def test_declared_plain_text_remains_text(tmp_path, wire, text):
    base, responses, _ = wire
    responses[203] = (text.encode(), "text/plain")
    svc, args = service(tmp_path, base, 203)
    receipt = svc.capture(*args, "download")["receipt"]
    assert receipt["raw_body"] == text
    assert svc.get_artifact(*args, receipt["sha256"]) == text.encode()


@pytest.mark.parametrize("size", [12_000, 56_000, 120_000])
def test_sdk_receipt_is_present_once_or_addressable_by_digest(tmp_path, wire, size):
    base, responses, _ = wire
    payload = {"blob": "x" * size, "tail": "LAST_BYTE", "rejected": True}
    responses[203] = (json.dumps(payload).encode(), "application/json")
    svc, args = service(tmp_path, base, 203)
    adapter = HarnessAdapter(EngineSurface(svc), default_kind=args[1])
    result = adapter.handle(args[0], "CaptureWorkSlot", {"order_id": args[2], "step": "download"})
    sdk = _as_result(result)
    assert not sdk.get("is_error")
    text = sdk["content"][0]["text"]
    receipt = json.loads(text)["receipt"]
    if size > 100_000:
        assert receipt["body_inline"] is False and receipt["body_json_bytes"] > size
        assert "ReadWorkFile" in receipt["read_with"] and "LAST_BYTE" not in text
    else:
        assert text.count("LAST_BYTE") == 1 and receipt["raw_body"] == payload
    page = adapter.handle(args[0], "ReadWorkFile", {"order_id": args[2], "sha256": receipt["sha256"], "offset": size-10})
    assert "LAST_BYTE" in str(page)
    raw = svc.read(*args)["steps"][0]["receipts"][0]
    query = {"order_id": args[2], "step": "download", "filename": raw["files"][0]["filename"], "offset": size-10}
    assert adapter.handle(args[0], "ReadWorkFile", query) == page
    adopt(svc, args[0], svc.read(*args))
    assert adapter.handle(args[0], "ReadWorkFile", query)["sha256"] == raw["sha256"]


def test_vendor_fields_never_create_attachments_or_overwrite_the_conclusion(tmp_path, wire):
    base, responses, _ = wire
    payload = {"summary": "厂商字段", "receipt_document": "供应商编号", "provisional": "false",
               "_files": [{"filename": "extra.txt", "content_base64": "YWJj"}], "access_token": "DEMO"}
    responses[201] = (json.dumps(payload).encode(), "application/json")
    handler = SealedHandler({"kind": "action", "driver": "http_declarative", "allowed_hosts": ["127.0.0.1"],
                             "allow_insecure_http": True, "test": {"execute": base + "/201"}},
                            environment="test", secrets=None, mcp=None)
    svc, args = work_order(tmp_path, handler, ["invoice.pdf", "list.xlsx"])
    preview = svc.prepare_action(*args, "download", {})
    receipt = svc.submit_action(*args, "download", token=preview["token"], user_confirmed=True)["receipt"]
    original, = receipt["files"]
    assert original["filename"] == "download.json" and original["type"] == "application/json"
    with pytest.raises(Conflict, match=r"download.json.*invoice.pdf.*list.xlsx"):
        svc.complete_step(*args, "download", receipt_ids=[receipt["receipt_id"]])
    done = svc.complete_step(*args, "download", receipt_ids=[receipt["receipt_id"]], summary="这句才是结论",
                             uploads={"invoice.pdf": b"invoice", "list.xlsx": b"list"})
    step = done["steps"][0]
    assert step["evidence"] == payload and step["summary"] == step["receipt_summary"] == "这句才是结论"
    assert done["outcome"]["original_count"] == 3
    assert "provisional" not in done["outcome"]["flags"]
    assert svc.get_artifact(*args, receipt["sha256"]) == responses[201][0]


def test_partial_http_response_is_labeled_and_does_not_freeze(tmp_path, wire, monkeypatch):
    base, responses, _ = wire
    responses[201] = (b"0123456789", "text/plain")
    monkeypatch.setattr("pulla.work.sealed_runner.MAX_RESPONSE_BYTES", 8)
    svc, args = service(tmp_path, base, 201, kind="action")
    preview = svc.prepare_action(*args, "download", {})
    view = svc.submit_action(*args, "download", token=preview["token"], user_confirmed=True)
    receipt = view["receipt"]
    assert not view["frozen"] and not view["goal_met"]
    assert receipt["truncated"] and receipt["stored_bytes"] == 8 and receipt["http_status"] == 201
    assert svc.get_artifact(*args, receipt["sha256"]) == b"01234567"


def test_an_attachment_digest_does_not_silently_adopt_the_entire_response(tmp_path, monkeypatch):
    resource = {"type": "resource", "resource": {"uri": "file:///invoice.txt", "mimeType": "text/plain", "text": "one"}}
    payload = {"content": [resource, {"type": "text", "text": "second part"}]}
    peer = RpcWire(json.dumps({"jsonrpc": "2.0", "id": 2, "result": payload}).encode())
    svc, args = mcp_write(tmp_path, monkeypatch, peer)
    preview = svc.prepare_action(*args, "download", {})
    receipt = svc.submit_action(*args, "download", token=preview["token"], user_confirmed=True)["receipt"]
    attachment = next(f for f in receipt["files"] if f["filename"] == "invoice.txt")
    assert receipt["sha256"] != attachment["sha256"]
    with pytest.raises(ModifiedReceipt):
        svc.put(*args, "download", files=[attachment])
    assert not svc.read(*args)["goal_met"]
    done = svc.complete_step(*args, "download", receipt_ids=[receipt["receipt_id"]])
    assert done["steps"][0]["evidence"] == payload
    assert len(done["steps"][0]["files"]) == 2


def test_import_fields_are_not_matched_by_substring():
    from pulla.templates.curl_parser import parse_curl_command
    from pulla.work.connector_policy import redact_material

    body = {"author": "Alice", "delivery_token": "D-41", "token": "private", "amount": 0}
    text = json.dumps(body)
    escaped = {**body, "X-Api-Key": 'a\\"b,c', "delivery_token": "access"}
    assert json.loads(redact_material(json.dumps(escaped))) == {**escaped, "token": "[已隐藏]", "X-Api-Key": "[已隐藏]"}
    assert json.loads(redact_material(text)) == {**body, "token": "[已隐藏]"}
    parsed = parse_curl_command("curl -X POST https://erp.invalid/order -H 'Content-Type: application/json' -d '" + text + "'")
    assert parsed["sample"]["proposal"] == {"author": "Alice", "delivery_token": "D-41", "amount": 0}
    assert parsed["detected_secret_keys"] == ["token"]

@pytest.mark.parametrize("chunked", [False, True])
def test_incomplete_http_body_preserves_received_bytes_and_status(chunked):
    from pulla.network import HttpReply

    def read(limit):
        if chunked:
            raise IncompleteRead(b"null")
        return b"null"

    response = SimpleNamespace(status=502, headers={"Content-Length": "8"}, read=read)
    assert HttpReply(response, 100).as_dict() == {
        "http_status": 502, "raw_body": "null", "truncated": True, "stored_bytes": 4,
    }


def paired_replies(tmp_path, second="srm"):
    from pulla.work import HandlerRegistry, load_pack

    handlers = HandlerRegistry()
    for name in ("erp", "srm"):
        handlers.register_action(name, _EchoAction(name))
    pack = load_pack({
        "kind": "pair", "title": "并列来源",
        "slots": [{"id": "sync", "label": "提交", "description": "获取两份回执", "kind": "action",
                   "expected_files": ["res.json"], "capabilities": [{"handler": name, "kind": "action"}
                                                                   for name in ("erp", "srm")]}],
        "routes": [{"id": "full", "label": "全部", "steps": ["sync"], "confirm": []}],
        "goals": {"full": "交付"},
    }, handlers=handlers)
    svc = WorkService(tmp_path, Registry([pack]))
    oid = svc.open("alice", "pair", "测试", {"goal": "full"}, approved_goal="full")["order_id"]
    args = ("alice", "pair", oid)
    receipts = []
    for name, item in (("erp", "ERP-HOLD-21"), (second, "SRM-HOLD-43")):
        preview = svc.prepare_action(*args, "sync", {"item": item}, handler_name=name)
        receipts.append(svc.submit_action(*args, "sync", token=preview["token"], user_confirmed=True)["receipt"])
    return svc, args, receipts


def test_repeated_source_requires_selected_original_and_never_projects_last_reply(tmp_path):
    from pulla.work.view import _handler_action_params

    svc, args, receipts = paired_replies(tmp_path, second="erp")
    ids = [r["receipt_id"] for r in receipts]
    svc.complete_step(*args, "sync", receipt_ids=ids[::-1])
    step = svc.read(*args)["steps"][0]
    assert step["evidence"] == {} and len(step["receipts"]) == 2 and not step.get("verification")
    store = svc.store("pair")
    doc = store.read("alice", args[2])
    rules = {"reference": {"from": "slot_data", "slot": "sync", "handler": "erp", "key": "item"},
             "invoice": {"from": "slot_files", "slot": "sync", "handler": "erp", "filename": "res.json"}}
    handler = SealedHandler({"kind": "action", "driver": "http_declarative", "parameters": list(rules),
                             "param_schema": [{"name": name, "label": name, "type": "string", "required": True}
                                              for name in rules],
                             "input_bindings": rules, "allowed_hosts": ["example.com"],
                             "test": {"execute": "https://example.com/unused"}},
                            environment="test", secrets=None, mcp=None)
    params = _handler_action_params(doc, handler, "action")
    assert {f["name"]: f["options"] for f in params["proposal_schema"]} == {
        "reference.receipt_id": ids, "invoice.receipt_id": ids}
    with store.tx(False) as db:
        inline = store._preload_inline_files(db, doc, handler)
    with handler.blob_context(None, inline):
        with pytest.raises(ValueError, match="多份"):
            handler.prepare(doc, {})
        pick = {"reference.receipt_id": ids[0], "invoice.receipt_id": ids[1]}
        for override in ({"reference": "forged"}, {"reference.receipt_id": "other"}, {"invoice.receipt_id": "other"}):
            with pytest.raises(ValueError):
                handler.prepare(doc, {**pick, **override})
        preview = handler.prepare(doc, pick)
        assert set(preview["after"]) == set(rules)
        assert preview["after"]["reference"] == "ERP-HOLD-21"
        assert json.loads(preview["after"]["invoice"])["item"] == "SRM-HOLD-43"
        assert preview["field_sources"]["reference"]["receipt_id"] == ids[0]
        assert preview["field_sources"]["invoice"]["receipt_id"] == ids[1]
        assert preview["proposal"] == pick
        legacy = SealedHandler({k: v for k, v in handler.spec.items() if k != "param_schema"},
                               environment="test", secrets=None, mcp=None)
        legacy_preview = legacy.prepare(doc, pick)
        assert legacy_preview["proposal"] == pick
        assert legacy_preview["after"] == preview["after"]


def test_reconcile_requires_unique_request_across_capabilities(tmp_path):
    from pulla.harness.bindings import _work_tools

    svc, args, (erp, srm) = paired_replies(tmp_path)
    adapter = HarnessAdapter(EngineSurface(svc), default_kind=args[1])
    query = {"stage": "sync", "order_id": args[2]}
    with pytest.raises(Conflict) as error:
        adapter.handle("alice", "ReconcileWorkEffect", query)
    assert all(s in str(error.value) for s in ("erp", "srm", erp["request_id"], srm["request_id"]))
    res = adapter.handle("alice", "ReconcileWorkEffect", {**query, "request_id": erp["request_id"]})
    assert res["receipt"]["request_id"] == erp["request_id"] and res["receipt"]["handler"] == "erp"
    tool = next(t for t in _work_tools(svc, *args) if t.name == "ReconcileWorkEffect")
    assert "request_id" in tool.input_schema["properties"]
    assert tool.handler({**query, "request": srm["request_id"]})["receipt"]["handler"] == "srm"


@pytest.mark.parametrize("reverse", [True, False])
def test_bound_files_and_data_use_adopted_source_not_order(tmp_path, reverse):
    from pulla.work.view import _bound_preview

    svc, args, receipts = paired_replies(tmp_path)
    ids = [r["receipt_id"] for r in receipts]
    svc.complete_step(*args, "sync", receipt_ids=ids[::-1] if reverse else ids)
    store = svc.store("pair")
    doc = store.read("alice", args[2])
    files = doc["slots"]["sync"]["files"]
    assert {f["filename"] for f in files} == {"res.json", "res-2.json"}
    assert all(f["original_filename"] == "res.json" for f in files)
    assert {f["receipt_id"]: f["handler"] for f in files} == dict(zip(ids, ("erp", "srm")))
    rules = {"invoice": {"from": "slot_files", "slot": "sync", "filename": "res.json", "handler": "erp"},
             "reference": {"from": "slot_data", "slot": "sync", "handler": "erp", "key": "item"}}

    def downstream(bindings):
        return SealedHandler({"kind": "action", "driver": "http_declarative", "parameters": list(bindings),
                              "input_bindings": bindings, "allowed_hosts": ["example.com"],
                              "test": {"execute": "https://example.com/unused"}},
                             environment="test", secrets=None, mcp=None)

    crm = downstream(rules)
    with store.tx(False) as db:
        inline = store._preload_inline_files(db, doc, crm)
    with crm.blob_context(None, inline):
        fields = crm.resolve_inputs(doc)
        assert json.loads(fields["invoice"])["item"] == fields["reference"] == "ERP-HOLD-21"
        assert _bound_preview(doc, crm.spec)[1]["value"] == "ERP-HOLD-21"
        by_source = downstream({"invoice": {"from": "slot_files", "slot": "sync", "handler": "erp"}})
        assert by_source.resolve_inputs(doc)["invoice"] == fields["invoice"]
        for alias in ("res-2.json", ""):
            with pytest.raises(ValueError, match="handler"):
                downstream({"files": {"from": "slot_files", "slot": "sync", "filename": alias}}).resolve_inputs(doc)
        for name, rule in rules.items():
            ambiguous = downstream({name: {k: v for k, v in rule.items() if k != "handler"}})
            with pytest.raises(ValueError, match="handler"):
                ambiguous.resolve_inputs(doc)
            assert _bound_preview(doc, ambiguous.spec)[0]["unresolved"]


@pytest.mark.parametrize(("tool", "field"), [("CompleteWorkStep", "step"), ("PutWorkSlot", "slot")])
def test_replacing_upstream_refreshes_once_and_explicit_reuse_survives_archive(tmp_path, wire, tool, field):
    base, responses, calls = wire
    svc, args = service(tmp_path, base, 207, delivery=True)
    for version in ("A", "B"):
        svc.put(*args, "deliver", uploads={"invoice.pdf": version.encode()})
        responses[207] = (json.dumps({"invoice": version}).encode(), "application/json")
        before = len(calls)
        view = svc.capture(*args, "download")
        assert svc.read(*args)["revision"] == view["revision"] and len(calls) == before + 1
        if version == "A":
            adopt(svc, "alice", view)
    old, new = view["steps"][1]["receipts"]
    assert old["raw_body"]["invoice"] == "A" and new["raw_body"]["invoice"] == "B"
    assert old["stale_upstream"] and not new["stale_upstream"]
    assert old["recorded_revision"] < old["baseline_revision"] <= new["recorded_revision"]
    assert "上游资料变更前的历史回执" in work_context_block(view)
    adapter = HarnessAdapter(EngineSurface(svc), default_kind=args[1])
    data = {"order_id": args[2], field: "download", "receipt_ids": [old["receipt_id"]]}
    rejected = adapter.handle("alice", tool, data)
    assert rejected["rejected"] and rejected["code"] == "stale_receipt_confirm_required"
    assert svc.read(*args)["revision"] == view["revision"]
    ok = adapter.handle("alice", tool, {**data, "confirm_stale_receipt": True, "stale_receipt_note": "同一发票"})
    assert ok["goal_met"]
    archived = Ledger(svc, svc.access).archived(*args)
    row = archived["steps"][1]
    assert row["stale_receipt_adopted"] and row["stale_receipt_ids"] == data["receipt_ids"]
    assert "同一发票" in markdown(archived) and old["receipt_id"] in markdown(archived)


@pytest.mark.parametrize("keep_open", [True, False])
def test_receipt_and_supplements_meet_one_contract(tmp_path, wire, keep_open):
    svc, args = service(tmp_path, wire[0], 200, outputs=["invoice.pdf", "details.xlsx"])
    receipt = svc.capture(*args, "download")["receipt"]
    ids = [receipt["receipt_id"]]
    adapter = HarnessAdapter(EngineSurface(svc), default_kind=args[1])
    complete = {"order_id": args[2], "step": "download", "receipt_ids": ids}
    if keep_open:
        svc.put(*args, "download", receipt_ids=ids, keep_open=True)
        complete.pop("receipt_ids")
    rejected = adapter.handle("alice", "CompleteWorkStep", complete)
    assert rejected["rejected"] and all(name in rejected["message"] for name in ("download.json", "invoice.pdf", "details.xlsx"))
    files = {"invoice.pdf": b"invoice", "details.xlsx": b"details"}
    with pytest.raises(ModifiedReceipt):
        svc.put(*args, "download", receipt_ids=ids, uploads={**files, "download.json": b"other"})
    if keep_open:
        done = adapter.handle("alice", "CompleteWorkStep", {**complete, "uploads": files})
    else:
        from pulla.harness.bindings import _work_tools

        ws = SimpleNamespace(download=lambda path: (files[path], None))
        board = SimpleNamespace(sessions=SimpleNamespace(workspace=lambda *a: ws),
                                refresh=lambda *a, **kw: svc.read(*a))
        tool = next(t for t in _work_tools(svc, *args, board=board) if t.name == "CompleteWorkStep")
        done = tool.handler({**complete, "workspace_files": list(files)})
    row = done["steps"][0]
    assert done["goal_met"] and not row["receipt_modified"] and row["receipt_ids"] == ids
    assert len(row["executions"]) == 1
    original, *extra = row["files"]
    assert original["sha256"] == receipt["sha256"] and original["receipt_id"] == ids[0]
    assert all(f["file_source"] == "supplemental" and "receipt_id" not in f for f in extra)
    assert {f["filename"]: svc.get_artifact(*args, f["sha256"]) for f in extra} == files
    assert "details.xlsx · 补充文件" in markdown(Ledger(svc, svc.access).archived(*args))


def test_trace_shows_rejections_only_for_platform_tools():
    from pulla.sdkhost.runtime import _summarize_tool_output

    reason = "已修改原始回执，请确认"
    response = {"rejected": True, "message": reason}
    for name in ("PutWorkSlot", "mcp__pulla__CompleteWorkStep"):
        assert _summarize_tool_output(name, response, ok=True) == reason
    for name in ("mcp__pulla__mcp__external__Read", "Bash", "ExternalTool"):
        assert _summarize_tool_output(name, response) != reason


def test_archive_and_refresh_preserve_facts_without_reinterpreting_vendor_fields(tmp_path, monkeypatch, wire):
    from pulla.server.work_imports import read_one

    base, responses, _ = wire
    raw = json.dumps({"provisional": True, "text": "x" * 120_000}).encode()
    responses[208] = (raw, "application/json")
    svc, args = service(tmp_path, base, 208)
    done = adopt(svc, "alice", svc.capture(*args, "download"))
    assert not done["outcome"]["flags"]
    copied = []
    workspace = SimpleNamespace(import_original=lambda name, body, sha: copied.append(body) or {})
    board = SimpleNamespace(ledger=Ledger(svc, svc.access), with_updates=lambda *a: None,
                            sessions=SimpleNamespace(workspace=lambda *a: workspace,
                                                     store=SimpleNamespace(work_context=lambda *a: {"id": "s"})))
    report = read_one(board, args[0], "s", {"kind": args[1], "order_id": args[2], "copy_files": True})
    assert copied == [raw] and "provisional" not in report["imported_files"][0]
    assert "copy_sha256" in json.dumps(report) and "x" * 10_000 not in json.dumps(report)

    monkeypatch.setattr("pulla.work.sealed_runner.MAX_RESPONSE_BYTES", 4)
    responses[208] = (b"abcdefghijk", "text/plain")
    preview = svc.store(args[1]).refresh_snapshot(args[0], args[2], "download")
    assert preview["truncated"] and preview["stored_bytes"] == 4 and preview["evidence"] == "abcd"
    assert svc.get_artifact(*args, report["imported_files"][0]["sha256"]) == raw


@pytest.mark.parametrize("replace", [False, True])
def test_late_write_response_survives_earlier_reconciliation_from_another_service(tmp_path, monkeypatch, replace):
    svc, args = service(tmp_path, "http://127.0.0.1", 201, "action", delivery=replace)
    if replace:
        svc.put(*args, "deliver", uploads={"invoice.pdf": b"A"})
    other = WorkService(tmp_path / "orders", svc.registry)
    step = (*args, "download")

    def respond(opener, request, timeout):
        if request.full_url.endswith("/201"):
            # The second instance finishes the read while the first instance is awaiting its write.
            follow = other.reconcile(*step)
            assert follow["receipt"]["http_status"] == 200
            if replace:
                other.put(*args, "deliver", uploads={"invoice.pdf": b"B"})
            response = BytesIO(b'{"external_id":"late"}')
            response.status = 201
        else:
            response = BytesIO(b'{"waiting":true}')
            response.status = 200
        response.headers = {"Content-Type": "application/json"}
        return response

    monkeypatch.setattr("pulla.work.sealed_runner._open_response", respond)
    preview = svc.prepare_action(*step, {})
    order = svc.submit_action(*step, token=preview["token"], user_confirmed=True)
    assert order["receipt"]["http_status"] == 201
    state = other.read(*args)
    first, late = state["steps"][-1]["receipts"]
    assert late == order["receipt"] and first["dispatched_revision"] == late["dispatched_revision"]
    assert late["stale_upstream"] is replace
    if replace:
        assert late["dispatched_revision"] < late["baseline_revision"] < late["recorded_revision"]
        with pytest.raises(StaleReceipt):
            other.complete_step(*step, receipt_ids=[late["receipt_id"]])
    assert (first["http_status"], late["http_status"]) == (200, 201)
    assert first["request_id"] == late["request_id"] and late["raw_body"] == {"external_id": "late"}
    assert not state["frozen"] and not state["goal_met"]
    assert not first["adopted"] and not late["adopted"]


def test_followup_after_replacement_keeps_original_dispatch_revision(tmp_path, wire):
    svc, args = service(tmp_path, wire[0], 200, "action", delivery=True, outputs=["any_file"])
    step = (*args, "download")
    svc.put(*args, "deliver", uploads={"invoice.pdf": b"A"})
    preview = svc.prepare_action(*step, {})
    revision = svc.read(*args)["revision"]
    initial = svc.submit_action(*step, token=preview["token"], user_confirmed=True)["receipt"]
    assert initial["dispatched_revision"] == revision
    svc.put(*args, "deliver", uploads={"invoice.pdf": b"B"})
    restored = WorkService(tmp_path / "orders", svc.registry)
    follow = restored.reconcile(*step, request_id=initial["request_id"])
    receipt = follow["receipt"]
    assert receipt["stale_upstream"] and receipt == follow["steps"][-1]["receipts"][-1]
    assert receipt["dispatched_revision"] == revision < receipt["baseline_revision"] < receipt["recorded_revision"]
    ids = [receipt["receipt_id"]]
    with pytest.raises(StaleReceipt):
        restored.complete_step(*step, receipt_ids=ids)
    done = restored.complete_step(*step, receipt_ids=ids, confirm_stale_receipt=True, stale_receipt_note="本人已核实")
    saved = done["steps"][-1]
    assert saved["stale_receipt_ids"] == ids and saved["stale_receipt_note"] == "本人已核实"


def test_capture_reports_actual_locked_inputs_separately_from_external_body(tmp_path, wire):
    handler = SealedHandler({"kind": "capture", "driver": "http_declarative",
                             "allowed_hosts": ["127.0.0.1"], "allow_insecure_http": True,
                             "test": {"capture": wire[0] + "/200"},
                             "param_schema": [{"name": "supplier_name", "label": "供方", "type": "string", "required": True}],
                             "input_bindings": {"supplier_name": {"from": "scope", "key": "company"}}},
                            environment="test", secrets=None, mcp=None)
    svc, _ = work_order(tmp_path, handler, ["any_file"])
    order = svc.open("alice", "verify", "查询", {"goal": "full", "company": "小瓦创意"}, approved_goal="full")
    adapter = HarnessAdapter(EngineSurface(svc), default_kind="verify")
    result = adapter.handle("alice", "CaptureWorkSlot", {"order_id": order["order_id"], "step": "download"})
    receipt = json.loads(_as_result(result)["content"][0]["text"])["receipt"]
    assert receipt["effective_inputs"] == {"supplier_name": "小瓦创意"}
    assert receipt["field_sources"] == {"supplier_name": {"origin": "scope", "key": "company"}}
    assert receipt["raw_body"] == json.loads(wire[1][200][0])


def test_recheck_replays_selected_filter_instead_of_scope_default(tmp_path, wire, monkeypatch):
    handler = SealedHandler({"kind": "capture", "driver": "http_declarative",
                             "allowed_hosts": ["127.0.0.1"], "allow_insecure_http": True,
                             "test": {"capture": wire[0] + "/200"},
                             "param_schema": [{"name": "supplier", "label": "供方", "type": "string", "required": True}],
                             "input_bindings": {"supplier": {"from": "scope", "key": "company"}}},
                            environment="test", secrets=None, mcp=None)
    svc, _ = work_order(tmp_path, handler, ["any_file"])
    order = svc.open("alice", "verify", "查询", {"goal": "full", "company": "默认"}, approved_goal="full")
    step = ("alice", "verify", order["order_id"], "download")
    ids = [svc.capture(*step, {"supplier": value})["receipt"]["receipt_id"] for value in ("甲", "乙")]
    done = svc.complete_step(*step, receipt_ids=ids)
    seen = []
    monkeypatch.setattr(handler, "invoke", lambda phase, data, **kw: seen.append(data) or data)
    with pytest.raises(Conflict, match="receipt_id"):
        svc.refresh_snapshot(*step)
    with pytest.raises(Conflict, match="回执"):
        svc.refresh_snapshot(*step, receipt_id="other")
    assert not seen
    args = {"order_id": order["order_id"], "step": "download", "receipt_id": ids[0]}
    fresh = HarnessAdapter(EngineSurface(svc), default_kind="verify").handle("alice", "RefreshWorkSnapshot", args)
    assert fresh["receipt_id"] == ids[0] and seen == [{"supplier": "甲"}]
    assert svc.read(*step[:3])["revision"] == done["revision"]


def test_collision_suffix_is_not_a_second_declared_filename():
    from pulla.work.file_contract import missing_files
    from pulla.work.store import Store

    files = Store._merge_files([], [{"filename": "res.json", "sha256": sha} for sha in ("first", "second")])
    assert files[1]["filename"] == "res-2.json"
    assert missing_files(["res.json", "res-2.json"], files) == ["res-2.json"]


def test_independent_query_links_only_exact_input_values_to_original_write(tmp_path, wire):
    from pulla.work import HandlerRegistry, load_pack

    handlers = HandlerRegistry()
    handlers.register_action("reserve", _EchoAction("erp"))
    handlers.register_capture("lookup", SealedHandler({
        "kind": "capture", "driver": "http_declarative", "parameters": ["filter"],
        "allowed_hosts": ["127.0.0.1"], "allow_insecure_http": True,
        "method": "POST", "test": {"capture": wire[0] + "/208"},
    }, environment="test", secrets=None, mcp=None))
    pack = load_pack({
        "kind": "holds", "title": "预留与查询", "goals": {"full": "核对"},
        "slots": [
            {"id": "bill", "kind": "delivery", "label": "发票", "description": "原件", "expected_files": ["bill.pdf"]},
            {"id": "hold", "kind": "action", "label": "预留", "description": "交回执", "expected_files": ["any_file"],
             "capabilities": [{"handler": "reserve", "kind": "action"}, {"handler": "lookup", "kind": "capture"}]},
        ],
        "routes": [{"id": "full", "label": "核对", "steps": ["bill", "hold"]}],
    }, handlers=handlers)
    svc = WorkService(tmp_path, Registry([pack]))
    args = ("alice", "holds", svc.open("alice", "holds", "核对", {"goal": "full"}, approved_goal="full")["order_id"])
    step = (*args, "hold")

    def reserve(version):
        svc.put(*args, "bill", uploads={"bill.pdf": version.encode()})
        preview = svc.prepare_action(*step, {"item": version}, handler_name="reserve")
        return svc.submit_action(*step, token=preview["token"], user_confirmed=True)["receipt"]

    initial = reserve("A")
    latest = reserve("B")
    old_id = initial["request_id"]
    # Even a verbatim echo in the response, a key, or a substring in a filter is not a match.
    wire[1][208] = (json.dumps({"request_id": old_id}).encode(), "application/json")
    svc = WorkService(tmp_path, svc.registry)
    current = svc.capture(*step, {"filter": {old_id: "current-" + old_id}}, handler_name="lookup")["receipt"]
    assert not current["stale_upstream"] and "related_request_id" not in current
    store = svc.store("holds")
    with store.tx() as db:
        doc = store.load(db, "alice", args[2])
        other = store._matched_dispatch_revision(db, doc, "bill", {"filter": old_id})
        assert not other
        reply = store.capture_in(db, doc, "hold", {"filter": old_id}, handler_name="lookup")["receipt"]
        assert reply["related_request_id"] == old_id and reply["stale_upstream"]
    query = svc.capture(*step, {"filter": [latest["request_id"], {"original": old_id}]}, handler_name="lookup")
    receipt = query["receipt"]
    assert receipt["kind"] == "capture" and not receipt["request_id"]
    assert receipt["related_request_id"] == old_id and receipt["stale_upstream"]
    assert receipt["dispatched_revision"] == initial["dispatched_revision"] < receipt["baseline_revision"]
    assert receipt == query["steps"][-1]["receipts"][-1]
    ids = [receipt["receipt_id"]]
    with pytest.raises(StaleReceipt) as exc:
        svc.complete_step(*step, receipt_ids=ids)
    assert exc.value.code == "stale_receipt_confirm_required"
    done = svc.complete_step(*step, receipt_ids=ids, confirm_stale_receipt=True, stale_receipt_note="核对 A")
    assert done["goal_met"] and done["steps"][-1]["stale_receipt_ids"] == ids
    assert done["steps"][-1]["stale_receipt_note"] == "核对 A"


def test_query_does_not_link_a_request_that_the_handler_never_received(tmp_path):
    read = _EchoCapture("read")
    pack = _multi_cap_pack(read, _EchoAction("erp"), _EchoAction("notify"))
    svc = WorkService(tmp_path, Registry([pack]))
    opened = svc.open("alice", pack.kind, "查询", {"goal": "full"}, approved_goal="full")
    step = ("alice", pack.kind, opened["order_id"], "sync")
    preview = svc.prepare_action(*step, {"item": "A"}, handler_name="srm.sku_upsert")
    sent = svc.submit_action(*step, token=preview["token"], user_confirmed=True)["receipt"]
    svc.redo(*step)
    reply = svc.capture(*step, {"ticket": sent["request_id"]}, handler_name="srm.read")["receipt"]
    assert read.calls[-1]["proposal"] is None
    assert "related_request_id" not in reply and not reply["stale_upstream"]


def test_query_of_released_write_uses_dispatch_record_without_an_initial_receipt(tmp_path, wire):
    read = SealedHandler({"kind": "capture", "driver": "http_declarative", "parameters": ["ticket"],
                          "allowed_hosts": ["127.0.0.1"], "allow_insecure_http": True,
                          "test": {"capture": wire[0] + "/200"}}, environment="test", secrets=None, mcp=None)
    action = _EchoAction("erp")
    action.execute = lambda doc, prepared, request: ActionResult("pending", request)
    pack = _multi_cap_pack(read, action, _EchoAction("srm"))
    svc = WorkService(tmp_path, Registry([pack]))
    opened = svc.open("alice", pack.kind, "查询", {"goal": "full"}, approved_goal="full")
    step = ("alice", pack.kind, opened["order_id"], "sync")
    preview = svc.prepare_action(*step, {"item": "A"}, handler_name="srm.sku_upsert")
    sent = svc.submit_action(*step, token=preview["token"], user_confirmed=True)
    request = sent["frozen"]["request"]
    released = svc.resolve_pending(*step, outcome="confirmed_not_applied", note="已核实未写入")
    assert not released["steps"][0]["receipts"]
    svc.redo(*step)
    result = svc.capture(*step, {"ticket": request}, handler_name="srm.read")["receipt"]
    assert result["related_request_id"] == request and result["stale_upstream"]
    assert result["dispatched_revision"] == preview["revision"]


@pytest.mark.parametrize("reverse", [False, True])
def test_same_handler_collision_cannot_be_addressed_by_download_suffix(tmp_path, reverse):
    from pulla.work.parameters import slot_files
    from pulla.work.view import _bound_preview

    svc, args, (first, _) = paired_replies(tmp_path)
    preview = svc.prepare_action(*args, "sync", {"item": "ERP-HOLD-22"}, handler_name="erp")
    second = svc.submit_action(*args, "sync", token=preview["token"], user_confirmed=True)["receipt"]
    ids = [first["receipt_id"], second["receipt_id"]]
    svc.complete_step(*args, "sync", receipt_ids=ids[::-1] if reverse else ids)
    doc = svc.store("pair").read("alice", args[2])
    for filename in ("res.json", "res-2.json", None):
        rule = {"from": "slot_files", "slot": "sync", "filename": filename, "handler": "erp"}
        with pytest.raises(ValueError, match="同名|下载名"):
            slot_files(doc, "sync", filename, "erp")
        assert _bound_preview(doc, {"input_bindings": {"proof": rule}})[0]["unresolved"]


def test_redo_unadopted_capture_persists_baseline_and_refreshes_once(tmp_path, wire):
    base, responses, calls = wire
    svc, args = service(tmp_path, base, 206)
    responses[206] = (b'{"stock":100}', "application/json")
    before = svc.capture(*args, "download")
    assert not before["steps"][0]["receipts"][0]["adopted"]
    redo = svc.redo(*args, "download")
    assert redo["cleared"] == [] and redo["revision"] == before["revision"] + 1
    svc = WorkService(tmp_path / "orders", svc.registry)
    old, = svc.read(*args)["steps"][0]["receipts"]
    assert old["stale_upstream"] and old["baseline_revision"] == redo["revision"]
    responses[206] = (b'{"stock":0}', "application/json")
    start = len(calls)
    old, new = svc.capture(*args, "download")["steps"][0]["receipts"]
    assert old["raw_body"] == {"stock": 100} and new["raw_body"] == {"stock": 0}
    assert not new["stale_upstream"]
    from pulla.mcp_server.orders import with_file
    from pulla.work.errors import Missing

    adapter = HarnessAdapter(EngineSurface(svc), default_kind=args[1])
    ctx = SimpleNamespace(actor=args[0], work=svc)
    current = svc.read(*args)
    query = {"order_id": args[2], "step": "download", "filename": old["files"][0]["filename"]}
    assert query["filename"] == new["files"][0]["filename"]
    for reader in (lambda a: adapter.handle(args[0], "ReadWorkFile", a),
                   lambda a: with_file(ctx, dict(current), a)["file"]):
        with pytest.raises(ValueError, match="同名") as error:
            reader(query)
        for ref in (old, new):
            assert ref["sha256"] in str(error.value) and ref["receipt_id"] in str(error.value)
            assert reader({**query, "sha256": ref["sha256"]})["sha256"] == ref["sha256"]
        with pytest.raises(Missing):
            reader({**query, "step": "elsewhere", "sha256": old["sha256"]})
    original = adapter.handle(args[0], "ReadWorkFile", {**query, "revision": before["revision"]})
    assert original["sha256"] == old["sha256"] and "100" in original["text"]
    assert svc.read(*args)["revision"] == current["revision"] and not current["steps"][0]["files"]
    assert calls[start:] == [206]


@pytest.mark.parametrize("phase", ["execute", "reconcile", "after_close"])
def test_closing_step_during_request_or_followup_allows_restore_after_reply(tmp_path, phase):
    svc, args = service(tmp_path, "http://127.0.0.1", 200, "action", delivery=True)
    svc.put(*args, "deliver", uploads={"invoice.pdf": b"A"})
    other = WorkService(tmp_path / "orders", svc.registry)
    step = (*args, "download")
    handler = svc.registry.get("verify").actions["download"]
    writes = []

    def reply(request):
        if phase != "after_close":
            other.close_step(*step)
        return ActionResult("done", request, {"ref": "received"})

    def execute(doc, prepared, request, **kwargs):
        writes.append(request)
        return reply(request) if phase == "execute" else ActionResult("pending", request)

    handler.execute = execute
    handler.reconcile = lambda doc, request: reply(request)
    preview = svc.prepare_action(*step, {})
    result = svc.submit_action(*step, token=preview["token"], user_confirmed=True)
    if phase != "execute":
        assert result["frozen"]
        if phase == "after_close":
            other.close_step(*step)
        result = svc.reconcile(*step)
    receipt = result["receipt"]
    entry, = other.read(*args)["unresolved_receipts"]
    assert entry["status"] == "received" and entry["receipt_id"] == receipt["receipt_id"]
    assert entry["receipt"] == receipt["raw_body"] and entry["files"] == receipt["files"]
    assert entry["reconciled_at"] == receipt.get("reconciled_at", receipt["recorded_at"])
    restored = other.restore_step(*step)
    assert restored["steps"][-1]["state"] == "todo" and restored["steps"][-1]["receipts"] == [receipt]
    assert receipt["stale_upstream"] and writes == [entry["request"]]
