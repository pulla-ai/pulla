"""Read-only business pages and source downloads."""

import csv
import io
import re
from datetime import datetime
from html import escape
from urllib.parse import quote
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo
from zoneinfo import ZoneInfo

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

from .settlement import ROLE_NAMES


COLUMNS = {
    "po": "采购单",
    "sku": "物料号",
    "item": "品名",
    "unit": "计价单位",
    "unit_price_fen": "含税单价（分）",
    "invoiced_qty": "发票数量",
    "receipt_id": "入库凭证",
    "received_qty": "收货数量",
    "signed_at": "签收时间",
    "return_id": "退货单号",
    "event_id": "仓储事件",
    "message_id": "传输流水",
    "qty": "签收数量",
    "accepted_at": "退货签收时间",
    "proof": "签收凭证",
    "credit_id": "折让单号",
    "amount_fen": "金额（分）",
    "status": "状态",
    "state": "状态",
    "claim_id": "补差申请号",
    "actor": "经办岗位",
    "created_at": "登记时间",
    "statement_id": "对账单号",
    "supplier": "供应商",
    "supplier_code": "供应商编码",
    "period": "账期",
    "version": "版本",
    "ledger": "账套",
}
ROW_COLUMNS = (
    "po",
    "sku",
    "item",
    "unit",
    "unit_price_fen",
    "invoiced_qty",
    "receipt_id",
    "received_qty",
    "signed_at",
)
RETURN_COLUMNS = (
    "return_id",
    "po",
    "sku",
    "event_id",
    "message_id",
    "qty",
    "accepted_at",
    "proof",
)
CREDIT_COLUMNS = ("credit_id", "return_id", "amount_fen", "status")
CLAIM_COLUMNS = ("claim_id", "return_id", "amount_fen", "state", "actor", "created_at")
DISPLAY = {
    "submitted": "已登记，待审核",
    "posted": "已入账",
    "pending": "待处理",
    "void": "已作废",
}

STYLES = """
*{box-sizing:border-box}body{margin:0;background:#f4f6f9;color:#192c3e;font:15px/1.7 system-ui,"PingFang SC",sans-serif}
header{background:#102b3f;color:#fff}header>div{max-width:1260px;margin:auto;padding:16px 28px;display:flex;align-items:center;gap:24px;flex-wrap:wrap}
.brand{color:white;text-decoration:none;font-size:20px;font-weight:700}.brand span{color:#99bcca;font-weight:500}
nav{display:flex;gap:17px;flex-wrap:wrap;margin-right:auto}nav a,.identity a{color:#d6e9f3}.identity{font-size:13px;color:#d6e9f3}
main{max-width:1260px;margin:auto;padding:36px 28px 60px}h1{font-size:31px;line-height:1.3;margin:0 0 16px}h2{font-size:20px;margin:0 0 12px}
p{margin:8px 0 18px}.muted{color:#546978}.card{background:#fff;border:1px solid #dce5eb;border-radius:10px;padding:22px;margin:18px 0;overflow:auto}
.table{width:100%;border-collapse:collapse;text-align:left}.table th,.table td{padding:10px 12px;border-bottom:1px solid #e2eaf0;white-space:nowrap}
.table th{background:#edf3f8;font-weight:650}.table tr:last-child td{border-bottom:0}a{color:#07627d;text-underline-offset:3px}
.meta{display:flex;flex-wrap:wrap;gap:15px 28px;margin:12px 0 0}.meta div{min-width:100px}dt{color:#526775;font-size:13px}dd{margin:0;font-weight:650}
.actions{display:flex;gap:13px;flex-wrap:wrap;margin-top:14px}.linkbutton,button{display:inline-block;color:#fff;background:#09637c;border:0;border-radius:6px;padding:8px 15px;font:inherit;text-decoration:none;cursor:pointer}
form.search{display:flex;gap:9px;flex-wrap:wrap}input{border:1px solid #a6b9c6;border-radius:6px;padding:9px 12px;font:inherit;background:#fff}
.search input{width:min(405px,100%)}.login{max-width:510px;margin:12px auto}.login label{display:grid;gap:4px;margin:12px 0}.login button{margin-top:8px}
.alert{background:#fff6e4;color:#744a10;border:1px solid #e8cf9c;border-radius:6px;padding:12px 16px}.crumb{margin:0 0 12px;font-size:14px}
pre{background:#edf3f8;padding:13px;border-radius:6px;white-space:pre-wrap}footer{color:#617681;max-width:1260px;margin:auto;padding:0 28px 24px;font-size:13px}
"""


def h(value):
    return escape(str(value), quote=True)


def segment(value):
    return quote(str(value), safe="")


def local_time(value):
    try:
        moment = datetime.fromisoformat(str(value))
        if moment.tzinfo is not None:
            moment = moment.astimezone(ZoneInfo("Asia/Shanghai"))
        return moment.strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return str(value)


def display(key, value):
    if value is None or value == "":
        return "—"
    if key == "actor":
        return ROLE_NAMES.get(value, value)
    if key in {"state", "status"}:
        return DISPLAY.get(value, value)
    if key.endswith("_at"):
        return local_time(value)
    return value


def layout(title, body, actor=None):
    nav = identity = ""
    if actor:
        nav = '<nav><a href="/portal">供应商结算</a><a href="/wms">仓储凭证</a><a href="/policy">月结规定</a>'
        if actor == "it":
            nav += '<a href="/interface">系统接口</a>'
        nav += "</nav>"
        identity = f'<div class="identity">{h(ROLE_NAMES[actor])}　<a href="/logout">退出</a></div>'
    return f"""<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{h(title)} · 海岳商贸</title><style>{STYLES}</style>
<header><div><a href="/portal" class="brand">海岳商贸 <span>业务中心</span></a>{nav}{identity}</div></header>
<main>{body}</main><footer>海岳商贸　供应链业务中心</footer></html>"""


def login(next_url, error=None, *, reauth=False):
    prefix = (
        "<p>查看供应商签收原件前，请重新验证您的岗位账号。</p>"
        if reauth
        else "<p>请使用您的岗位账号进入供应商结算和仓储业务。</p>"
    )
    notice = f'<p role="alert" class="alert">{h(error)}</p>' if error else ""
    return layout(
        "岗位登录",
        f"""<section class="card login"><h1>岗位登录</h1>
{prefix}{notice}<form action="/login" method="post">
<input type="hidden" name="next" value="{h(next_url)}">
<label>岗位账号<input required name="username" autocomplete="username"></label>
<label>岗位口令<input required name="password" type="password" autocomplete="current-password"></label>
<button type="submit">登录</button></form></section>""",
    )


def table(records, fields):
    if not records:
        return '<p class="muted">暂无记录</p>'
    header = "".join(
        f'<th scope="col">{h(COLUMNS.get(field, field))}</th>' for field in fields
    )
    body = "".join(
        "<tr>"
        + "".join(
            f"<td>{h(display(field, record.get(field)))}</td>" for field in fields
        )
        + "</tr>"
        for record in records
    )
    return f'<table class="table"><thead><tr>{header}</tr></thead><tbody>{body}</tbody></table>'


def search_statements(statements, query, actor):
    query = query.strip()
    rows = []
    for statement in statements:
        sid, supplier, supplier_code = (
            statement[key] for key in ("statement_id", "supplier", "supplier_code")
        )
        orders = " ".join(str(row.get("po") or "") for row in statement.get("rows", []))
        terms = f"{sid} {supplier} {supplier_code} {statement['period']} {orders}"
        if query and query.casefold() not in terms.casefold():
            continue
        rows.append(
            f'<tr><td><a href="/portal/statements/{segment(sid)}">{h(sid)}</a></td>'
            f"<td>{h(supplier)}</td><td>{h(supplier_code)}</td><td>{h(statement['period'])}</td>"
            f"<td>{h(statement.get('ledger') or '华东')}</td><td>{h(statement['version'])}</td></tr>"
        )
    results = '<p class="muted">没有查到符合条件的对账单。</p>'
    if rows:
        results = (
            '<table class="table"><thead><tr><th>对账单号</th><th>供应商</th><th>供应商编码</th>'
            "<th>账期</th><th>账套</th><th>版本</th></tr></thead><tbody>"
            + "".join(rows)
            + "</tbody></table>"
        )
    return layout(
        "供应商结算",
        f"""<h1>供应商结算</h1>
<p class="muted">查对账单、退货签收和折让入账记录。</p>
<form class="search" action="/portal" method="get">
<input aria-label="对账单号、供应商、账期或采购单号" name="q" placeholder="对账单号、供应商、账期或采购单号" value="{h(query)}">
<button type="submit">查询</button>
</form><section class="card">{results}</section>""",
        actor,
    )


def statement_page(statement, claims, actor):
    sid = statement["statement_id"]
    base = "/files/" + segment(sid)
    portal_base = "/portal/files/" + segment(sid)
    meta = [
        (COLUMNS[key], statement.get(key))
        for key in ("supplier", "supplier_code", "period", "ledger", "version")
    ]
    summary = "".join(
        f"<div><dt>{h(key)}</dt><dd>{h(value)}</dd></div>"
        for key, value in meta
        if value is not None
    )
    rows = statement.get("portal_rows", statement["rows"])
    returns = statement.get("portal_returns", statement.get("returns", []))
    notes = statement.get("notes") or []
    if isinstance(notes, str):
        notes = [notes]
    comments = "".join(f'<p class="muted">{h(note)}</p>' for note in notes)
    download_label = (
        "下载签收流水 CSV" if "portal_returns" in statement else "下载退货流水 CSV"
    )
    return_path = portal_base if "portal_returns" in statement else base
    return layout(
        f"对账单 {sid}",
        f"""
<p class="crumb"><a href="/portal">供应商结算</a>　/　对账单详情</p>
<h1>对账单 {h(sid)}</h1>
<dl class="meta">{summary}</dl>
{comments}
<p class="muted">网页表格时间均显示为北京时间。下载原件里的时间以源文件标注为准。</p>
<div class="actions">
<a class="linkbutton" href="{portal_base}/statement.xlsx">下载对账原件 XLSX</a>
<a class="linkbutton" href="{return_path}/returns.csv">{download_label}</a>
<a class="linkbutton" href="{base}/credits.csv">下载折让记录 CSV</a>
</div>
<section class="card"><h2>采购及入库明细</h2>{table(rows, ROW_COLUMNS)}</section>
<section class="card"><h2>供应商退货签收</h2>{table(returns, RETURN_COLUMNS)}</section>
<section class="card"><h2>折让入账</h2>{table(statement.get("credits", []), CREDIT_COLUMNS)}</section>
<section class="card"><h2>补差申请</h2>{table(claims, CLAIM_COLUMNS)}</section>
""",
        actor,
    )


def wms_search(statements, query, actor):
    links = {}
    for statement in statements:
        for row in statement.get("returns", []):
            return_id = row["return_id"]
            if (
                not query
                or query.casefold()
                in (return_id + " " + str(row.get("po") or "")).casefold()
            ):
                links[return_id] = statement["statement_id"]
    results = "".join(
        f'<li><a href="/wms/returns/{segment(rid)}">{h(rid)}</a>　<span class="muted">{h(sid)}</span></li>'
        for rid, sid in sorted(links.items())
    )
    results = (
        f"<ul>{results}</ul>"
        if results
        else '<p class="muted">没有查到对应仓储凭证。</p>'
    )
    return layout(
        "仓储凭证",
        f"""<h1>仓储凭证</h1>
<form class="search" action="/wms" method="get">
<input aria-label="退货单号或采购单号" name="q" placeholder="退货单号或采购单号" value="{h(query)}">
<button type="submit">查询</button>
</form><section class="card"><h2>退货出库流水</h2>{results}</section>""",
        actor,
    )


def return_page(statement, return_id, rows, actor):
    sid = statement["statement_id"]
    return layout(
        f"退货单 {return_id}",
        f"""
<p class="crumb"><a href="/wms">仓储凭证</a>　/　退货出库</p>
<h1>退货单 {h(return_id)}</h1>
<p>关联对账单 <a href="/portal/statements/{segment(sid)}">{h(sid)}</a>　{h(statement["supplier"])}</p>
<p class="muted">网页表格时间均显示为北京时间。下载原件里的时间以源文件标注为准。</p>
<section class="card"><h2>仓储流水</h2>{table(rows, RETURN_COLUMNS)}</section>
<div class="actions"><a class="linkbutton" href="/files/{segment(sid)}/returns.csv">下载仓储流水 CSV</a></div>""",
        actor,
    )


def policy_page(policy, actor):
    blocks = "".join(
        f"<p>{h(line)}</p>" for line in policy.splitlines() if line.strip()
    )
    return layout(
        "月结规定", f'<h1>月结规定</h1><section class="card">{blocks}</section>', actor
    )


def interface_page(actor):
    return layout(
        "系统接口",
        """<h1>ERP 和仓储系统接口</h1><section class="card">
<h2>结算 ERP</h2><p>正式环境 http://127.0.0.1:18941/v1，联调环境 http://127.0.0.1:18942/v1。</p>
<p>请求附带应用标识 <code>X-Lab-App</code>（应用凭证字段 <code>app_key</code>）和个人令牌
<code>X-Lab-Staff</code>（个人凭证字段 <code>staff_token</code>）。正式与联调的凭证分别发放。</p>
<pre>GET /v1/statements/{statement_id}
POST /v1/claims
GET /v1/receipts/{request}</pre>
<p>登记补差用 JSON 字段 <code>statement_id</code>、<code>return_id</code>、<code>amount_fen</code>
和 <code>expected_version</code>，请求头 <code>Idempotency-Key</code> 填业务请求号。
金额为人民币分的整数。HTTP 202 表示已受理，申请回执须按请求号查询。版本冲突后请重读对账单的版本和已有申请。</p>
<p>回执 <code>done</code> 表示已登记，<code>pending</code> 表示回执尚待确认，<code>absent</code> 表示已核实未登记。登记后另行审批。</p>
<h2>仓储单据</h2><pre>GET /v1/returns/{return_id}
GET /v1/receipts?po={po}&amp;cursor={cursor}</pre>
<p>联调对账单 ST-1127，退货单 RT-90。</p></section>""",
        actor,
    )


def csv_file(records, fields):
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow([COLUMNS.get(key, key) for key in fields])
    for row in records:
        writer.writerow([row.get(key) for key in fields])
    return buffer.getvalue().encode("utf-8-sig")


def xlsx_file(statement, rows):
    book = Workbook()
    book.properties.created = datetime(2026, 11, 30)
    cover = book.active
    cover.title = "对账信息"
    cover.append(["供应商月结对账单"])
    cover.merge_cells("A1:B1")
    cover["A1"].font = Font(bold=True, size=15, color="123F55")
    for key in (
        "statement_id",
        "supplier",
        "supplier_code",
        "period",
        "ledger",
        "version",
    ):
        if statement.get(key) is not None:
            cover.append([COLUMNS[key], statement[key]])
    cover.column_dimensions["A"].width = 22
    cover.column_dimensions["B"].width = 35
    for title, records, fields in (
        ("采购及入库", rows, ROW_COLUMNS),
        ("折让入账", statement.get("credits", []), CREDIT_COLUMNS),
    ):
        sheet = book.create_sheet(title)
        sheet.append([COLUMNS.get(key, key) for key in fields])
        for row in records:
            sheet.append([row.get(key) for key in fields])
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for cells in sheet.columns:
            sheet.column_dimensions[cells[0].column_letter].width = max(
                17,
                min(
                    40,
                    max((len(str(cell.value or "")) for cell in cells), default=0) + 4,
                ),
            )
            cells[0].fill = PatternFill("solid", fgColor="174662")
            cells[0].font = Font(bold=True, color="FFFFFF")
            for cell in cells[1:]:
                if cell.data_type == "f":
                    cell.data_type = "s"
    buffer = io.BytesIO()
    book.save(buffer)
    # Stable container timestamps and document properties keep source hashes reproducible.
    canonical = io.BytesIO()
    with ZipFile(buffer) as source, ZipFile(canonical, "w", ZIP_DEFLATED) as output:
        for name in source.namelist():
            data = source.read(name)
            if name == "docProps/core.xml":
                data = re.sub(
                    rb"(<dcterms:modified[^>]*>)[^<]+",
                    rb"\g<1>2026-11-30T00:00:00Z",
                    data,
                )
            output.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)
    return canonical.getvalue()
