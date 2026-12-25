"""Cancellation scopes for platform tools. Process/browser owners register real aborts."""
from __future__ import annotations
import asyncio
from contextvars import ContextVar, copy_context
import threading
import time

CURRENT: ContextVar["ExecutionScope | None"] = ContextVar("pulla_execution", default=None)

class ToolFailure(dict):
    """Explicit Pulla invocation failure. Vendor-supplied fields are ordinary data."""


class ExecutionScope:
    def __init__(self, stopped=lambda: False, timeout=120):
        self.stopped = stopped
        self.deadline = time.monotonic() + timeout
        self.cancelled = threading.Event()
        self._lock = threading.Lock()
        self._aborts = []

    def check(self):
        if self.cancelled.is_set() or self.stopped():
            raise InterruptedError("执行已停止")
        if time.monotonic() >= self.deadline:
            raise TimeoutError("工具执行超时")

    def register(self, abort):
        with self._lock:
            if not self.cancelled.is_set():
                self._aborts.append(abort)
                return
        abort()

    def cancel(self):
        self.cancelled.set()
        with self._lock:
            aborts, self._aborts = self._aborts, []
        for abort in aborts:
            # An abort may need Docker I/O; never block the SDK stop watcher.
            threading.Thread(target=_abort, args=(abort,), daemon=True).start()


def _abort(fn):
    try:
        fn()
    except Exception:
        pass


def check_active():
    scope = CURRENT.get()
    if scope:
        scope.check()


def register_abort(fn):
    scope = CURRENT.get()
    if scope:
        scope.register(fn)


def run_blocking(function, *, timeout=None, discard=None):
    """Stop waiting for preparation promptly. Dispose of resources returned after cancellation."""
    parent = CURRENT.get()
    if parent is None and timeout is None:
        return function()
    scope = ExecutionScope(lambda: bool(parent and (parent.cancelled.is_set() or parent.stopped())),
                           timeout=timeout if timeout is not None else 3600)
    if parent:
        scope.deadline = min(scope.deadline, parent.deadline)
        parent.register(scope.cancel)
    finished = threading.Event()
    lock = threading.Lock()
    outcome = []
    abandoned = False

    def work():
        token = CURRENT.set(scope)
        try:
            scope.check()
            value = function()
            with lock:
                if not abandoned:
                    outcome.append((value, None))
                    return
            if discard:
                discard(value)
        except BaseException as exc:
            with lock:
                outcome.append((None, exc))
        finally:
            CURRENT.reset(token)
            finished.set()

    threading.Thread(target=copy_context().run, args=(work,), daemon=True, name="pulla-prepare").start()
    try:
        while not finished.wait(0.05):
            scope.check()
        scope.check()
    except BaseException:
        with lock:
            abandoned = True
            late = outcome.pop() if outcome else None
        scope.cancel()
        if late and late[1] is None and discard:
            threading.Thread(target=discard, args=(late[0],), daemon=True).start()
        raise
    value, error = outcome[0]
    if error:
        raise error
    return value


async def run_tool(handler, arguments, *, stopped=lambda: False, timeout=120):
    """Bound platform calls without joining an unresponsive Python thread on loop shutdown.

    Arbitrary user code is executed by the container, never by this thread.
    External resource owners must register_abort; cancelling a Future alone is insufficient.
    """
    scope = ExecutionScope(stopped, timeout)
    loop = asyncio.get_running_loop()
    future = loop.create_future()
    token = CURRENT.set(scope)
    context = copy_context()
    CURRENT.reset(token)

    def deliver(value=None, error=None):
        if not future.done():
            if error: future.set_exception(error)
            else: future.set_result(value)

    def work():
        try:
            scope.check()
            value = handler(arguments)
            scope.check()
            outcome = (value, None)
        except BaseException as exc:
            outcome = (None, exc)
        try:
            loop.call_soon_threadsafe(deliver, *outcome)
        except RuntimeError:
            pass

    threading.Thread(target=context.run, args=(work,), daemon=True, name="pulla-tool").start()
    try:
        while not future.done():
            scope.check()
            await asyncio.wait({future}, timeout=0.1)
        return future.result()
    except BaseException:
        scope.cancel()
        future.cancel()
        raise
