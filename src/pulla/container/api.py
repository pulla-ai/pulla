"""HTTP routes for 云电脑 (account container) status and account env vars.

Mounted by HarnessApp.routes(). Env var values are write-only: no route
returns them.
"""

from __future__ import annotations


def container_routes(app) -> list:
    from starlette.concurrency import run_in_threadpool
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    from pulla.container.docker import ContainerError, manager_for, runtime_mode
    from pulla.container.env import AccountEnv
    from pulla.container import local_env

    env_store = AccountEnv(app.data_dir)

    def _mode() -> str:
        return runtime_mode(getattr(app, "_environ", None))

    def manager():
        return manager_for(app.data_dir)

    async def _body(request) -> dict:
        if request.headers.get("content-type", "").startswith("application/json"):
            try:
                data = await request.json()
            except ValueError:
                return {}
            return data if isinstance(data, dict) else {}
        return {}

    def _status(actor: str) -> dict:
        mode = _mode()
        if mode == "local":
            from pulla.container.local_sandbox import sandbox_status
            state, reason = sandbox_status()
            local = local_env.status(app.data_dir, actor, sessions=getattr(app, "sessions", None))
            if state != "ok":
                local.update(state=state, state_label="准备中" if state == "preparing" else "执行已暂停")
            return {
                "mode": "local",
                "enabled": state == "ok",
                "enable_hint": reason,
                "local": local,
                "container": None,
                "env": env_store.names(actor),
            }
        payload = {"mode": "docker", "enabled": True, "enable_hint": ""}
        try:
            payload["container"] = manager().status(actor, sessions=getattr(app, "sessions", None))
        except ContainerError as exc:
            payload["container"] = {"state": "unavailable", "state_label": "不可用", "docker_error": str(exc)}
        except Exception as exc:  # status must never 500 the settings page
            payload["container"] = {"state": "unavailable", "state_label": "不可用", "docker_error": exc.__class__.__name__}
        payload["env"] = env_store.names(actor)
        return payload

    async def status(request):
        actor = app._actor(request)
        return JSONResponse(await run_in_threadpool(_status, actor))

    async def action(request):
        actor = app._actor(request)
        if _mode() == "local":
            return JSONResponse({"error": "当前为本地运行模式，无需启停或重启容器"}, status_code=409)
        verb = request.path_params["action"]
        ops = {"start": "start", "wake": "start", "sleep": "sleep", "stop": "sleep", "restart": "restart"}
        if verb not in ops:
            return JSONResponse({"error": "不支持的操作"}, status_code=400)
        mgr = manager()
        try:
            await run_in_threadpool(getattr(mgr, ops[verb]), actor)
        except ContainerError as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        return JSONResponse(await run_in_threadpool(_status, actor))

    async def list_env(request):
        return JSONResponse({"env": env_store.names(app._actor(request))})

    async def put_env(request):
        actor = app._actor(request)
        payload = await _body(request)
        value = payload.get("value")
        if not isinstance(value, str):
            raise ValueError("请填写变量值")
        item = env_store.put(actor, request.path_params["name"], value)
        return JSONResponse({"item": item, "env": env_store.names(actor)})

    async def delete_env(request):
        actor = app._actor(request)
        env_store.delete(actor, request.path_params["name"])
        return JSONResponse({"ok": True, "env": env_store.names(actor)})

    def _python_status(actor: str) -> dict:
        if _mode() == "local":
            return local_env.python_packages(app.data_dir, actor)
        try:
            return manager().python_packages(actor)
        except ContainerError as exc:
            return {
                "mode": "docker",
                "available": False,
                "running": False,
                "reason": str(exc),
                "python_version": "",
                "packages": [],
                "user_count": 0,
                "total_count": 0,
            }

    async def python_status(request):
        actor = app._actor(request)
        return JSONResponse(await run_in_threadpool(_python_status, actor))

    async def python_install(request):
        actor = app._actor(request)
        payload = await _body(request)
        packages = payload.get("packages")
        try:
            if _mode() == "local":
                result = await run_in_threadpool(local_env.install_python_packages, app.data_dir, packages, actor)
            else:
                result = await run_in_threadpool(manager().install_python_packages, actor, packages)
        except ContainerError as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        return JSONResponse(result)

    async def python_reset(request):
        actor = app._actor(request)
        if _mode() == "local":
            return JSONResponse(
                {"error": "本地模式的 Python 扩展包按账号安装，暂不支持一键重置。"},
                status_code=409,
            )
        try:
            result = await run_in_threadpool(manager().reset_python_packages, actor)
        except ContainerError as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        return JSONResponse(result)

    wrap = app._catch
    return [
        Route("/api/runtime/container", wrap(status), methods=["GET"]),
        Route("/api/runtime/container/{action}", wrap(action), methods=["POST"]),
        Route("/api/runtime/env", wrap(list_env), methods=["GET"]),
        Route("/api/runtime/env/{name}", wrap(put_env), methods=["PUT"]),
        Route("/api/runtime/env/{name}", wrap(delete_env), methods=["DELETE"]),
        Route("/api/runtime/python", wrap(python_status), methods=["GET"]),
        Route("/api/runtime/python/install", wrap(python_install), methods=["POST"]),
        Route("/api/runtime/python/reset", wrap(python_reset), methods=["POST"]),
    ]
