"""One lazy browser worker process (node worker.mjs) per account.

The worker speaks newline-delimited JSON on stdin/stdout:

    -> {"id": "...", "op": "open", "params": {...}, "workspace": "/abs/session/dir"}
    <- {"id": "...", "result": {...}} | {"id": "...", "error": "...", "guidance": "..."}

The Chrome profile and saved login state live in the account's browser
directory (``accounts/<actor>/browser``), so every conversation of the same
account sees the same enterprise logins. Downloads and screenshots go to the
conversation folder passed with each request.
"""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

LOGGER = logging.getLogger(__name__)
WORKER_DIR = Path(__file__).with_name("worker")
WORKER = WORKER_DIR / "worker.mjs"
_WORKER_EXITED = object()

# Ops that never touch the agent queue and never restart the runtime on timeout.
VIEW_OPS = frozenset({"status", "takeover", "release", "ui_select", "ensure_view", "preview", "human"})


class BrowserRuntimeError(RuntimeError):
    pass


class BrowserWorker:
    def __init__(
        self,
        *,
        node: str = "",
        state_dir: Path,
        host_state_dir: Path | None = None,
        env: dict[str, str],
        options: dict[str, Any] | None = None,
        worker: Path = WORKER,
        command: list[str] | tuple[str, ...] | None = None,
        cwd: Path | None = None,
        runtime_kind: str = "local",
        launcher=None,
    ) -> None:
        self.launcher = launcher
        self._lease = None
        self.node = node
        self.state_dir = Path(state_dir)
        self.host_state_dir = Path(host_state_dir) if host_state_dir is not None else None
        self.env = dict(env)
        self.options = dict(options or {})
        self.worker = Path(worker)
        self.command = list(command) if command else None
        self.cwd = Path(cwd) if cwd else (None if command else self.worker.parent)
        self.runtime_kind = runtime_kind
        self._process: asyncio.subprocess.Process | None = None
        self._reader: asyncio.Task | None = None
        self._stderr: asyncio.Task | None = None
        self._start_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self._pending: dict[str, asyncio.Future] = {}
        self._recovery_note: str | None = None
        self._stderr_tail: list[str] = []
        self.last_used = time.monotonic()
        self.state: dict[str, Any] = self._empty_state()

    @staticmethod
    def _empty_state() -> dict:
        return {"available": True, "started": False, "tabs": [], "control": "agent"}

    @property
    def running(self) -> bool:
        return self._process is not None and self._process.returncode is None

    async def _start(self, workspace: str) -> None:
        async with self._start_lock:
            if self.running:
                return
            recovered = self._process is not None
            await self._reap()
            if self._lease:
                self._lease.close()
                self._lease = None
            if self.host_state_dir is not None:
                self.host_state_dir.mkdir(parents=True, exist_ok=True)
            elif self.runtime_kind != "docker":
                self.state_dir.mkdir(parents=True, exist_ok=True)
            self._stderr_tail = []
            if self.launcher:
                self.command, self._lease = await asyncio.to_thread(self.launcher)
            argv = self.command if self.command else [self.node, str(self.worker)]
            try:
                self._process = await asyncio.create_subprocess_exec(
                    *argv,
                    # Give the Windows account launcher its own hidden console.
                    # The restricted worker and its children inherit that console.
                    creationflags=(
                        subprocess.CREATE_NO_WINDOW
                        if sys.platform == "win32" and self.runtime_kind == "local" and self.launcher else 0
                    ),
                    cwd=str(self.cwd) if self.cwd else None,
                    env=self.env,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    limit=32 * 1024 * 1024,
                )
            except BaseException:
                if self._lease:
                    self._lease.close()
                    self._lease = None
                raise
            self._reader = asyncio.create_task(self._read(), name="pulla-browser-output")
            self._stderr = asyncio.create_task(self._drain_stderr(), name="pulla-browser-stderr")
            try:
                await self._exchange(
                    "initialize",
                    {"workspace": workspace, "state_dir": str(self.state_dir), **self.options},
                    workspace=workspace,
                    timeout=15,
                )
            except BaseException:
                await self.close()
                raise
            if recovered:
                self._recovery_note = (
                    "浏览器进程退出后已重启：页面里的脚本变量和未保存的表单已丢失，"
                    "已尝试恢复保存的登录状态和当前网址，请先查看页面再继续。"
                )

    async def _reap(self) -> None:
        for task in (self._reader, self._stderr):
            if task is not None:
                await asyncio.gather(task, return_exceptions=True)
        self._reader = self._stderr = None
        self._process = None

    async def _drain_stderr(self) -> None:
        process = self._process
        assert process and process.stderr
        while line := await process.stderr.readline():
            text = line.decode(errors="replace").strip()[:500]
            self._stderr_tail = (self._stderr_tail + [text])[-20:]
            LOGGER.debug("Browser worker: %s", text)

    async def _read(self) -> None:
        process = self._process
        assert process and process.stdout
        try:
            while line := await process.stdout.readline():
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                state = item.get("state")
                if isinstance(state, dict) and state:
                    self.state = state
                future = self._pending.pop(str(item.get("id")), None)
                if future is not None and not future.done():
                    if "error" in item:
                        future.set_exception(
                            BrowserRuntimeError(f"{item['error']}\n{item.get('guidance', '')}".strip())
                        )
                    else:
                        future.set_result(item.get("result", {}))
        finally:
            self.state = self._empty_state()
            for future in list(self._pending.values()):
                if not future.done():
                    future.set_result(_WORKER_EXITED)
            self._pending.clear()

    async def _exit_message(self, process: asyncio.subprocess.Process, op: str) -> str:
        # EOF, stderr and the process exit notification can arrive in any order.
        # Bound the wait in case a descendant still holds a pipe.
        try:
            async with asyncio.timeout(0.5):
                await process.wait()
                if self._stderr:
                    await asyncio.shield(self._stderr)
        except (TimeoutError, ConnectionError):
            pass
        message = ("内置浏览器启动失败，工作进程在初始化完成前退出。" if op == "initialize" else
                   "浏览器进程已断开，页面脚本变量已丢失；下次调用会尝试恢复登录状态和当前网址。")
        code = process.returncode
        if code is not None:
            message += f" 退出码 0x{code:08X}" if code > 0x7fffffff else f" 退出码 {code}"
        tail = " | ".join(self._stderr_tail[-3:])
        return message + (f" ({tail})" if tail else "")

    async def _exchange(self, op: str, params: dict, *, workspace: str, timeout: float) -> dict:
        process = self._process
        assert process and process.stdin
        identity = uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self._pending[identity] = future

        async def send_and_wait():
            async with self._write_lock:
                if self._reader and self._reader.done():
                    return _WORKER_EXITED
                message = {"id": identity, "op": op, "params": params, "workspace": workspace}
                try:
                    process.stdin.write((json.dumps(message, ensure_ascii=False) + "\n").encode())
                    await process.stdin.drain()
                except (BrokenPipeError, ConnectionResetError):
                    return _WORKER_EXITED
            return await future

        try:
            result = await asyncio.wait_for(send_and_wait(), timeout)
            if result is _WORKER_EXITED:
                raise BrowserRuntimeError(await self._exit_message(process, op))
            return result
        finally:
            self._pending.pop(identity, None)

    async def request(self, op: str, params: dict | None = None, *, workspace: str, timeout: float = 120) -> dict:
        self.last_used = time.monotonic()
        if op in {"status", "preview"} and not self.running and not (params or {}).get("start"):
            return self._empty_state()
        if op == "human" and not self.running:
            raise BrowserRuntimeError("请先接管浏览器再操作。")
        await self._start(workspace)
        try:
            result = await self._exchange(op, params or {}, workspace=workspace, timeout=timeout)
        except (TimeoutError, asyncio.TimeoutError) as exc:
            # Stop execution, not just the caller's wait. The next call restores
            # persisted profile/URL; never silently retry an uncertain action.
            stopped = op not in VIEW_OPS
            if stopped:
                await self.abort()
                recovery = "浏览器已停止，页面脚本变量和未保存表单已丢失；下次调用会尝试恢复登录状态和当前网址。"
            else:
                recovery = "查看/接管请求超时，浏览器没有重启。"
            hint = (
                "长循环请把进度写到文件，拆成多次调用，或调大 timeout_s（最大 900）。"
                if op == "execute"
                else "等待可见元素、网址、文字或 load/domcontentloaded，不要用 networkidle。"
            )
            raise BrowserRuntimeError(f"浏览器操作 {op} 超过 {timeout:g} 秒。{recovery}{hint}") from exc
        if isinstance(result, dict):
            if op == "preview":
                # Refresh the status cache without retaining any image data.
                keys = ("started", "control", "reason", "tabs", "active_tab", "last_error")
                self.state.update({key: result[key] for key in keys if key in result})
            else:
                state = result.get("state") or (result if "tabs" in result else None)
                if isinstance(state, dict):
                    self.state = state
            if self._recovery_note:
                result["recovered"] = True
                result["recovery_note"] = self._recovery_note
                self._recovery_note = None
        return result

    async def abort(self):
        """Kill a worker executing an uncertain action; never silently replay it."""
        if self._lease:
            self._lease.close()
            self._lease = None
        process = self._process
        if process is not None and process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        await self.close()
        self._recovery_note = "上一条浏览器操作已中断。请先观察页面确认结果，再决定是否继续。"

    async def close(self) -> None:
        if self._lease:
            self._lease.close()
            self._lease = None
        process, self._process = self._process, None
        if process is not None and process.returncode is None:
            try:
                if process.stdin:
                    process.stdin.close()
            except Exception:
                pass
            try:
                await asyncio.wait_for(process.wait(), 4)
            except (TimeoutError, asyncio.TimeoutError):
                try:
                    process.terminate()
                    await asyncio.wait_for(process.wait(), 3)
                except (ProcessLookupError, TimeoutError, asyncio.TimeoutError):
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                    await process.wait()
        for task in (self._reader, self._stderr):
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self._reader = self._stderr = None
        self.state = {**self._empty_state(), "reset": True}
