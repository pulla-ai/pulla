"""DockerRuntime: the SDK runtime with the CLI running inside the account container.

Everything host-side stays the same as SdkRuntime (hooks, in-process MCP
tools, permission prompts, streaming): only the CLI process moves. The SDK
launches a small wrapper (`docker exec -i ... claude`) instead of the bundled
macOS binary, and the stream-json control protocol rides over stdio.

Containerized execution is mandatory: when Docker or the account container is
unavailable, the turn fails with an actionable container error instead of
falling back to host execution.
"""

from __future__ import annotations

import logging
from uuid import uuid4
from pathlib import Path

from pulla.container.docker import (
    CONTAINER_CLAUDE_DIR,
    CONTAINER_SESSIONS_DIR,
    ContainerError,
    ContainerManager,
    manager_for,
    sync_transcript,
)
from pulla.harness.runtime import ModelCredential, TurnController, TurnRequest
from pulla.container.control import ControlLease
from pulla.sdkhost.runtime import SdkRuntime

LOGGER = logging.getLogger("pulla.sdkhost.docker")


class DockerRuntime(SdkRuntime):
    name = "docker"
    container_envelope = True

    def __init__(self, *, credential: ModelCredential, manager: ContainerManager | None = None,
                 data_dir=None, client_factory=None):
        super().__init__(credential=credential, client_factory=client_factory)
        self._manager = manager
        self._data_dir = Path(data_dir).resolve() if data_dir else None
        self._plans: dict[str, dict] = {}
        self._leases: dict[str, Path] = {}

    def _manager_for(self, request: TurnRequest) -> ContainerManager:
        if self._manager is not None:
            return self._manager
        data_dir = self._data_dir or (Path(request.data_root) if request.data_root else Path(request.workspace).parents[3])
        return manager_for(data_dir)

    def run(self, request: TurnRequest, controller: TurnController) -> dict:
        if not self.credential.configured:
            return {"text": "尚未配置对话模型，请在模型设置中选择可用模型。", "status": "error", "error_code": "auth", "runtime": self.name, "tool_trace": [], "model_configured": False}
        manager = self._manager_for(request)
        request.data_root = manager.data_dir
        controller.emit("status", phase="container_starting")
        reason = manager.ineligible(request)
        name = None
        if reason is None:
            try:
                from pulla.execution import run_blocking
                name = run_blocking(lambda: manager.ensure(request.actor), timeout=90)
            except ContainerError as exc:
                reason = str(exc)
            except Exception as exc:
                LOGGER.warning("container ensure failed: %s", exc.__class__.__name__)
                reason = "云电脑启动失败"
        if controller.stopped():
            return {"text": "已停止", "status": "stopped", "runtime": self.name}
        host_cfg = Path(request.config_root) if request.config_root else None
        paths = manager.paths(request.actor)
        if reason is not None:
            message = f"云电脑容器不可用：{reason}"
            controller.emit("error", message=message, code="container")
            return {
                "text": message,
                "error_code": "container",
                "status": "error",
                "tool_trace": [],
                "model_configured": True,
                "runtime": self.name,
            }

        if host_cfg is not None:
            sync_transcript(host_cfg, paths["claude"], request.sdk_session_id)
        self._plans[request.session_id] = {"actor": request.actor, "manager": manager, "container": name}
        run_id = request.turn_id or str(uuid4())
        self._plans[request.session_id]["run_id"] = run_id
        lease = ControlLease(paths["claude"], identity=run_id,
                             stopped=lambda: controller.stopped() or request.session_id in self._stop)
        self._leases[request.session_id] = lease.path
        manager.begin(request.actor)
        try:
            controller.emit("status", phase="container", runtime=self.name, container=name)
            result = super().run(request, controller)
        finally:
            lease.close()
            self._leases.pop(request.session_id, None)
            manager.end(request.actor)
            self._plans.pop(request.session_id, None)
            (paths["bin"] / f"claude-exec-{run_id}.sh").unlink(missing_ok=True)
        if host_cfg is not None:
            for sid in {request.sdk_session_id, (result or {}).get("sdk_session_id"), request.session_id}:
                sync_transcript(paths["claude"], host_cfg, sid)
        return result

    def interrupt(self, session_id: str):
        super().interrupt(session_id)
        lease = self._leases.get(session_id)
        if lease:
            lease.unlink(missing_ok=True)

    def _workspace_roots(self, request: TurnRequest):
        from dataclasses import replace

        roots = super()._workspace_roots(request)
        vws = f"{CONTAINER_SESSIONS_DIR}/{Path(request.workspace).resolve().name}"
        return replace(roots, virtual_workspace=request.file_access.cwd if request.file_access else vws)

    def _build_options(self, request: TurnRequest, **kwargs):
        options = super()._build_options(request, **kwargs)
        plan = self._plans.get(request.session_id)
        if not plan:
            raise ContainerError("缺少容器执行计划，拒绝在宿主运行")
        manager: ContainerManager = plan["manager"]
        env = dict(getattr(options, "env", {}) or {})
        from pulla.container.docker import rewrite_proxy_url
        if env.get("ANTHROPIC_BASE_URL"):
            env["ANTHROPIC_BASE_URL"] = rewrite_proxy_url(env["ANTHROPIC_BASE_URL"])
        env["CLAUDE_CONFIG_DIR"] = CONTAINER_CLAUDE_DIR
        env["PULLA_RUN_ID"] = plan["run_id"]
        options.env = env
        options.cli_path = str(manager.exec_wrapper(plan["actor"], env))
        # The container is the sandbox boundary; the CLI's own bwrap sandbox
        # is not available inside it. PreToolUse policy still applies.
        if hasattr(options, "sandbox"):
            options.sandbox = {"enabled": False}
        return options
