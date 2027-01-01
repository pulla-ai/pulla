"""Stateless MCP Streamable HTTP transport. Web login and personal MCP credentials are disjoint."""

import json
import logging
from urllib.parse import urlsplit

from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from pulla import __version__ as SERVER_VERSION
from pulla.mcp_server import tools, ui
from pulla.templates.access import Forbidden
from pulla.work.errors import Missing, MissingPersonalCredentials

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
MAX_BODY = 96 * 1024 * 1024
NO_STORE = {"Cache-Control": "no-store"}


def fail(code, message, rid=None, status=200, headers=None):
    return JSONResponse(
        {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}},
        status,
        headers={**NO_STORE, **(headers or {})},
    )


def readable(data):
    if data.get("needs_pairing"):
        body = data["message"]
    elif "visible_templates" in data:
        availability = "已开放管理工具" if data["allow_admin"] else "可办单和查阅"
        body = f"当前账号 {data['actor']}，可见工单模板 {data['visible_templates']} 个。此凭证{availability}。"
        if data.get("skills", {}).get("items"):
            body += "\n技能目录（正文按需读取）\n" + json.dumps(data["skills"], ensure_ascii=False)
    else:
        # Keep full fields available to text-only clients, including the unchanged original file.
        fields = {k: v for k, v in data.items() if k != "web_url"}
        lead = data.get("next") or data.get("focus") or data.get("subject") or ""
        body = (str(lead) + "\n" if lead else "") + json.dumps(
            fields, ensure_ascii=False, separators=(",", ":")
        )
    if data.get("web_url"):
        body += "\n在 Pulla 网页核对或继续办理：" + data["web_url"]
    return body


def reject_constant(value):
    raise ValueError(f"无效的 JSON 数字 {value}")


def dispatch(ctx, method, p):
    if method == "initialize":
        version = p.get("protocolVersion")
        return {
            "protocolVersion": version if version in VERSIONS else VERSIONS[0],
            "capabilities": {"tools": {}, "resources": {}, "prompts": {}},
            "serverInfo": {"name": "pulla", "version": SERVER_VERSION},
            "instructions": (
                "成果流按交付物坍缩，不预设解题 Workflow。开单查 pulla_list_templates 并征得同意。"
                "pulla_query_source 查授权原账，pulla_list_skills 查方法。历史按需查，现状凭当前证据，区分规定和建议。"
                "核对回执原文后用 pulla_submit_step(receipt_ids) 采纳，带 revision。回执和归档不证明业务成功。"
                "写入须本人确认或本步授权，试写限授权样本。尊重拒绝。发布和跳过必经步骤由本人操作。"
            ),
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": tools.descriptions(ctx)}
    if method == "resources/list":
        return {"resources": ui.resources()}
    if method == "resources/read":
        return {"contents": [ui.resource(p["uri"])]}
    if method == "prompts/list":
        return {"prompts": tools.prompts(ctx)}
    if method == "prompts/get":
        return tools.prompt(ctx, p["name"])
    if method == "tools/call":
        try:
            meta = p.get("_meta", {})
            if not isinstance(meta, dict) or not isinstance(p.get("name"), str):
                raise ValueError("工具调用格式无效")
            data = tools.call(ctx, p["name"], p.get("arguments", {}), meta)
            return {
                "content": [{"type": "text", "text": readable(data)}],
                "structuredContent": data,
            }
        except MissingPersonalCredentials as exc:
            return {"isError": True, "content": [{"type": "text", "text": f"{exc}\n{ctx.base}/me/settings?tab=credentials"}]}
        except (
            ValueError,
            Forbidden,
            Missing,
            KeyError,
            TypeError,
            AttributeError,
        ) as exc:
            message = (
                str(exc)
                if isinstance(exc, (ValueError, Forbidden, Missing))
                else "工具参数不完整或格式不正确"
            )
            return {"isError": True, "content": [{"type": "text", "text": message}]}
    raise NotImplementedError


def routes(board, config):
    app = board.app
    strict_pairing = config.get("PULLA_MCP_STRICT_CARD_PAIRING") == "1"
    public = (config.get("PULLA_MCP_PUBLIC_URL") or "").rstrip("/")
    if public:
        parsed = urlsplit(public)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.netloc
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("PULLA_MCP_PUBLIC_URL 需要有效的 HTTP(S) 公网地址")
        public = public.removesuffix("/mcp")
    origins = {
        s.strip().rstrip("/")
        for s in config.get("PULLA_CORS_ORIGINS", "").split(",")
        if s.strip()
    }

    async def endpoint(req):
        base = public or str(req.base_url).rstrip("/")
        if not public and req.headers.get("x-forwarded-proto") in ("https", "http"):
            base = req.headers["x-forwarded-proto"] + "://" + req.url.netloc
        origin = req.headers.get("origin")
        same_origin = "{0.scheme}://{0.netloc}".format(urlsplit(base))
        if origin and origin not in origins | {same_origin}:
            return fail(-32000, "来源不受信任", status=403)
        if req.method != "POST":
            return fail(
                -32000, "此端点使用 POST", status=405, headers={"Allow": "POST"}
            )
        scheme, _, bearer = req.headers.get("authorization", "").partition(" ")
        accounts = app.accounts
        pat = (
            await run_in_threadpool(accounts.resolve_pat, bearer)
            if scheme.lower() == "bearer"
            else None
        )
        if not pat:
            return fail(
                -32001,
                "接入凭证无效、过期或已吊销",
                status=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
        if req.headers.get("mcp-protocol-version", VERSIONS[0]) not in VERSIONS:
            return fail(-32600, "不支持此 MCP 协议版本", status=400)
        if (
            req.headers.get("content-type", "").split(";")[0].strip()
            != "application/json"
        ):
            return fail(-32600, "请发送 application/json", status=415)
        accept = req.headers.get("accept", "*/*")
        if "*/*" not in accept and "application/json" not in accept:
            return fail(-32600, "客户端需要接受 JSON 响应", status=406)
        raw = bytearray()
        async for chunk in req.stream():
            if len(raw) + len(chunk) > MAX_BODY:
                return fail(
                    -32600, "请求过大。单份文件最多 64 MiB，请分次提交", status=413
                )
            raw.extend(chunk)
        try:
            msg = json.loads(raw, parse_constant=reject_constant)
        except (ValueError, RecursionError):
            return fail(-32700, "无效的 JSON", status=400)
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return fail(-32600, "需要单条 JSON-RPC 2.0 消息", status=400)
        method, rid, p = msg.get("method"), msg.get("id"), msg.get("params", {})
        if (
            not isinstance(method, str)
            or not isinstance(p, dict)
            or ("id" in msg and type(rid) not in (str, int))
        ):
            return fail(-32600, "请求格式不正确", status=400)
        if "id" not in msg:
            if method.startswith("notifications/"):
                return Response(status_code=202, headers=NO_STORE)
            return fail(-32600, "此请求需要 id", status=400)
        if method == "initialize":
            client = p.get("clientInfo")
            if (
                not isinstance(client, dict)
                or not isinstance(client.get("name"), str)
                or not isinstance(p.get("protocolVersion"), str)
            ):
                return fail(-32602, "握手缺少客户端名称或协议版本", rid)
            pat = await run_in_threadpool(accounts.resolve_pat, bearer, client["name"])
            if not pat:
                return fail(
                    -32001, "接入凭证已失效", rid, 401, {"WWW-Authenticate": "Bearer"}
                )
        try:
            result = await run_in_threadpool(
                lambda: dispatch(tools.Context(board, pat, base, strict_pairing), method, p)
            )
        except NotImplementedError:
            return fail(-32601, "未知方法", rid)
        except (KeyError, Missing, ValueError, TypeError, AttributeError):
            return fail(-32602, "请求的资源不可用或参数无效", rid)
        except Exception:
            logging.getLogger("pulla.mcp_server").exception("mcp_request_failed")
            return fail(-32603, "服务暂时不可用，请凭请求编号查询", rid)
        return JSONResponse(
            {"jsonrpc": "2.0", "id": rid, "result": result}, headers=NO_STORE
        )

    async def tokens(req):
        actor = app._actor(req)
        accounts = app.accounts
        if req.method == "GET":
            return JSONResponse({"tokens": accounts.list_pats(actor)}, headers=NO_STORE)
        if req.method == "DELETE":
            if not accounts.revoke_pats(actor, req.path_params["tid"]):
                raise Missing("找不到这份凭证")
            return Response(status_code=204, headers=NO_STORE)
        data = await req.json()
        if not isinstance(data, dict):
            raise ValueError("请填写凭证选项")
        info = accounts.create_pat(
            actor,
            data.get("label", ""),
            data.get("expires_days", 90),
            data.get("allow_admin", False),
        )
        return JSONResponse(info, 201, headers=NO_STORE)

    async def token_config(req):
        info = await run_in_threadpool(app.accounts.pat_config, app._actor(req), req.path_params["tid"])
        return JSONResponse({**info, "endpoint": f"{public}/mcp" if public else None}, headers=NO_STORE)

    async def bulk(req):
        app.access.require_super_admin(app._actor(req))
        return JSONResponse(
            {"revoked": app.accounts.revoke_pats(req.path_params["actor"])},
            headers=NO_STORE,
        )

    async def card(req):
        actor = app._actor(req)
        if req.method == "POST":
            # Explicit Web-session bearer and JSON prevent cookie-driven cross-site confirmation.
            if not req.headers.get("authorization", "").lower().startswith(
                "bearer "
            ) or await req.json() != {"approve": True}:
                raise Forbidden("请登录 Pulla 后确认此卡片")
        return JSONResponse(
            app.accounts.inspect_card(
                actor, req.path_params["gid"], approve=req.method == "POST"
            ),
            headers=NO_STORE,
        )

    return [
        Route("/mcp", endpoint, methods=["GET", "POST", "DELETE"]),
        Route("/api/me/tokens", app._catch(tokens), methods=["GET", "POST"]),
        Route("/api/me/tokens/{tid}/config", app._catch(token_config), methods=["POST"]),
        Route("/api/me/tokens/{tid}", app._catch(tokens), methods=["DELETE"]),
        Route(
            "/api/admin/accounts/{actor}/tokens", app._catch(bulk), methods=["DELETE"]
        ),
        Route("/api/me/mcp-cards/{gid}", app._catch(card), methods=["GET", "POST"]),
    ]
