"""Local example releases and an idempotent simulated finance connector."""

from pathlib import Path
from uuid import uuid4

from pulla.persist import DatabaseStore
from pulla.work.errors import Conflict
from pulla.templates.connectors import capability, metadata

SAMPLES = Path(__file__).with_name("samples")
RELEASE = "demo_release_delivery"
EXPENSE = "demo_expense_booking"
FILES = {
    "changes": "changelog.md",
    "notes": "release_notes.md",
    "summary": "delivery_summary.md",
}
TITLES = {
    RELEASE: "产品发版材料整理与交付单",
    EXPENSE: "差旅/费用报销核对与入账单（演练）",
}


class Finance(DatabaseStore):
    def initialize(self, db):
        db.execute(
            "CREATE TABLE IF NOT EXISTS demo_booking(request text PRIMARY KEY, order_id text NOT NULL, receipt text NOT NULL, cents integer NOT NULL)"
        )
        self._ready = True

    def run(self, phase, order_id, request):
        with self.tx(write=phase == "execute") as db:
            balance = (
                100000
                - db.execute(
                    "SELECT COALESCE(SUM(cents),0) FROM demo_booking WHERE order_id=?",
                    (order_id,),
                ).fetchone()[0]
            )
            if phase == "capture":
                return {
                    "currency": "CNY",
                    "balance_yuan": balance / 100,
                    "expense_yuan": 128,
                }
            if not request:
                raise ValueError("缺少入账请求号")
            row = db.execute(
                "SELECT receipt,cents FROM demo_booking WHERE request=? AND order_id=?",
                (request, order_id),
            ).fetchone()
            if not row and phase == "reconcile":
                return {"status": "absent", "request": request}
            if not row:
                if balance < 12800:
                    raise Conflict("演练预算余额不足")
                row = ("DEMO-" + uuid4().hex[:12].upper(), 12800)
                db.execute(
                    "INSERT INTO demo_booking VALUES(?,?,?,?)",
                    (request, order_id, *row),
                )
            return {
                "status": "done",
                "request": request,
                "receipt": row[0],
                "amount_yuan": row[1] / 100,
            }


def install_templates(templates):
    connector = metadata(
        {
            "slug": "demo-finance",
            "name": "演示财务系统",
            "description": "本机演练账本，每张工单有独立预算。",
        }
    )
    tools = [
        ("balance", "读取预算余额", "capture", "budget.json"),
        ("book", "确认入账 128 元", "action", "receipt.json"),
    ]
    handlers = {}
    finance_slots = []
    with templates.store.tx() as db:
        row = db.execute(
            "SELECT id FROM enterprise_connector WHERE slug=?", (connector["slug"],)
        ).fetchone()
        cid = row[0] if row else templates.connectors._insert(db, "Pulla", connector)
        for name, label, kind, filename in tools:
            cap = capability(
                connector,
                {
                    "name": name,
                    "title": label,
                    "kind": kind,
                    "driver": "demo_finance",
                    "default_output_file": filename,
                    "spec": {},
                },
            )
            if not row:
                templates.connectors._save(db, "Pulla", {**connector, "id": cid}, cap)
            spec, _ = templates.connectors._compiled(db, cid, cap["name"])
            handler = "demo." + name
            handlers[handler] = spec
            finance_slots.append(
                {
                    "id": name,
                    "kind": kind,
                    "label": label,
                    "description": label,
                    "handler": handler,
                    "connector_tool": cap["name"],
                    "expected_files": [filename],
                }
            )
    labels = ["整理改动清单", "撰写对外发布说明", "汇总交付材料"]
    release_slots = [
        {
            "id": step,
            "kind": "delivery",
            "label": label,
            "description": label,
            "expected_files": [FILES[step]],
        }
        for step, label in zip(FILES, labels)
    ]
    for kind, slots in ((RELEASE, release_slots), (EXPENSE, finance_slots)):
        body = {
            "kind": kind,
            "version": 1,
            "title": TITLES[kind],
            "domain": "demo",
            "slots": slots,
            "trigger_hint": "使用样例材料演练。",
            "goals": {"standard": TITLES[kind]},
            "routes": [
                {
                    "id": "standard",
                    "label": "示范办理",
                    "steps": [s["id"] for s in slots],
                    "confirm": [],
                }
            ],
        }
        if kind == EXPENSE:
            body["forged_handlers"] = handlers
        templates.seed_builtin(body)
    with templates.store.tx() as db:
        tid = templates.store.find_by_kind(db, RELEASE)["id"]
        if not templates.store.list_materials(db, tid):
            for file in sorted(SAMPLES.glob("*.md")):
                templates.store.put_material(
                    db, tid, "Pulla", file.name, file.read_bytes(), "text/markdown"
                )
    templates.reload_published()
