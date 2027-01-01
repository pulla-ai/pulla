"""HTTP routes for the browser pane: frame preview and human takeover.

Mounted by ``HarnessApp.routes()``. Every call is scoped to the signed-in
account; the account's browser is the only one reachable. Typed text is
forwarded to the page and never logged or returned.
"""

from __future__ import annotations

import asyncio
import anyio
import secrets
import threading
import time

from pulla.browser.runtime import BrowserNotReady

VNC_TICKET_TTL_S = 30.0

INPUT_KINDS = {
    "click",
    "double_click",
    "right_click",
    "drag",
    "move",
    "scroll",
    "type",
    "insert",
    "press",
    "goto",
    "back",
    "forward",
    "reload",
    "select_tab",
}


def browser_status_payload(app, actor: str) -> dict:
    from pulla.browser.net import default_web

    status = dict(app.browser.status(actor))
    status["web"] = default_web().status()
    return status


def browser_routes(app) -> list:
    from starlette.concurrency import run_in_threadpool
    from starlette.responses import JSONResponse
    from starlette.routing import Route, WebSocketRoute
    from starlette.websockets import WebSocketDisconnect

    ticket_lock = threading.Lock()
    tickets: dict[str, tuple[str, float]] = {}

    def _issue_ticket(actor: str) -> str:
        now = time.monotonic()
        token = secrets.token_urlsafe(24)
        with ticket_lock:
            expired = [k for k, (_, exp) in tickets.items() if exp <= now]
            for k in expired:
                tickets.pop(k, None)
            if len(tickets) >= 64:
                oldest = sorted(tickets.items(), key=lambda kv: kv[1][1])[:16]
                for k, _ in oldest:
                    tickets.pop(k, None)
            tickets[token] = (actor, now + VNC_TICKET_TTL_S)
        return token

    def _consume_ticket(token: str) -> str | None:
        if not token:
            return None
        now = time.monotonic()
        with ticket_lock:
            entry = tickets.pop(token, None)
        if not entry or entry[1] <= now:
            return None
        return entry[0]

    async def _body(request) -> dict:
        try:
            data = await request.json()
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    def _view(actor: str, op: str, params: dict | None = None) -> dict:
        view = getattr(app.browser, "view", None)
        if not callable(view) or not app.browser.available():
            raise BrowserNotReady((app.browser.status(actor) or {}).get("reason") or "浏览器暂时不可用。")
        return view(actor, op, params or {})

    def _reply(result: dict) -> JSONResponse:
        if isinstance(result, dict) and result.get("error") and not result.get("data"):
            return JSONResponse({"error": result["error"], **({"busy": True} if result.get("busy") else {})}, status_code=409)
        return JSONResponse(result)

    async def preview(request):
        actor = app._actor(request)
        start = request.query_params.get("start") in {"1", "true"}
        params: dict = {"start": start}
        for key in ("tab", "width", "height", "after"):
            if request.query_params.get(key):
                params[key] = request.query_params[key]
        try:
            result = await run_in_threadpool(_view, actor, "preview", params)
        except BrowserNotReady as exc:
            return JSONResponse({"error": str(exc), "available": False}, status_code=503)
        response = _reply(result)
        response.headers["Cache-Control"] = "no-store"
        return response

    async def takeover(request):
        actor = app._actor(request)
        try:
            return _reply(await run_in_threadpool(_view, actor, "takeover"))
        except BrowserNotReady as exc:
            return JSONResponse({"error": str(exc), "available": False}, status_code=503)

    async def release(request):
        actor = app._actor(request)
        try:
            return _reply(await run_in_threadpool(_view, actor, "release"))
        except BrowserNotReady as exc:
            return JSONResponse({"error": str(exc), "available": False}, status_code=503)

    async def human_input(request):
        actor = app._actor(request)
        payload = await _body(request)
        kind = payload.get("kind")
        if kind not in INPUT_KINDS:
            raise ValueError("不支持的操作")
        params = {
            key: payload[key]
            for key in ("kind", "x", "y", "x2", "y2", "steps", "dx", "dy", "text", "key", "url", "tab", "click_count")
            if key in payload
        }
        try:
            return _reply(await run_in_threadpool(_view, actor, "input", params))
        except BrowserNotReady as exc:
            return JSONResponse({"error": str(exc), "available": False}, status_code=503)

    async def close(request):
        actor = app._actor(request)
        try:
            return _reply(await run_in_threadpool(_view, actor, "close"))
        except BrowserNotReady as exc:
            return JSONResponse({"error": str(exc), "available": False}, status_code=503)

    async def view_ticket(request):
        actor = app._actor(request)
        payload = await _body(request)
        vnc_fn = getattr(app.browser, "vnc_command", None)
        if not callable(vnc_fn) or not app.browser.available():
            return JSONResponse({"error": "当前浏览器不支持实时画面流"}, status_code=409)
        if payload.get("start"):
            try:
                started = await run_in_threadpool(_view, actor, "ensure_view")
            except BrowserNotReady as exc:
                return JSONResponse({"error": str(exc), "available": False}, status_code=503)
            if isinstance(started, dict) and started.get("error"):
                return JSONResponse({"error": started["error"]}, status_code=503)
        cmd = await run_in_threadpool(vnc_fn, actor)
        if not cmd:
            return JSONResponse({"error": "容器内浏览器实时画面尚未就绪"}, status_code=503)
        return JSONResponse({"ticket": _issue_ticket(actor)})

    async def vnc_ws(websocket):
        ticket = websocket.query_params.get("ticket") or ""
        actor = _consume_ticket(ticket)
        if not actor:
            await websocket.close(code=4403)
            return
        vnc_fn = getattr(app.browser, "vnc_command", None)
        if not callable(vnc_fn):
            await websocket.close(code=4404)
            return
        cmd = await run_in_threadpool(vnc_fn, actor)
        if not cmd:
            await websocket.close(code=1011, reason="Browser display unavailable")
            return
        await websocket.accept()
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )

        async def ws_to_proc():
            assert proc.stdin is not None
            try:
                while True:
                    data = await websocket.receive_bytes()
                    proc.stdin.write(data)
                    await proc.stdin.drain()
            except (WebSocketDisconnect, BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                try:
                    proc.stdin.close()
                except Exception:
                    pass

        async def proc_to_ws():
            assert proc.stdout is not None
            try:
                while True:
                    chunk = await proc.stdout.read(65536)
                    if not chunk:
                        break
                    await websocket.send_bytes(chunk)
            except (WebSocketDisconnect, RuntimeError, OSError):
                pass

        t1 = asyncio.create_task(ws_to_proc())
        t2 = asyncio.create_task(proc_to_ws())
        try:
            done, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                task.exception() if not task.cancelled() else None
        finally:
            # ASGI disconnect may cancel the whole scope. Reap the bridge before
            # that scope/event loop disappears, including its pipe transports.
            with anyio.CancelScope(shield=True):
                for task in (t1, t2):
                    task.cancel()
                await asyncio.gather(t1, t2, return_exceptions=True)
                if proc.returncode is None:
                    try:
                        proc.terminate()
                        await asyncio.wait_for(proc.wait(), 2)
                    except (ProcessLookupError, TimeoutError):
                        try:
                            proc.kill()
                        except ProcessLookupError:
                            pass
                        await proc.wait()
            try:
                await websocket.close()
            except Exception:
                pass

    return [
        Route("/api/browser/preview", app._catch(preview), methods=["GET"]),
        Route("/api/browser/view-ticket", app._catch(view_ticket), methods=["POST"]),
        WebSocketRoute("/api/browser/vnc", vnc_ws),
        Route("/api/browser/takeover", app._catch(takeover), methods=["POST"]),
        Route("/api/browser/release", app._catch(release), methods=["POST"]),
        Route("/api/browser/input", app._catch(human_input), methods=["POST"]),
        Route("/api/browser/close", app._catch(close), methods=["POST"]),
    ]
