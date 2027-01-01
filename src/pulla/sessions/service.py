"""Create, list, continue and run ordinary harness chat sessions."""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from pathlib import Path
from uuid import uuid4

from pulla.browser.runtime import UnavailableBrowser
from pulla.harness.factory import build_runtime, sdk_available
from pulla.harness.runtime import CONFIRMATION_WAIT_SECONDS, PermissionDecision, PermissionRefusal, TurnController, TurnEvent, TurnInputClosed, WorkQuestionClosed
from pulla.sessions.store import SessionStore, _compact_trace
from pulla.sessions.workspace import Workspace, MAX_FILE
from pulla.accounts.paths import account_session_dir, actor_dirname
from pulla.work.errors import Missing, Conflict


MCP_PREPARE_SECONDS = 25
PERMISSION_TIMEOUT = CONFIRMATION_WAIT_SECONDS
PENDING_CONFIRMATION = "本次确认已暂挂，核对完可随时重新发起。"
LOGGER = logging.getLogger("pulla.sessions")
USER_ERROR = "这一轮没能完成，模型没有给出回复。可以点「重试」。"


class StaleContinuation(Conflict):
    def __init__(self):
        super().__init__("成果流或当前步骤已变化，助手未启动。请核对最新成果流后再继续。")


class SessionInputClosed(Conflict):
    """An unaccepted follow-up can be sent as a new turn once the session is idle."""

    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


def _after_compact(history: list, workspace) -> list:
    """After a manual /compact or /clear only messages after the latest marker are replayed."""
    marker = None
    marker_kind = None
    for index, message in enumerate(history):
        kind = (message.get("body") or {}).get("kind")
        if message.get("role") == "system" and kind in {"compact", "clear"}:
            marker = index
            marker_kind = kind
    if marker is None:
        return history
    if marker_kind == "clear":
        return history[marker + 1 :]
    note = "上次整理时的历史摘要（.pulla/progress.md），后续变化见最新记录。"
    try:
        from pulla.sdkhost.progress import progress_path
        path = progress_path(workspace)
        if path.is_file():
            note += "\n\n" + path.read_text(encoding="utf-8")[:3000]
    except OSError:
        pass
    return [{"role": "assistant", "body": {"text": note}}] + history[marker + 1 :]


def _history_without_current(messages, text: str) -> list:
    """Drop the already-stored user utterance so the runtime does not see it twice."""
    history = list(messages or [])
    if not history:
        return history
    last = history[-1]
    if last.get("role") != "user":
        return history
    body = last.get("body") or {}
    if (body.get("text") or "") == text:
        return history[:-1]
    return history




_PHASE_ACTIONS = {
    "preparing": "正在准备会话",
    "tools": "正在准备可用工具",
    "container_starting": "正在连接云电脑",
    "container_ready": "正在连接模型",
    "running": "等待模型推理",
    "thinking": "深度思考中",
    "recovering": "正在恢复会话",
    "retrying": "模型暂时繁忙，正在重试",
    "compacting": "正在整理上下文",
}

_SESSION_HOST_PATH_RE = re.compile(
    r"(?:(?:/private)?/(?:tmp|var|Users|home)/[^\s\"'<>]*?/sessions/[0-9a-fA-F-]{8,64}/|/pulla/sessions/[0-9a-fA-F-]{8,64}/)"
)


_SHARED_HOST_PATH_RE = re.compile(
    r"(?:(?:/private)?/(?:tmp|var|Users|home)/[^\s\"'<>]*?/shared/|/pulla/files/)"
)


def sanitize_display_path(raw: object) -> str:
    """Strip host/container session path prefixes so UI only shows relative filenames."""
    if not isinstance(raw, str):
        return ""
    text = raw.strip().replace("\\", "/")
    if not text:
        return ""
    text = _SESSION_HOST_PATH_RE.sub("", text)
    return _SHARED_HOST_PATH_RE.sub("共享资料库/", text)


_TOOL_ACTIONS = {
    "Read": "读取文件",
    "ReadWorkspaceFile": "读取文件",
    "ReadWorkFile": "读取成果流原件",
    "ReadBoardMaterial": "读取导入材料",
    "ReadSpreadsheet": "查看表格数据",
    "Write": "写入文件",
    "WriteWorkspaceFile": "写入文件",
    "Edit": "修改文件",
    "MultiEdit": "修改文件",
    "NotebookEdit": "修改文件",
    "Bash": "运行处理脚本",
    "Glob": "查找工作区文件",
    "Grep": "搜索文件内容",
    "LS": "查看目录",
    "ListWorkspace": "查看工作区文件",
    "SearchWeb": "检索外部资料",
    "WebSearch": "检索外部资料",
    "FetchWeb": "读取网页资料",
    "WebFetch": "读取网页资料",
    "Browser": "操作浏览器",
    "BrowserExecute": "操作浏览器",
    "CaptureWorkSlot": "正在读取业务数据",
    "QueryWorkSource": "正在查询业务原账",
    "RefreshWorkSnapshot": "正在复查外部快照",
    "PrepareWorkAction": "生成外部变更预览",
    "ReconcileWorkEffect": "正在核对外部回执",
    "PutWorkSlot": "归档成果流原件",
    "PutWorkArtifact": "归档成果流原件",
    "CompleteWorkStep": "完成步骤并归档",
    "ConfirmWorkEvidence": "提交步骤确认",
    "SkipWorkStep": "提议跳过步骤",
    "RedoWorkStep": "重做步骤",
    "CloseWorkStep": "调整成果流范围",
    "RestoreWorkStep": "恢复步骤",
    "ReadWork": "查看当前成果流",
    "ReadWorkHistory": "查阅成果流历史",
    "SearchWorkLedger": "查找成果流",
    "ImportArchivedFiles": "批量导入归档原件",
    "ReadArchivedWork": "查阅归档原件",
    "RestoreWorkFile": "还原留档原件",
    "OpenWork": "发起成果流确认",
    "OpenSubOrder": "发起子成果流",
    "SwitchWorkOrder": "切换成果流",
    "ListWorkTemplates": "查看成果流模板",
    "ListSkills": "查看可用技能",
    "ReadSkill": "阅读技能说明",
    "ListAvailableActions": "查看可用操作",
    "ProposeWorkAction": "发起确认卡片",
    "AskUserQuestion": "等待你的确认",
    "RequestUserInteraction": "等待填写表单",
    "ManageMyWorkspace": "管理个人空间",
    "ManageEnterprise": "管理企业配置",
}

_WORK_REFRESH_TOOLS = frozenset({
    "OpenWork",
    "PutWorkSlot",
    "CompleteWorkStep",
    "PrepareWorkAction",
    "ConfirmWorkEvidence",
    "SkipWorkStep",
    "RedoWorkStep",
    "CloseWorkStep",
    "RestoreWorkStep",
    "ReconcileWorkEffect",
    "CaptureWorkSlot",
    "OpenSubOrder",
    "SwitchWorkOrder",
})


def _readable_action_for_phase(phase: str) -> str:
    return _PHASE_ACTIONS.get(str(phase or "").strip(), "处理中")


def _readable_action_for_tool(name: str, arguments: dict | None = None) -> str:
    short = str(name or "").split("__")[-1]
    action = _TOOL_ACTIONS.get(short, "正在处理")
    return sanitize_display_path(action)


def _clean_filename(raw: object) -> str:
    if not isinstance(raw, str):
        return ""
    cleaned = sanitize_display_path(raw)
    if not cleaned:
        return ""
    base = cleaned.rsplit("/", 1)[-1].strip()
    if not base or base in {".", ".."} or base.startswith("."):
        return ""
    return base


_SCAN_IGNORED_DIRS = frozenset({
    ".pulla",
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "uploads",
    "imports",
})
_INTERMEDIATE_SUFFIXES = frozenset({
    ".py",
    ".pyc",
    ".pyo",
    ".sh",
    ".bash",
    ".zsh",
    ".ps1",
    ".tmp",
    ".temp",
    ".bak",
    ".part",
    ".swp",
    ".swo",
    ".log",
    ".lock",
})


def _is_business_produced_path(raw: object) -> bool:
    """Exclude incoming uploads, restored imports, hidden paths, and temp/helper scripts from produced_files summary."""
    if not isinstance(raw, str):
        return False
    cleaned = sanitize_display_path(raw).strip().replace("\\", "/")
    if not cleaned:
        return False
    parts = [p for p in cleaned.split("/") if p and p != "."]
    if not parts:
        return False
    if any(p.startswith(".") or p in _SCAN_IGNORED_DIRS for p in parts[:-1]):
        return False
    base = parts[-1]
    if not base or base in {".", ".."} or base.startswith("."):
        return False
    suffix = Path(base).suffix.lower()
    if suffix in _INTERMEDIATE_SUFFIXES:
        return False
    return True


def _extract_produced_files(name: str, arguments: dict | None = None) -> list[str]:
    short = str(name or "").split("__")[-1]
    args = arguments if isinstance(arguments, dict) else {}
    found: list[str] = []
    if short in {"Write", "Edit", "MultiEdit", "NotebookEdit", "WriteWorkspaceFile", "PutWorkArtifact"}:
        for key in ("file_path", "path", "filename", "target", "dest", "destination"):
            raw_val = args.get(key)
            if not _is_business_produced_path(raw_val):
                continue
            fn = _clean_filename(raw_val)
            if fn and fn not in found:
                found.append(fn)
    elif short == "PutWorkSlot":
        for item in args.get("workspace_files") or []:
            if not _is_business_produced_path(item):
                continue
            fn = _clean_filename(item)
            if fn and fn not in found:
                found.append(fn)
        for item in args.get("files") or []:
            if isinstance(item, dict):
                raw_fn = item.get("filename")
                if not _is_business_produced_path(raw_fn):
                    continue
                fn = _clean_filename(raw_fn)
                if fn and fn not in found:
                    found.append(fn)
        if isinstance(args.get("uploads"), dict):
            for key in args["uploads"]:
                if not _is_business_produced_path(key):
                    continue
                fn = _clean_filename(key)
                if fn and fn not in found:
                    found.append(fn)
    return found


_WORKSPACE_SCAN_COOLDOWN_SECONDS = 3.0
_USAGE_PERSIST_INTERVAL_SECONDS = 5.0
_USAGE_PERSIST_RATIO_DELTA = 0.02


def _scan_recent_workspace_files(workspace_root: Path, since_ts: float, *, limit: int = 8) -> list[str]:
    found: list[tuple[float, str]] = []
    try:
        checked = 0
        for root, dirs, filenames in os.walk(workspace_root, followlinks=False):
            dirs[:] = [
                d for d in dirs
                if not d.startswith(".") and d not in _SCAN_IGNORED_DIRS
            ]
            for name in filenames:
                checked += 1
                if checked > 240:
                    break
                if name.startswith("."):
                    continue
                item = Path(root) / name
                if item.is_symlink():
                    continue
                try:
                    rel = item.relative_to(workspace_root).as_posix()
                except ValueError:
                    rel = name
                if not _is_business_produced_path(rel):
                    continue
                try:
                    mtime = item.stat().st_mtime
                except OSError:
                    continue
                if mtime >= since_ts - 0.5:
                    fn = _clean_filename(name)
                    if fn:
                        found.append((mtime, fn))
            if checked > 240:
                break
    except OSError:
        return []
    found.sort(key=lambda pair: pair[0])
    deduped: list[str] = []
    for _, fn in found:
        if fn in deduped:
            deduped.remove(fn)
        deduped.append(fn)
    return deduped[-limit:]


def _pending_external_snapshot(work_view: dict | None) -> dict | None:
    if not isinstance(work_view, dict) or not work_view.get("order_id"):
        return None
    steps = [s for s in (work_view.get("steps") or []) if isinstance(s, dict)]
    closed = [s for s in (work_view.get("closed_steps") or []) if isinstance(s, dict)]
    labels = {s.get("id"): s.get("label") or s.get("id") for s in (*steps, *closed)}
    frozen = work_view.get("frozen")
    if isinstance(frozen, dict) and frozen.get("step"):
        sid = str(frozen["step"])
        return {
            "state": "sent_pending_reconcile",
            "step": sid,
            "step_label": str(labels.get(sid) or sid),
            "request_id": str(frozen.get("request") or ""),
        }
    preview = work_view.get("preview")
    if isinstance(preview, dict) and preview.get("step"):
        sid = str(preview["step"])
        return {
            "state": "preview_not_sent",
            "step": sid,
            "step_label": str(labels.get(sid) or sid),
            "request_id": "",
        }
    for u in work_view.get("unresolved_receipts") or []:
        if isinstance(u, dict) and u.get("status") == "unresolved":
            sid = str(u.get("step") or "")
            return {
                "state": "sent_pending_reconcile",
                "step": sid,
                "step_label": str(labels.get(sid) or sid),
                "request_id": str(u.get("request") or ""),
            }
    return None


class SessionService:
    def __init__(
        self,
        store: SessionStore,
        workspaces: Path,
        *,
        skills,
        mcp,
        settings,
        browser=None,
        model=None,
        work=None,
        data_dir=None,
    ):
        self.store = store
        self.workspaces = Path(workspaces).resolve()
        self.skills = skills
        self.mcp = mcp
        self.settings = settings
        self.browser = browser or UnavailableBrowser()
        self._model_override = model
        self.work = work
        self.data_dir = (Path(data_dir) if data_dir is not None else self.workspaces.parent).resolve()
        self._permission_events: dict[str, threading.Event] = {}
        self._execution_scopes = {}
        self._turn_events = {}
        self._permission_decisions: dict[str, str] = {}
        self._permission_answers: dict[str, dict] = {}
        self._stops: set[str] = set()
        self._running: dict[str, str] = {}
        self._permission_meta: dict[str, dict] = {}
        self._active_runtimes: dict[str, object] = {}
        self._pending_supplements: dict[str, list[tuple[str, str]]] = {}
        self._deferred_relays: dict[str, dict[str, dict]] = {}
        self._async_delivery_inflight: set[str] = set()
        self._unfinalized_turns: set[str] = set()
        self._session_generations: dict[str, int] = {}
        self._turn_generations: dict[str, int] = {}
        self._turn_progress: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._builder_lock = threading.Lock()
        self._sdk_roots_ready = False
        self._model_context_limits: dict[str, int] = {}
        self._started_at = __import__("pulla.persist", fromlist=["now"]).now()

    def _model(self, actor=None, choice=None):
        return self.settings.build_model(self._model_override, actor, choice)

    def _credential(self, actor=None, choice=None):
        # 需求 6: session choice > personal override > enterprise default.
        return self.settings.credential(actor, choice)

    def _runtime(self, credential=None):
        return build_runtime(model=self._model_override, credential=credential if credential is not None else self._credential())

    def _ensure_sdk_roots(self):
        if self._sdk_roots_ready:
            return
        for rel in ("sdk-config", "sdk-state"):
            path = self.data_dir / rel
            path.mkdir(parents=True, exist_ok=True)
            try:
                path.chmod(0o700)
            except OSError:
                pass
        self._sdk_roots_ready = True

    def create(self, actor: str, *, title: str = "", source: str = "chat", opening_card=None) -> dict:
        placeholder = str(self.workspaces)
        created = self.store.create(actor, title=title, workspace=placeholder, source=source, opening_card=opening_card)
        root = account_session_dir(self.data_dir, actor, created["id"], create=True)
        Workspace(root)
        with self.store.tx() as db:
            db.execute("UPDATE chat_session SET workspace = ? WHERE id = ?", (str(root), created["id"]))
        return self.get(actor, created["id"])

    def list(self, actor: str, query: str = "", source: str | None = None) -> list[dict]:
        from pulla.container.layout import work_mounts

        items = self._list_with_work(actor, query, source)
        if items:
            roots = work_mounts(self.data_dir, actor).values()
            for item in items:
                item["workspace"] = str(self._workspace_path(actor, item["id"], item["workspace"], roots))
        return items

    def _list_with_work(self, actor, query, source):
        items = self.store.list(actor, query, source=source)
        if self.work is None or source == "chat":
            return items
        # A business number can be present only in the bound order, never in chat.
        candidates = self.store.list(actor, source="work") if query and source != "job" else items
        bindings = {(s.get("work_kind"), s["work_id"]) for s in candidates if s.get("work_id")}
        if not bindings:
            return items
        briefs = self.work.session_briefs(actor, bindings)
        pending = self.store.unfinished_relays(actor)
        if query:
            seen = {s["id"] for s in items}
            for s in candidates:
                brief = briefs.get((s.get("work_kind"), s.get("work_id")))
                if s["id"] not in seen and brief and any(
                    query.casefold() in str(brief[k] or "").casefold() for k in ("subject", "intent", "id")
                ):
                    items.append(s)
            items.sort(key=lambda s: (s["pinned"], s["updated_at"]), reverse=True)
        for item in items:
            brief = briefs.get((item.get("work_kind"), item.get("work_id")))
            if brief:
                item["work_brief"] = brief
                if (brief["status"] == "in_progress" and not item.get("active_turn_id")
                        and (item["id"], brief["id"], brief["revision"]) in pending):
                    item["relay_pending"] = True
        return items

    def builder_session(self, actor: str, template_id: str) -> str:
        """Both template entry points reuse one private studio conversation."""
        with self._builder_lock:
            with self.store.tx(False) as db:
                row = db.execute(
                    "SELECT id FROM chat_session WHERE actor=? AND builder_id=? ORDER BY updated_at DESC LIMIT 1",
                    (actor, template_id),
                ).fetchone()
            if row:
                return row[0]
            sid = self.create(actor, title="模板设计对话", source="builder")["id"]
            self.store.set_builder(actor, sid, template_id)
            return sid

    def set_flags(self, actor: str, session_id: str, *, pinned=None, builder_sandbox=None) -> None:
        self.store.set_flags(actor, session_id, pinned=pinned, builder_sandbox=builder_sandbox)

    def rewind(self, actor: str, session_id: str, seq: int) -> dict:
        with self._lock:
            if self._running.get(session_id):
                raise ValueError("这一轮还在回复，先停止再改")
        self.store.rewind(actor, session_id, seq)
        return self.get(actor, session_id)

    def get(self, actor: str, session_id: str, *, message_limit=None) -> dict:
        # The UI can request only the tail. Context, exports and snapshots still use full history.
        item = self.store.get(actor, session_id, message_limit=0)
        if getattr(self, "workbench", None):
            item["work_queue"] = self.workbench.queue_summary(item.get("work_queue") or [], actor=actor)
            if item.get("work_suggestion"):
                item["work_suggestion"] = self.workbench.suggestion_status(actor, item)
        item.update(self.store.execution.session(actor, session_id))
        item["usage"] = load_usage(item.get("usage")) or None
        if item["usage"] and not item["usage"].get("context_source") and item["usage"].get("context_tokens"):
            item["usage"] = {**item["usage"], "context_tokens": None, "ratio": None, "context_source": "unknown"}
        item["tags"] = load_usage_list(item.get("tags"))
        item["pinned"] = bool(item.get("pinned"))
        item["builder_sandbox"] = bool(item.get("builder_sandbox"))
        item["source"] = item.get("source") or "chat"
        workspace = self._account_workspace(actor, session_id, item["workspace"])
        item["workspace"] = str(workspace.root)
        item["files"] = workspace.list()
        effective = self.skills.resolve_all(actor, workspace=workspace, bodies=False)
        item["skills"] = [{k: v for k, v in skill.items() if k != "body"} for skill in effective]
        session_cred = self._credential(actor, item.get("model_preset"))
        item["model_configured"] = session_cred is not None or self._model_override is not None
        item["model"] = self.settings.public_model(actor, item.get("model_preset"))
        item["browser"] = self.browser.status()
        item["sdk_available"] = sdk_available()
        if not item.get("runtime"):
            from pulla.container.docker import runtime_mode
            item["runtime"] = runtime_mode()
        with self._lock:
            item["active_turn_id"] = self._running.get(session_id)
            item["pending_permissions"] = [dict(v) for v in self._permission_meta.values()
                                           if v.get("session_id") == session_id and v.get("turn_id") == item["active_turn_id"]]
            active_rt = self._active_runtimes.get(session_id)
            live_prog = dict(self._turn_progress.get(item["active_turn_id"])) if item["active_turn_id"] and item["active_turn_id"] in self._turn_progress else None
        item["active_tasks"] = active_rt.active_tasks(session_id) if active_rt is not None and callable(getattr(active_rt, "active_tasks", None)) else []
        latest = self._maybe_close_orphan(actor, session_id, item)
        if latest and latest.get("status") == "running" and not item.get("active_turn_id"):
            item["active_turn_id"] = latest["id"]
        # Observe the turn before reading work. If it ends mid-refresh the
        # client can still follow its final event instead of keeping an idle, stale card.
        work_id = item.get("work_id") if (item.get("work_card") or {}).get("type") != "opening" else None
        work_kind = item.get("work_kind")
        item["work"] = None
        if work_id and work_kind and self.work is not None:
            try:
                item["work"] = self.work.read(actor, work_kind, work_id)
                relay = self.store.work_relay(actor, session_id, oid=work_id)
                if relay:
                    try:
                        self._check_relay(item, relay, item["work"])
                    except StaleContinuation:
                        pass  # A newer preview can invalidate the clicked step without a revision bump.
                    else:
                        relay.pop("model_note", None)
                        item["work_relay"] = relay
                if getattr(self, "workbench", None):
                    self.workbench.with_updates(actor, item["work"])
                    recs = self.skills.work_skills(actor, item["work"], workspace=workspace, effective=effective, bodies=False)
                    names = [s["name"] for s in recs]
                    item["work"]["recommended_skills"] = names
                    item["skills"] = [{k:v for k,v in s.items() if k!="body"} for s in recs] + [s for s in item["skills"] if s["name"] not in names]
            except Exception as exc:
                item["work"] = {"order_id": work_id, "kind": work_kind, "error": str(exc)}
        work_view = item.get("work") if isinstance(item.get("work"), dict) and not item["work"].get("error") else None
        live_pending_ext = _pending_external_snapshot(work_view)
        if item.get("active_turn_id"):
            if live_prog is not None:
                live_prog["pending_external"] = live_pending_ext
                item["turn_progress"] = live_prog
        # Read messages exactly once, AFTER observing the active turn. A reply committed
        # during enrichment must not be paired with an idle session and stale history.
        fresh = self.store.get(actor, session_id, message_limit=message_limit)
        item["messages"] = fresh["messages"]
        if message_limit is not None and message_limit > 0:
            item["has_older_messages"] = fresh["has_older_messages"]
        if not item.get("active_turn_id"):
            item["title"] = fresh["title"]
            item["updated_at"] = fresh["updated_at"]
            item["sdk_session_id"] = fresh.get("sdk_session_id")
            fresh_usage = load_usage(fresh.get("usage")) or None
            if fresh_usage and not fresh_usage.get("context_source") and fresh_usage.get("context_tokens"):
                fresh_usage = {**fresh_usage, "context_tokens": None, "ratio": None, "context_source": "unknown"}
            item["usage"] = fresh_usage
            with self._lock:
                restarted = self._running.get(session_id)
                if restarted:
                    item["active_turn_id"] = restarted
            if not item.get("active_turn_id") and latest and latest.get("status") in {"stopped", "error", "interrupted"}:
                raw_res = latest.get("result")
                if isinstance(raw_res, str) and raw_res.strip():
                    try:
                        import json as _json

                        res_obj = _json.loads(raw_res)
                    except Exception:
                        res_obj = {}
                elif isinstance(raw_res, dict):
                    res_obj = raw_res
                else:
                    res_obj = {}
                raw_sum = res_obj.get("interrupt_summary") if isinstance(res_obj, dict) else None
                if isinstance(raw_sum, dict):
                    item["last_interrupt_summary"] = {
                        **raw_sum,
                        **self.store.connector_test_writes(actor, session_id, latest["id"]),
                        "pending_external": live_pending_ext,
                        "external_state": live_pending_ext["state"] if live_pending_ext else "none",
                    }
        return item

    def _maybe_close_orphan(self, actor: str, session_id: str, item: dict | None = None) -> dict | None:
        with self._lock:
            if self._running.get(session_id):
                return None
            # run_turn() records the DB row and registers _running[session_id] atomically
            # under self._lock, so any DB running row seen while _running[session_id] is
            # absent has no active worker in this process (either pre-restart or after a
            # failed finalize write).
            latest = self.store.latest_turn(actor, session_id)
            if not latest or latest.get("status") != "running":
                return latest
            turn_id = latest["id"]
            should_close = True
        if should_close:
            if self._close_orphan(actor, session_id, turn_id):
                with self._lock:
                    self._unfinalized_turns.discard(turn_id)
            if item is not None:
                item["active_turn_id"] = None
            return self.store.latest_turn(actor, session_id)
        return latest

    def _close_orphan(self, actor: str, session_id: str, turn_id: str) -> bool:
        from pulla.harness.failures import message_for

        text = message_for("interrupted")
        try:
            summary = self._build_interrupt_summary(actor, session_id, turn_id, status="interrupted")
            failure = {"text": text, "error_code": "interrupted", "status": "error", "interrupt_summary": summary}
            self.store.finish_turn(turn_id, "error", failure, message=failure,
                                   event=("error", {"message": text, "code": "interrupted", "interrupt_summary": summary}))
            return True
        except Exception:
            LOGGER.info("could not close orphan turn", exc_info=True)
            return False

    def _current_work_view(self, actor: str, session_id: str) -> dict | None:
        if self.work is None:
            return None
        try:
            sess = self.store.work_context(actor, session_id)
            if sess.get("work_id") and sess.get("work_kind"):
                return self.work.read(actor, sess["work_kind"], sess["work_id"])
        except Exception:
            return None
        return None

    def _question_target(self, actor, session_id, target):
        """Only an explicit reference can tie a question to a work revision."""
        if not isinstance(target, dict) or type(target.get("revision")) is not int:
            return None
        view = self._current_work_view(actor, session_id)
        revision = target["revision"]
        if (not view or view.get("historical") or target.get("order_id") != view["order_id"]
                or not 0 < revision <= view["revision"]):
            return None
        for row in [*view["steps"], *view.get("closed_steps", [])]:
            if target.get("step") == row["id"] and (revision < view["revision"] or row["state"] == "todo"):
                return dict(kind=view["kind"], order_id=view["order_id"], step=row["id"],
                            label=row["label"], revision=revision)
        return None

    def _question_change(self, actor, link):
        try:
            store = self.work.store(link["kind"])
            if not store.changed_since(actor, link["order_id"], link["revision"]):
                return None
            view = store.read_view(actor, link["order_id"])
        except Missing:
            return WorkQuestionClosed("关联成果流已不可用。", link["revision"], link["step"])
        if view["revision"] <= link["revision"]:
            return None
        rows = [*view["steps"], *view.get("closed_steps", [])]
        row = next((s for s in rows if s["id"] == link["step"]), {})
        result = {"done": "已完成", "skipped": "已跳过", "closed": "已关闭"}.get(row.get("state"))
        if (view.get("frozen") or {}).get("step") == link["step"]:
            result = "已尝试发送，未收到外部回执"
        text = "已处理 · " + result if result else "旧提问已失效，请核对最新步骤"
        return WorkQuestionClosed(f"「{link['label']}」{text}（成果流修订 #{view['revision']}）。",
                                  view["revision"], link["step"])

    def _build_interrupt_summary(
        self,
        actor: str,
        session_id: str,
        turn_id: str,
        *,
        status: str,
        progress: dict | None = None,
    ) -> dict:
        from pulla.persist import now as stamp_now

        prog = dict(progress) if progress is not None else {}
        if progress is None:
            with self._lock:
                prog = dict(self._turn_progress.get(turn_id) or {})
        if not prog:
            try:
                turn_data = self.store.get_turn(actor, session_id, turn_id, 0)
                for ev in reversed(turn_data.get("events") or []):
                    if ev.get("type") == "progress" and isinstance(ev.get("data"), dict):
                        prog = dict(ev["data"])
                        break
            except Exception:
                pass
        work_view = self._current_work_view(actor, session_id)
        pending_ext = _pending_external_snapshot(work_view)
        return {
            "status": status,
            "last_action": str(prog.get("action") or ""),
            "started_at": str(prog.get("started_at") or ""),
            "ended_at": stamp_now(),
            "produced_files": list(prog.get("produced_files") or [])[:8],
            **self.store.connector_test_writes(actor, session_id, turn_id),
            "pending_external": pending_ext,
            "external_state": pending_ext["state"] if pending_ext else "none",
        }

    def rename(self, actor: str, session_id: str, title: str) -> dict:
        self.store.rename(actor, session_id, title)
        return self.get(actor, session_id)

    def _sanitize_dialogue(self, item: dict, *, order_id=None) -> list[dict]:
        """Source dialogue plus scoped work operations. Private tool logs stay in the account."""
        from pulla.work.connector_policy import redact_material
        out: list[dict] = []
        for msg in item.get("messages") or []:
            role = msg.get("role")
            if role not in {"user", "assistant"}:
                continue
            body = msg.get("body") or {}
            if order_id:
                for trace in body.get("tool_trace") or ():
                    if role != "assistant" or trace.get("order_id") != order_id:
                        continue
                    args = trace.get("arguments") or {}
                    out.append({
                        "seq": msg.get("seq"), "role": "tool", "name": trace["name"].split("__")[-1],
                        "created_at": trace.get("started_at") or msg.get("created_at"),
                        "ok": trace.get("ok") if trace.get("output") or trace.get("error") else None,
                        "text": redact_material(trace.get("error") or trace.get("output") or ""),
                        "representation": "summary",
                        **{k: args[k] for k in ("step", "slot", "handler", "revision", "request_id") if k in args},
                    })
            text = str(body.get("text") or body.get("content") or "").strip()
            if not text:
                continue
            out.append(
                {
                    "seq": msg.get("seq"),
                    **({"work_id": body.get("work_id")} if order_id else {}),
                    **({"relay": True} if order_id and (body.get("source") == "work_relay" or body.get("work_relay_id")) else {}),
                    "role": role,
                    "text": text,
                    "created_at": msg.get("created_at") or "",
                }
            )
        return out

    def _preserve_work_dialogues(self, actor: str, session_id: str, item: dict) -> None:
        if self.work is None:
            return
        # A chat can temporarily focus an order opened in a different chat.
        # Only the recorded origin supplies its transcript. Upsert on retry so
        # a partial save never fixes an earlier, incomplete snapshot in place.
        try:
            targets = self.work.orders_from_session(actor, session_id)
            if not targets:
                return
            title = str(item.get("title") or "来源对话")
            for kind, oid in targets:
                self.work.save_dialogue_snapshot(kind, oid, title, self._sanitize_dialogue(item, order_id=oid))
        except Exception:
            LOGGER.exception("could not preserve source dialogue for session %s", session_id)
            raise Conflict("无法完成成果流来源对话留存，会话未删除，请稍后重试") from None

    def delete(self, actor: str, session_id: str, *, if_empty=False) -> dict:
        if if_empty:
            self.store.delete(actor, session_id, if_empty=True)
            return {"ok": True, "id": session_id}
        self.interrupt(actor, session_id)
        try:
            snapshot = self.store.get(actor, session_id)
            self._preserve_work_dialogues(actor, session_id, snapshot)
        except Missing:
            pass
        # Deleting a conversation never deletes the account’s work files.
        removed = self.store.delete(actor, session_id)
        self.store.delete_turns(session_id)
        return {"ok": True, "id": removed["id"]}

    def set_workspace(self, actor: str, session_id: str, path: str) -> dict:
        from pulla.accounts.file_access import FileAccess

        current = self.workspace(actor, session_id).root
        access = FileAccess(self.data_dir, actor, session_id, current)
        text = (path or "").strip()
        root = (account_session_dir(self.data_dir, actor, session_id, create=True)
                if text in {"", ".", "default"} else Path(access.resolve(text)))
        if not root.is_dir():
            raise ValueError("找不到这个目录")
        self.store.set_workspace(actor, session_id, str(root))
        return self.get(actor, session_id)

    def _workspace_path(self, actor, session_id, stored, roots):
        # Older rows may point at a host folder. Never expose it in a list or open it.
        path = Path(stored).absolute()
        if any(path.is_relative_to(root) for root in roots) and path.resolve() == path:
            return path
        return account_session_dir(self.data_dir, actor, session_id)

    def _account_workspace(self, actor, session_id, stored):
        from pulla.container.layout import work_mounts

        path = self._workspace_path(actor, session_id, stored, work_mounts(self.data_dir, actor).values())
        path.mkdir(parents=True, exist_ok=True)
        return Workspace(path)

    def workspace(self, actor: str, session_id: str) -> Workspace:
        return self._account_workspace(actor, session_id, self.store.work_context(actor, session_id)["workspace"])

    def write_file(self, actor: str, session_id: str, rel: str, data: bytes) -> dict:
        if len(data) > MAX_FILE:
            raise ValueError("文件太大")
        return self.workspace(actor, session_id).put(rel, data)

    def list_files(self, actor: str, session_id: str, subdir: str = "") -> list[dict]:
        return self.workspace(actor, session_id).list(subdir)

    def read_file(self, actor: str, session_id: str, rel: str) -> dict:
        return self.workspace(actor, session_id).read(rel)

    def download_file(self, actor: str, session_id: str, rel: str) -> tuple[bytes, str]:
        return self.workspace(actor, session_id).download(rel)

    def delete_file(self, actor: str, session_id: str, rel: str) -> dict:
        return self.workspace(actor, session_id).delete(rel)

    def bind_work(self, actor: str, session_id: str, kind: str, order_id: str) -> dict:
        if self.work is None:
            raise ValueError("成果流服务尚未接入")
        view = self.work.read(actor, kind, order_id)
        self.store.set_work(actor, session_id, order_id, kind, require_idle=True)
        return self.get(actor, session_id) | {"work": view}

    def unbind_work(self, actor: str, session_id: str) -> dict:
        self.store.set_work(actor, session_id, None, None, require_idle=True)
        return self.get(actor, session_id)

    def turn(self, actor: str, session_id: str, text: str, *, non_interactive: bool = False) -> dict:
        return self.run_turn(actor, session_id, text, wait=True, non_interactive=non_interactive)

    def start_turn(self, actor: str, session_id: str, text: str, *, include_session=True) -> dict:
        return self.run_turn(actor, session_id, text, wait=False, include_session=include_session)

    @staticmethod
    def _live_receipt(view, request_id, receipt_id, step=None):
        return not view.get("goal_met") and any(
            r.get("request_id") == request_id and r.get("receipt_id") == receipt_id and not r.get("stale_upstream")
            for s in view.get("steps") or () if s.get("state") == "todo" and (step is None or s.get("id") == step)
            for r in s.get("receipts") or ()
        )

    @staticmethod
    def _check_relay(item, relay, view):
        if (item.get("work_id") != relay["order_id"] or item.get("work_kind") != relay["kind"]
                or (item.get("work_card") or {}).get("type") == "opening"
                or view.get("order_id") != relay["order_id"] or view.get("kind") != relay["kind"]
                or view.get("can_write") is False):
            raise StaleContinuation()
        if relay["relay_id"].startswith("async:"):
            # Another receipt can advance the revision while this turn is starting.
            # The original request must still belong to the current, unrevised step.
            request_id, _, receipt_id = relay["relay_id"][6:].rpartition(":")
            if not SessionService._live_receipt(view, request_id, receipt_id):
                raise StaleContinuation()
        elif view.get("revision") != relay["revision"]:
            raise StaleContinuation()
        if relay["relay_id"].startswith("continue:"):
            # Persist the clicked step in the relay key so retries have the same guard.
            step = relay["relay_id"].split(":", 2)[2]
            if (view.get("status") != "in_progress" or view.get("preview")
                    or not any(s["id"] == step and s["state"] == "todo" and not s.get("waiting_confirm")
                               for s in view["steps"])):
                raise StaleContinuation()

    def continue_work(self, actor, sid, target, text):
        import re
        if (not isinstance(target, dict) or type(target.get("revision")) is not int
                or not all(isinstance(target.get(k), str) and target[k] for k in ("kind", "order_id", "step", "request_id"))
                or not re.fullmatch(r"[a-zA-Z0-9_-]{8,64}", target["request_id"])):
            raise ValueError("缺少继续办理的成果流、步骤或请求标识，请刷新后重试")
        key = f"continue:{target['request_id']}:{target['step']}"
        existing = self.store.work_relay(actor, sid, key=key)
        if existing:
            if any(existing[k] != target[k] for k in ("kind", "order_id", "revision")):
                raise StaleContinuation()
            return {"turn_id": existing["turn_id"], "status": existing["status"], "session_id": sid}
        item = self.store.work_context(actor, sid)
        if (item.get("work_kind"), item.get("work_id")) != (target["kind"], target["order_id"]):
            raise StaleContinuation()
        relay = {k: target[k] for k in ("kind", "order_id", "revision")}
        relay.update(relay_id=key, turn_id=None, new_continuation=True)
        self._check_relay(item, relay, self.work.read(actor, relay["kind"], relay["order_id"]))
        return self.run_turn(actor, sid, text, wait=False, include_session=False, relay=relay)

    def start_relay(self, actor, sid, relay_id, retry_turn_id=None, manual_retry=False):
        pending = self.store.work_relay(actor, sid, key=relay_id)
        if not pending:
            raise Missing("没有这条接续请求")
        pending["manual_retry"] = manual_retry
        if pending["turn_id"] and not (pending["status"] in {"error", "cancelled", "interrupted", "stopped", "paused"}
                                      and retry_turn_id == pending["turn_id"]):
            return {"turn_id": pending["turn_id"], "status": pending["status"], "session_id": sid}
        view = self.work.read(actor, pending["kind"], pending["order_id"])
        self._check_relay(self.store.work_context(actor, sid), pending, view)
        return self.run_turn(actor, sid, pending["instruction"], wait=False, include_session=False, relay=pending)

    def start_new(self, actor: str, text: str, *, title: str = "", wait: bool = False) -> dict:
        created = self.create(actor, title=title)
        return self.run_turn(actor, created["id"], text, wait=wait)

    def run_turn(
        self,
        actor: str,
        session_id: str,
        text: str,
        *,
        wait: bool = True,
        include_session: bool = True,
        non_interactive: bool = False,
        relay=None,
    ) -> dict:
        text = (text or "").strip()
        if not text:
            raise ValueError("请先说一句")
        self._maybe_close_orphan(actor, session_id)
        turn_id = str(uuid4())
        with self._lock:
            if self._running.get(session_id):
                raise Conflict("这个会话仍在执行，请先停止或等待结束")
            self.store.record_turn(actor, session_id, turn_id, user_text=text, relay=relay)
            gen = self._session_generations.get(session_id, 0) + 1
            self._session_generations[session_id] = gen
            self._turn_generations[turn_id] = gen
            self._running[session_id] = turn_id
            self._pending_supplements[turn_id] = []
        if wait:
            return self._execute_turn(actor, session_id, turn_id, text, non_interactive=non_interactive,
                                      include_session=include_session, relay=relay)
        from contextvars import copy_context
        turn_context = copy_context()
        worker = threading.Thread(
            target=lambda *args, **kwargs: turn_context.run(self._execute_turn, *args, **kwargs),
            args=(actor, session_id, turn_id, text),
            kwargs={"non_interactive": non_interactive, "include_session": False, "relay": relay},
            name=f"pulla-turn-{turn_id[:8]}",
            daemon=True,
        )
        try:
            # Return a stable acknowledgement even when a fast worker retitles the session.
            started = self.get(actor, session_id) if include_session else None
            worker.start()
        except Exception:
            self._fail_worker(session_id, turn_id)
            raise
        return {
            "turn_id": turn_id,
            "session_id": session_id,
            "status": "running",
            **({"session": started} if include_session else {}),
        }

    def report_import_progress(self, session_id, turn_id, processed, total, files, skipped):
        with self._lock:
            if self._running.get(session_id) != turn_id or turn_id not in self._turn_events:
                return
            events = self._turn_events[turn_id]
            snapshot = dict(self._turn_progress.get(turn_id) or {})
            snapshot["action"] = f"已核对 {processed}/{total} 张归档成果流，已取得 {files} 份原件"
            if skipped:
                snapshot["action"] += f"，{skipped} 张未完整导入"
            self._turn_progress[turn_id] = snapshot
        events.emit("progress", snapshot)

    def _release_turn(self, session_id, turn_id):
        with self._lock:
            if self._running.get(session_id) == turn_id:
                self._running.pop(session_id, None)
                self._active_runtimes.pop(session_id, None)
                self._execution_scopes.pop(session_id, None)
                self._stops.discard(session_id)
            self._pending_supplements.pop(turn_id, None)
            self._turn_events.pop(turn_id, None)
            self._turn_generations.pop(turn_id, None)
            self._turn_progress.pop(turn_id, None)
            self._stops.discard(turn_id)
            for rid, meta in list(self._permission_meta.items()):
                if meta.get("turn_id") == turn_id:
                    self._permission_meta.pop(rid, None)
                    event = self._permission_events.pop(rid, None)
                    if event:
                        event.set()
                    self._permission_decisions.pop(rid, None)
                    self._permission_answers.pop(rid, None)
        self.store.notify_events(turn_id)

    def _fail_worker(self, session_id, turn_id):
        from pulla.harness.failures import message_for
        failure = {"text": message_for("internal"), "status": "error", "error_code": "internal"}
        finalized = False
        try:
            for delay in (0.0, 0.1, 0.25):
                if delay:
                    time.sleep(delay)
                try:
                    self.store.finish_turn(turn_id, "error", failure, message=failure,
                                           event=("error", {"message": failure["text"], "code": "internal"}))
                    finalized = True
                    break
                except Exception:
                    LOGGER.warning("failed to persist terminal error state for turn=%s (delay=%s)", turn_id, delay, exc_info=True)
            if not finalized:
                with self._lock:
                    self._unfinalized_turns.add(turn_id)
        finally:
            self._release_turn(session_id, turn_id)
        return failure

    def _execute_turn(self, actor, session_id, turn_id, text, *, non_interactive=False, include_session=True, relay=None):
        try:
            with self._lock:
                if self._running.get(session_id) == turn_id:
                    self.store.append_event(turn_id, "status", {"phase": "preparing"})
            item = self.store.get(actor, session_id, message_limit=1)
            result = self._run_worker(actor, session_id, turn_id, text, item, non_interactive=non_interactive, relay=relay)
        except Exception:
            LOGGER.exception("turn lifecycle failed session=%s turn=%s", session_id, turn_id)
            result = self._fail_worker(session_id, turn_id)
        finally:
            self._release_turn(session_id, turn_id)
            self._drain_deferred_relays(turn_id)
        return {**result, "turn_id": turn_id, **({"session": self.get(actor, session_id)} if include_session else {})}

    @staticmethod
    def _async_receipt_display(step_label: str) -> str:
        return f"步骤「{step_label}」收到新的外部回执"

    @staticmethod
    def _async_receipt_model_note(step_label: str, request_id: str, receipt_id: str) -> str:
        return f"成果流步骤「{step_label}」的外部请求 {request_id} 收到新回执（{receipt_id}），尚未采纳。"

    def _async_delivery_target(self, actor, session_id, kind, order_id, step, request_id, receipt_id):
        if not session_id or self.work is None:
            return None, "no_session"
        try:
            ctx = self.store.work_context(actor, session_id)
        except Missing:
            return None, "session_missing"
        if (ctx.get("work_kind") != kind or ctx.get("work_id") != order_id
                or (ctx.get("work_card") or {}).get("type") == "opening"):
            return None, "focus_changed"
        try:
            view = self.work.read(actor, kind, order_id)
        except Missing:
            return None, "order_missing"
        if view.get("can_write") is False:
            return None, "readonly"
        if not self._live_receipt(view, request_id, receipt_id, step):
            return None, "stale_redo"
        return view, ""

    def _drain_deferred_relays(self, finished_turn_id: str) -> None:
        with self._lock:
            deferred = self._deferred_relays.pop(finished_turn_id, {})
        for key, entry in deferred.items():
            try:
                self.deliver_async_receipt(**entry)
            except Exception:
                # The dispatch still holds the receipt. The poller will retry it.
                LOGGER.warning("deferred async receipt wake failed relay=%s", key, exc_info=True)

    def deliver_async_receipt(
        self, actor: str, session_id: str | None, kind: str, order_id: str, step: str,
        step_label: str, request_id: str, receipt_id: str, *, dispatch_id: str = "",
    ) -> dict:
        """One claim and one acknowledgement path for webhook, poll and deferred delivery."""
        sid = str(session_id or "").strip()
        label = str(step_label or step)
        key = f"async:{request_id}:{receipt_id}"
        entry = dict(actor=actor, session_id=sid, kind=kind, order_id=order_id, step=step,
                     step_label=label, request_id=request_id, receipt_id=receipt_id, dispatch_id=dispatch_id)
        with self._lock:
            if key in self._async_delivery_inflight:
                return {"notified": False, "delivered": False, "mode": "in_progress", "relay_id": key}
            if key in self._deferred_relays.get(self._running.get(sid), {}):
                return {"notified": True, "delivered": False, "mode": "deferred_relay", "relay_id": key}
            self._async_delivery_inflight.add(key)
        try:
            first = self.store.record_async_receipt_notification(
                actor, sid, kind, order_id, step, label, request_id, receipt_id
            )
            view, reason = self._async_delivery_target(actor, sid, kind, order_id, step, request_id, receipt_id)
            if view is None:
                result = {"mode": "notify_only", "reason": reason}
            else:
                result = self._send_receipt(entry, key, view, first)
            if dispatch_id and self.work is not None and result["mode"] not in {"in_progress", "deferred_relay"}:
                self.work.mark_async_delivery_done(kind, dispatch_id, receipt_id)
            return {"notified": True, "delivered": result["mode"] in {"relay", "supplement"},
                    "relay_id": key, **result}
        finally:
            with self._lock:
                self._async_delivery_inflight.discard(key)

    def _send_receipt(self, entry, key, view, first):
        actor, sid = entry["actor"], entry["session_id"]
        existing = self.store.work_relay(actor, sid, key=key)
        if existing and existing.get("turn_id"):
            return {"mode": "duplicate", "turn_id": existing["turn_id"]}
        prompt = self._async_receipt_display(entry["step_label"])
        note = self._async_receipt_model_note(entry["step_label"], entry["request_id"], entry["receipt_id"])

        # The SDK may have accepted an input before the relay write failed, or
        # acknowledged a queued input since the last attempt. Never send it twice.
        delivered = None if first else self.store.delivered_supplement(actor, sid, key)
        if delivered:
            self.store.record_delivered_relay(actor, sid, view, key, prompt, delivered, model_note=note)
            return {"mode": "duplicate", "turn_id": delivered}

        with self._lock:
            running = self._running.get(sid)
            ready = running not in self._pending_supplements and not (running or "").startswith("compact-")
        # Stop may have cancelled a follow-up since the poller read its batch.
        if not first and entry["dispatch_id"] and not self.work.store(entry["kind"]).async_delivery_pending(
            entry["dispatch_id"], entry["receipt_id"]
        ):
            return {"mode": "duplicate"}
        if running:
            if ready:
                try:
                    sup = self.supplement(actor, sid, running, note, display_text=prompt,
                                          source="work_relay", input_id=key)
                except (SessionInputClosed, Conflict):
                    pass
                else:
                    if sup["state"] == "delivered":
                        self.store.record_delivered_relay(actor, sid, view, key, prompt, running, model_note=note)
                        return {"mode": "supplement", "turn_id": running, "input_id": key}
            # Starting, closing, or accepted into the SDK queue but not yet sent.
            # Recheck the actual SDK acknowledgement when this turn ends.
            with self._lock:
                if self._running.get(sid) == running:
                    self._deferred_relays.setdefault(running, {})[key] = entry
                    return {"mode": "deferred_relay"}
            if self.store.delivered_supplement(actor, sid, key):
                self.store.record_delivered_relay(actor, sid, view, key, prompt, running, model_note=note)
                return {"mode": "duplicate", "turn_id": running}
            latest = self.store.latest_turn(actor, sid)
            if latest and latest["id"] == running and latest["status"] == "stopped":
                return {"mode": "notify_only", "reason": "stopped"}

        self.store.prepare_relay(actor, sid, view, "async_receipt", prompt, relay_id=key, model_note=note)
        try:
            started = self.start_relay(actor, sid, key)
        except StaleContinuation:
            return {"mode": "notify_only", "reason": "stale"}
        except Conflict:
            # A user turn won the race. Keep the durable marker even if it just finished.
            with self._lock:
                running = self._running.get(sid)
                if running:
                    self._deferred_relays.setdefault(running, {})[key] = entry
                    return {"mode": "deferred_relay"}
            return {"mode": "in_progress"}
        return {"mode": "relay", "turn_id": started["turn_id"]}

    def _run_worker(
        self,
        actor: str,
        session_id: str,
        turn_id: str,
        text: str,
        item: dict,
        *,
        non_interactive: bool = False,
        relay=None,
    ) -> dict:
        from pulla.sessions.events import TurnEvents
        from pulla.persist import now as stamp_now
        events = TurnEvents(self.store, turn_id)
        runtime = None
        frozen = None
        result = {}
        turn_started_iso = stamp_now()
        work_calls = {}
        from pulla.sessions.timing import TurnTiming
        timing = TurnTiming()
        turn_started_wall = time.time()
        progress_state: dict = {
            "action": _readable_action_for_phase("preparing"),
            "retry_reason": None,
            "retry_count": 0,
            "started_at": turn_started_iso,
            "produced_files": [],
            "pending_external": None,
        }
        from pulla.execution import ExecutionScope, CURRENT
        suspended = threading.Event()
        scope = ExecutionScope(lambda: self._running.get(session_id) != turn_id or turn_id in self._stops, timeout=3600)
        scope_token = CURRENT.set(scope)
        workspace = None
        turn_model_name = ""
        turn_model_preset = str(item.get("model_preset") or "")
        cached_usage = dict(load_usage(item.get("usage")))
        last_usage_persist_mono = 0.0
        last_persisted_ratio = float(cached_usage.get("ratio") or 0.0)
        usage_dirty = False
        last_workspace_scan_mono = 0.0
        bash_ran_since_scan = False

        def _push_produced_files(names: list[str]) -> None:
            if not names:
                return
            cur = list(progress_state["produced_files"])
            for fn in names:
                if fn in cur:
                    cur.remove(fn)
                cur.append(fn)
            progress_state["produced_files"] = cur[-8:]

        def _scan_workspace_if_due(*, force: bool = False) -> None:
            nonlocal last_workspace_scan_mono, bash_ran_since_scan
            if workspace is None:
                bash_ran_since_scan = False
                return
            now_mono = time.monotonic()
            if not force and last_workspace_scan_mono and (now_mono - last_workspace_scan_mono) < _WORKSPACE_SCAN_COOLDOWN_SECONDS:
                bash_ran_since_scan = True
                return
            last_workspace_scan_mono = now_mono
            bash_ran_since_scan = False
            _push_produced_files(_scan_recent_workspace_files(workspace.root, turn_started_wall))

        def _flush_cached_usage() -> None:
            nonlocal usage_dirty, last_usage_persist_mono, last_persisted_ratio
            if not usage_dirty:
                return
            try:
                self.store.set_usage(actor, session_id, dict(cached_usage))
                usage_dirty = False
                last_usage_persist_mono = time.monotonic()
                last_persisted_ratio = float(cached_usage.get("ratio") or 0.0)
            except Exception:
                LOGGER.debug("cached usage flush skipped for session %s", session_id, exc_info=True)

        with self._lock:
            if self._running.get(session_id) == turn_id:
                self._execution_scopes[session_id] = scope
                self._turn_events[turn_id] = events
                self._turn_progress[turn_id] = dict(progress_state)
        try:
            from pulla.harness.bindings import chat_request  # bindings imports sessions

            scope.check()
            self._ensure_sdk_roots()
            workspace = self._account_workspace(actor, session_id, item["workspace"])
            self.skills.materialize(actor, workspace)
            # While reviewing another draft, do not give this turn the previous
            # order's writable tools, even though cancel can return to that order.
            drafting = (item.get("work_card") or {}).get("type") == "opening"
            bound = self.work.read(actor, item["work_kind"], item["work_id"]) if self.work and item.get("work_id") and not drafting else {}
            if relay:
                self._check_relay(item, relay, bound)
            progress_state["pending_external"] = _pending_external_snapshot(bound)
            progress_state["action"] = _readable_action_for_phase("tools")
            with self._lock:
                self._turn_progress[turn_id] = dict(progress_state)
            from pulla.execution import run_blocking
            events.emit("status", {"phase": "tools"})
            events.emit("progress", dict(progress_state))
            try:
                frozen = {"services": [], "tools": []} if item.get("source") == "connector_studio" else run_blocking(lambda: self.mcp.freeze(actor, work_tools=bound.get("readonly_tools", ()), readonly_only=True)
                                      if bound or drafting or item.get("builder_id") else self.mcp.freeze(actor),
                                      timeout=MCP_PREPARE_SECONDS, discard=self.mcp.close_freeze)
            except TimeoutError:
                scope.check()
                frozen = {"services": [], "tools": [], "degraded": [{"service": "MCP", "reason": "连接超时"}]}
                events.emit("notice", {"message": "外部工具连接超时，本轮继续使用已就绪的能力。"})
            scope.check()
            turn_cred = self._credential(actor, item.get("model_preset"))
            runtime = self._runtime(turn_cred)
            with self._lock:
                scope.check()
                self._active_runtimes[session_id] = runtime
            result = {
                "text": "",
                "tool_trace": [],
                "model_configured": False,
                "runtime": runtime.name,
            }
            work = None
            if not drafting and item.get("work_id") and item.get("work_kind"):
                work = {"order_id": item["work_id"], "kind": item["work_kind"]}
            relay_note = str((relay or {}).get("model_note") or "").strip()
            model_text = f"{text}\n\n{relay_note}" if relay_note else text

            def load_history():
                messages = item["messages"]
                if item.get("has_older_messages"):
                    # Pin the replay boundary before any mid-turn supplements arrive.
                    earlier = self.store.message_page(actor, session_id, before=messages[0]["seq"], limit=None)
                    messages = earlier["messages"] + messages
                return _after_compact(_history_without_current(messages, text), workspace.root)

            request = chat_request(
                session_id=session_id,
                actor=actor,
                text=model_text,
                workspace=workspace,
                skills=self.skills,
                frozen_mcp=frozen,
                mcp_service=self.mcp,
                browser=self.browser,
                history=[] if item.get("sdk_session_id") else load_history(),
                credential=turn_cred,
                runtime_name=runtime.name,
                sdk_session_id=item.get("sdk_session_id"),
                data_root=self.data_dir,
                secrets_root=self.data_dir / "secrets",
                config_root=self.data_dir / "sdk-config" / actor_dirname(actor),
                session_store=self.store,
                work=work,
                work_service=self.work,
                board=getattr(self, "workbench", None),
                builder_id=item.get("builder_id"),
                connector_studio=item.get("source") == "connector_studio",
                connector_id=item.get("connector_id"),
                builder_sandbox=bool(item.get("builder_sandbox")),
                tool_policy=self.settings.tool_policy(actor),
                command_allows=self.settings.command_allows(actor),
                non_interactive=non_interactive,
                turn_id=turn_id,
                intended_kind=item.get("intended_template_kind"),
                opening_card=item.get("work_card"),
                opening_queue=item.get("work_queue"),
            )

            request.turn_id = turn_id
            if request.sdk_session_id:
                request.load_history = load_history
            request.compact_before = bool(
                request.sdk_session_id
                and cached_usage.get("context_source") == "model_request"
                and (cached_usage.get("ratio") or 0) >= 0.85
            )
            request.session_allows = self.store.session_allows(actor, session_id)
            request.remember_allow = lambda key: self.store.remember_allow(actor, session_id, key)

            explicit_requests: set[str] = set()

            turn_model_name = (turn_cred.model or "").strip() if turn_cred else ""

            def _sync_progress_external() -> None:
                if not self.work:
                    return
                try:
                    latest_sess = self.store.work_context(actor, session_id)
                    wk, wid = latest_sess.get("work_kind"), latest_sess.get("work_id")
                    if wk and wid:
                        progress_state["pending_external"] = _pending_external_snapshot(
                            self.work.read(actor, wk, wid)
                        )
                except Exception:
                    pass

            def _emit_progress() -> None:
                snap = dict(progress_state)
                with self._lock:
                    self._turn_progress[turn_id] = snap
                events.emit("progress", snap)


            def emit(event: TurnEvent):
                if suspended.is_set():
                    return
                if should_stop():
                    return
                if event.type == "compact" and work and (event.data or {}).get("trigger"):
                    from pulla.executor.attention import focus
                    attention = focus(self.work.read(actor, work["kind"], work["order_id"]))
                    self.store.append(actor, session_id, "system", {"kind":"compact_work", "text":"上下文已整理，已自动对齐当前待办步骤。" + attention})
                timing.observe(event)
                payload = event.public()
                if event.type == "permission" and payload["data"].get("kind") == "question":
                    data = payload["data"]
                    link = self._question_target(actor, session_id, data.pop("work_target", None))
                    if link:
                        data["work_target"] = link
                if event.type == "permission" and payload["data"].get("explicit_confirm"):
                    with self._lock:
                        explicit_requests.add(payload["data"]["request_id"])
                if event.type == "context":
                    nonlocal last_usage_persist_mono, last_persisted_ratio, usage_dirty
                    ctx = self.record_context(
                        actor,
                        session_id,
                        event.data,
                        model_name=turn_model_name,
                        model_preset=turn_model_preset,
                        cached_current=cached_usage,
                        persist=False,
                    )
                    now_mono = time.monotonic()
                    cur_ratio = float(ctx.get("ratio") or 0.0)
                    should_persist = (
                        last_usage_persist_mono == 0.0
                        or (now_mono - last_usage_persist_mono) >= _USAGE_PERSIST_INTERVAL_SECONDS
                        or abs(cur_ratio - last_persisted_ratio) >= _USAGE_PERSIST_RATIO_DELTA
                    )
                    if should_persist:
                        self.store.set_usage(actor, session_id, dict(cached_usage))
                        last_usage_persist_mono = now_mono
                        last_persisted_ratio = cur_ratio
                        usage_dirty = False
                    else:
                        usage_dirty = True
                    payload["data"] = {**payload["data"], **ctx}
                if event.type == "tool" and self.work:
                    from pulla.harness.adapter import TOOL_SPECS

                    data = payload["data"]
                    name = data.get("name") or ""
                    # Capture the focus at start, including for a turn stopped before its final message.
                    if data.get("phase") == "start" and "index" in data and name.removeprefix("mcp__pulla__") in TOOL_SPECS:
                        focus_id = self.store.work_context(actor, session_id).get("work_id")
                        if focus_id:
                            data.update(order_id=focus_id, started_at=stamp_now())
                            work_calls[data["index"]] = (name, focus_id, data["started_at"])
                events.emit(payload["type"], payload["data"])
                if event.type == "status":
                    edata = event.data or {}
                    phase = str(edata.get("phase") or "")
                    progress_state["action"] = str(edata.get("action") or _readable_action_for_phase(phase))
                    if edata.get("retry_reason"):
                        progress_state["retry_reason"] = str(edata["retry_reason"])
                        progress_state["retry_count"] = int(edata.get("retry_count") or (progress_state["retry_count"] + 1))
                    elif phase in {"retrying", "recovering"}:
                        progress_state["retry_reason"] = str(edata.get("message") or _readable_action_for_phase(phase))
                        progress_state["retry_count"] = int(progress_state["retry_count"]) + 1
                    _emit_progress()
                elif event.type == "compact":
                    progress_state["action"] = _readable_action_for_phase("compacting")
                    _emit_progress()
                elif event.type == "tool":
                    edata = event.data or {}
                    name = edata.get("name") or ""
                    short_name = str(name).split("__")[-1]
                    if edata.get("phase") == "start":
                        progress_state["action"] = _readable_action_for_tool(name, edata.get("arguments"))
                        _emit_progress()
                    else:
                        if edata.get("ok") is not False:
                            extracted = _extract_produced_files(name, edata.get("arguments"))
                            _push_produced_files(extracted)
                            if short_name == "Bash":
                                _scan_workspace_if_due()
                            if short_name in _WORK_REFRESH_TOOLS:
                                _sync_progress_external()
                        _emit_progress()
                    if name in {"Browser", "BrowserExecute"} or name.endswith("__Browser") or name.endswith("__BrowserExecute"):
                        try:
                            self.store.mark_browser_used(actor, session_id)
                        except Exception:
                            pass

            @timing.waiting()
            def wait_for_answer(event, link=None):
                from time import monotonic
                deadline = monotonic() + PERMISSION_TIMEOUT
                next_check = 0
                while not event.wait(0.1) and not should_stop():
                    if link and monotonic() >= next_check:
                        next_check = monotonic() + 0.75
                        if change := self._question_change(actor, link):
                            return change
                    if monotonic() >= deadline:
                        suspended.set()
                        break

            def decide(request_id: str, tool: str, arguments: dict) -> str | PermissionRefusal:
                if non_interactive:
                    msg = f"超出自动任务能力边界，需要人工确认：{tool}"
                    self.store.append_event(
                        turn_id,
                        "notice",
                        {"message": msg, "tool": tool, "non_interactive": True},
                    )
                    return PermissionDecision.DENY
                event = threading.Event()
                from datetime import UTC, datetime, timedelta
                from pulla.persist import now as stamp_now
                expires = (datetime.now(UTC) + timedelta(seconds=PERMISSION_TIMEOUT)).isoformat()
                with self._lock:
                    self._permission_events[request_id] = event
                    self._permission_meta[request_id] = {
                        "request_id": request_id,
                        "session_id": session_id,
                        "turn_id": turn_id,
                        "tool": tool,
                        "arguments": arguments if isinstance(arguments, dict) else {},
                        "explicit_confirm": request_id in explicit_requests,
                        "created_at": stamp_now(),
                        "expires_at": expires,
                    }
                wait_for_answer(event)
                if not event.is_set() or should_stop():
                    with self._lock:
                        self._permission_meta.pop(request_id, None)
                        self._permission_events.pop(request_id, None)
                    return PermissionDecision.DENY
                with self._lock:
                    self._permission_meta.pop(request_id, None)
                    self._permission_events.pop(request_id, None)
                    choice = self._permission_decisions.pop(request_id, PermissionDecision.DENY)
                    reply = self._permission_answers.pop(request_id, {})
                    if choice == PermissionDecision.DENY and reply.get("free_text"):
                        return PermissionRefusal(reply["free_text"])
                    return choice

            def await_card(request_id, arguments, link, **meta):
                from datetime import UTC, datetime, timedelta
                from pulla.persist import now as stamp_now
                event = threading.Event()
                expires = (datetime.now(UTC) + timedelta(seconds=PERMISSION_TIMEOUT)).isoformat()
                with self._lock:
                    self._permission_events[request_id] = event
                    self._permission_meta[request_id] = {
                        **meta, "request_id": request_id, "session_id": session_id, "turn_id": turn_id,
                        "work_target": link, "arguments": arguments if isinstance(arguments, dict) else {},
                        "created_at": stamp_now(), "expires_at": expires,
                    }
                try:
                    change = wait_for_answer(event, link)
                    if link and event.is_set() and not should_stop():
                        change = self._question_change(actor, link)
                finally:
                    with self._lock:
                        self._permission_meta.pop(request_id, None)
                        self._permission_events.pop(request_id, None)
                        choice = self._permission_decisions.pop(request_id, PermissionDecision.DENY)
                        answers = self._permission_answers.pop(request_id, None)
                if should_stop():
                    return None
                if change:
                    note = {"kind": "work_question_closed", "request_id": request_id, "text": change.message,
                            "order_id": link["order_id"], "step": link["step"], "revision": change.revision}
                    self.store.append(actor, session_id, "system", note)
                    events.emit("work_question_closed", note)
                    return change
                if event.is_set() and choice == PermissionDecision.DENY:
                    if isinstance(answers, dict) and answers.get("_mode") == "prefer_free_text":
                        return answers
                    return None
                return answers if event.is_set() and choice != PermissionDecision.DENY else None

            def ask(request_id: str, questions: list[dict], arguments: dict) -> dict | WorkQuestionClosed | None:
                if non_interactive:
                    self.store.append_event(
                        turn_id, "notice",
                        {"message": "超出自动任务能力边界，需要人工回答问题", "tool": "AskUserQuestion", "non_interactive": True},
                    )
                    return None
                link = self._question_target(actor, session_id, (arguments or {}).get("work_target"))
                return await_card(request_id, arguments, link, kind="question",
                                  tool="AskUserQuestion", questions=questions) or None

            def interact(request_id: str, form: dict, arguments: dict) -> dict | WorkQuestionClosed | None:
                if non_interactive:
                    self.store.append_event(
                        turn_id, "notice",
                        {"message": "超出自动任务能力边界，需要人工填写表单", "tool": "RequestUserInteraction", "non_interactive": True},
                    )
                    return None
                target = (arguments or {}).get("work_target")
                link = self._question_target(actor, session_id, target)
                return await_card(
                    request_id, arguments, link, kind="form", tool="RequestUserInteraction",
                    title=form.get("title") or "请填写信息", description=form.get("description") or "",
                    fields=form.get("fields") or [], confirm_label=form.get("confirm_label") or "提交",
                    cancel_label=form.get("cancel_label") or "取消",
                )

            def should_stop() -> bool:
                with self._lock:
                    my_gen = self._turn_generations.get(turn_id)
                    cur_gen = self._session_generations.get(session_id)
                    superseded = my_gen is not None and cur_gen is not None and my_gen != cur_gen
                    return suspended.is_set() or superseded or self._running.get(session_id) != turn_id or turn_id in self._stops

            with self._lock:
                early_supps = self._pending_supplements.pop(turn_id, [])
            if early_supps:
                extra = "\n".join(f"[用户补充说明]：{s_text}" for _, s_text in early_supps)
                request.text = f"{request.text}\n\n{extra}"
                for s_id, s_text in early_supps:
                    self.store.append_event(
                        turn_id, "supplement_user", {"input_id": s_id, "text": s_text, "state": "delivered"}
                    )

            controller = TurnController(emit=emit, decide=decide, ask=ask, interact=interact, should_stop=should_stop)
            if relay:
                # MCP preparation may have taken seconds. Do not dispatch an old revision.
                self._check_relay(self.store.work_context(actor, session_id), relay,
                                  self.work.read(actor, relay["kind"], relay["order_id"]))
            timing.prepared_ms = timing.elapsed()
            result = runtime.run(request, controller)
        except StaleContinuation as exc:
            result = {"text": str(exc), "status": "error", "error_code": "stale_work", "tool_trace": []}
            self.store.append_event(turn_id, "error", {"message": str(exc), "code": "stale_work"})
        except Exception as exc:
            if scope.cancelled.is_set() or scope.stopped():
                return {"status": "stopped", "text": "", "tool_trace": []}
            LOGGER.exception("chat turn %s failed", turn_id)
            from pulla.harness.failures import classify, message_for

            failure_code = classify(exc)
            result = {
                "text": message_for(failure_code),
                "error_code": failure_code,
                "status": "error",
                "tool_trace": [],
                "model_configured": True,
                "runtime": getattr(runtime, "name", "docker"),
            }
            self.store.append_event(turn_id, "error", {"message": result["text"], "code": result.get("error_code", "internal")})
        finally:
            if bash_ran_since_scan:
                _scan_workspace_if_due(force=True)
                with self._lock:
                    self._turn_progress[turn_id] = dict(progress_state)
            scope.cancel()
            CURRENT.reset(scope_token)
            with self._lock:
                if self._running.get(session_id) == turn_id:
                    self._active_runtimes.pop(session_id, None)
            events.close()
            if frozen and frozen.get("_connections"):
                threading.Thread(target=self.mcp.close_freeze, args=(frozen,), daemon=True, name="pulla-mcp-close").start()

        was_stopped = self._running.get(session_id) != turn_id or turn_id in self._stops
        if was_stopped:
            if usage_dirty:
                _flush_cached_usage()
            try:
                snap = timing.snapshot(result, "stopped")
                self.store.record_tool_metrics(actor, session_id, turn_id, result.get("tool_trace") or [], timing=snap)
            except Exception:
                LOGGER.info("stop metrics not recorded", exc_info=True)
            return {"status": "stopped", "text": "", "tool_trace": []}
        if suspended.is_set() and not was_stopped:
            result.update(status="paused", text=PENDING_CONFIRMATION, error_code="confirmation_pending")
            self.store.append_event(turn_id, "confirmation_pending", {"message": PENDING_CONFIRMATION})
        status = result.get("status") or ("stopped" if was_stopped else "done")
        if was_stopped and status == "done":
            status = "stopped"
        if status == "stopped" and "已停止" not in (result.get("text") or ""):
            result["text"] = ((result.get("text") or "") + "\n\n（已停止）").strip()
        body = {"text": result.get("text") or "", "tool_trace": _compact_trace(result.get("tool_trace") or [])}
        for index, trace in enumerate(body["tool_trace"]):
            if index in work_calls:
                name, oid, started = work_calls[index]
                if trace["name"] == name:
                    trace.update(order_id=oid, started_at=started)
        if status in {"error", "stopped", "paused"}:
            body["status"] = status
            if result.get("error_code"):
                body["error_code"] = result["error_code"]
            elif status == "stopped":
                body["error_code"] = "stopped"
            summary = self._build_interrupt_summary(
                actor,
                session_id,
                turn_id,
                status="interrupted" if result.get("error_code") == "interrupted" else status,
                progress=progress_state,
            )
            body["interrupt_summary"] = summary
            result["interrupt_summary"] = summary
        public = self.mcp.public_freeze(frozen) if frozen is not None else {}
        sdk_id = None if result.get("reset_sdk_session") else result.get("sdk_session_id") or item.get("sdk_session_id")
        session_update = (public, result.get("runtime"), sdk_id, item.get("work_id"),
                          (item.get("work_card") or {}).get("type") == "opening")
        if not self.store.finish_turn(turn_id, status, result, message=body, session_update=session_update):
            return {"status": "stopped", "text": "", "tool_trace": []}
        user_text = ""
        for message in reversed(item.get("messages") or []):
            if message.get("role") == "user":
                user_text = (message.get("body") or {}).get("text") or ""
                break
        try:
            self.store.maybe_autotitle(actor, session_id, user_text, result.get("text") or "")
            snap = timing.snapshot(result, status)
            self.store.record_tool_metrics(actor, session_id, turn_id, result.get("tool_trace") or [], timing=snap)
            if snap.get("tool_count", 0) >= 10:
                LOGGER.info(
                    "turn timing session=%s turn=%s status=%s elapsed_ms=%s tools=%s tool_total_ms=%s model_api_ms=%s first10_ms=%s last10_ms=%s",
                    session_id,
                    turn_id,
                    status,
                    snap.get("elapsed_ms"),
                    snap.get("tool_count"),
                    snap.get("tool_total_ms"),
                    snap.get("model_api_ms"),
                    snap.get("first_10_avg_ms"),
                    snap.get("last_10_avg_ms"),
                )
        except Exception:
            LOGGER.warning("turn metadata not recorded session=%s turn=%s", session_id, turn_id, exc_info=True)
        if result.get("usage"):
            try:
                self.record_usage(actor, session_id, result["usage"], model_name=turn_model_name)
                usage_dirty = False
            except Exception:
                LOGGER.info("usage not recorded", exc_info=True)
        elif usage_dirty:
            _flush_cached_usage()
        return {
            "text": result.get("text") or "",
            "tool_trace": result.get("tool_trace") or [],
            "model_configured": result.get("model_configured"),
            "freeze": public,
            "runtime": result.get("runtime"),
            "turn_id": turn_id,
            "status": status,
        }

    def interrupt(self, actor: str, session_id: str, turn_id: str | None = None) -> dict:
        # Validate ownership without loading the entire conversation.
        self.store.require_session(actor, session_id)
        with self._lock:
            running = self._running.get(session_id)
            if running and turn_id not in {None, "current", running}:
                raise Conflict("这一轮已经结束，未停止新的回复")
            if not running:
                latest = self.store.latest_turn(actor, session_id)
                if latest and latest["status"] == "running" and turn_id in {None, "current", latest["id"]}:
                    summary = self._build_interrupt_summary(actor, session_id, latest["id"], status="stopped", progress={})
                    self.store.finish_turn(
                        latest["id"],
                        "stopped",
                        {"text": "已停止", "error_code": "stopped", "interrupt_summary": summary},
                        event=("stopped", {"message": "已停止", "interrupt_summary": summary}),
                        preserve_stream=True,
                    )
                return {"ok": True, "session_id": session_id, "turn_id": turn_id, "running": False}
            self._stops.add(running)
            scope = self._execution_scopes.get(session_id)
            runtime = self._active_runtimes.get(session_id)
            events = self._turn_events.get(running)
            prog_snap = dict(self._turn_progress.get(running) or {})
            pending = [(rid, event) for rid, event in self._permission_events.items()
                       if self._permission_meta.get(rid, {}).get("turn_id") == running]
            for rid, event in pending:
                self._permission_decisions[rid] = PermissionDecision.DENY
                event.set()
            compacting = running.startswith("compact-")
            if scope:
                scope.cancel()
            if runtime and callable(getattr(runtime, "interrupt", None)):
                # DockerRuntime revokes this turn's control lease synchronously.
                try:
                    runtime.interrupt(session_id)
                except Exception:
                    LOGGER.exception("runtime interrupt failed session=%s turn=%s", session_id, running)
            if events:
                events.close()
            summary = self._build_interrupt_summary(actor, session_id, running, status="stopped", progress=prog_snap)
            self.store.finish_turn(
                running,
                "stopped",
                {"text": "已停止", "error_code": "stopped", "interrupt_summary": summary},
                event=("stopped", {"message": "已停止", "interrupt_summary": summary}),
                preserve_stream=not compacting,
            )
            # Queued receipts already have a durable notification. Stopping this
            # turn cancels its queued follow-ups, not future callbacks.
            deferred = self._deferred_relays.pop(running, {})
            if not compacting:
                self._running.pop(session_id, None)
                self._active_runtimes.pop(session_id, None)
                self._execution_scopes.pop(session_id, None)
            for entry in deferred.values():
                if entry["dispatch_id"]:
                    self.work.mark_async_delivery_done(entry["kind"], entry["dispatch_id"], entry["receipt_id"])
        return {"ok": True, "session_id": session_id, "turn_id": running, "running": compacting}

    def supplement(
        self,
        actor: str,
        session_id: str,
        turn_id: str,
        text: str,
        *,
        display_text: str | None = None,
        source: str = "",
        input_id: str = "",
    ) -> dict:
        """Send a mid-turn follow-up message to the running session without 500s during startup."""
        text = (text or "").strip()
        if not text:
            raise ValueError("补充内容不能为空")
        shown = (display_text if display_text is not None else text).strip() or text
        self.store.require_session(actor, session_id)
        with self._lock:
            running = self._running.get(session_id)
            runtime = self._active_runtimes.get(session_id)
        if not running:
            raise SessionInputClosed("当前没有正在进行的回复；请直接发送新消息", status=400)
        if turn_id and turn_id != "current" and running != turn_id:
            raise SessionInputClosed("这一轮已经结束，请作为新消息发送", status=400)
        input_id = input_id or str(uuid4())
        state = "queued"
        delivered_live = False
        live_input = getattr(runtime, "supplement", None)
        if callable(live_input):
            try:
                outcome = live_input(session_id, text, input_id=input_id)
                state = str((outcome or {}).get("state") or "queued")
                delivered_live = True
            except TurnInputClosed as exc:
                raise SessionInputClosed(str(exc)) from exc
            except Exception:
                LOGGER.info("runtime.supplement could not accept live input for turn %s", running, exc_info=True)
        if not delivered_live:
            with self._lock:
                if running not in self._pending_supplements or self._running.get(session_id) != running:
                    if callable(live_input):
                        raise Conflict("无法确认助手是否收到了这条补充，请核对会话记录")
                    raise SessionInputClosed("本轮正在结束，请直接作为新消息发送")
                self._pending_supplements[running].append((input_id, text))
                state = "queued"
        msg_body: dict = {"text": shown, "supplement": True, "input_id": input_id}
        event_data: dict = {"input_id": input_id, "text": shown, "state": state}
        if source:
            msg_body["source"] = source
            event_data["source"] = source
        if source == "work_relay":
            # The runtime has already accepted the input. A display write must
            # not prevent the caller from persisting its delivery acknowledgement.
            try:
                self.store.append_event(running, "supplement_user", event_data)
                self.store.append(actor, session_id, "user", msg_body)
            except Exception:
                LOGGER.warning("receipt display write failed turn=%s", running, exc_info=True)
            return {"ok": True, "input_id": input_id, "state": state}
        self.store.append(actor, session_id, "user", msg_body)
        self.store.append_event(running, "supplement_user", event_data)
        return {"ok": True, "input_id": input_id, "state": state, "session": self.get(actor, session_id)}

    def cancel_supplement(self, actor, session_id, turn_id, input_id):
        self.store.require_session(actor, session_id)
        with self._lock:
            if self._running.get(session_id) != turn_id:
                raise Conflict("本轮已结束")
            queue = self._pending_supplements.get(turn_id, [])
            item = next((v for v in queue if v[0] == input_id), None)
            if item:
                queue.remove(item)
            runtime = self._active_runtimes.get(session_id)
        if not item and not (runtime and getattr(runtime, "cancel_supplement", lambda *_: False)(session_id, input_id)):
            raise Conflict("此补充已送达或已结束，无法撤回")
        self.store.remove_supplement(session_id, input_id)
        self.store.append_event(turn_id, "supplement_user", {"input_id": input_id, "state": "cancelled"})
        return {"state": "cancelled", "input_id": input_id}

    def stop_task(self, actor: str, session_id: str, task_id: str) -> dict:
        """Stop one native background task without aborting the entire session."""
        self.store.require_session(actor, session_id)
        with self._lock:
            running = self._running.get(session_id)
            runtime = self._active_runtimes.get(session_id)
        if not running or runtime is None or not callable(getattr(runtime, "stop_task", None)):
            raise ValueError("当前没有可停止的后台任务")
        result = runtime.stop_task(session_id, task_id)
        self.store.append_event(running, "task", {"task_id": task_id, "status": "stopped", "subtype": "task_updated"})
        return result

    def resolve_permission(
        self,
        actor: str,
        session_id: str,
        request_id: str,
        decision: str,
        *,
        answers: dict | None = None,
        free_text: str | None = None,
        reason: str | None = None,
    ) -> dict:
        self.store.require_session(actor, session_id)
        clean_free = str(free_text or "").strip()
        clean_reason = str(reason or "").strip()
        if not decision and (isinstance(answers, dict) or clean_free):
            decision = PermissionDecision.ALLOW
        allowed = {
            PermissionDecision.ALLOW,
            PermissionDecision.ALLOW_SESSION,
            PermissionDecision.ALLOW_ALWAYS,
            PermissionDecision.DENY,
        }
        if decision not in allowed:
            raise ValueError("确认结果无效")
        persisted_msg = None
        turn_id = ""
        with self._lock:
            meta = self._permission_meta.get(request_id)
            if not meta or meta.get("session_id") != session_id or request_id not in self._permission_events:
                raise Missing("没有这个待确认请求，或请求已结束")
            turn_id = str(meta.get("turn_id") or "")
            card_kind = meta.get("kind")
            if meta.get("explicit_confirm") and decision in (PermissionDecision.ALLOW_SESSION, PermissionDecision.ALLOW_ALWAYS):
                decision = PermissionDecision.ALLOW
            if decision == PermissionDecision.ALLOW_ALWAYS:
                self.settings.add_command_allow(actor, meta.get("tool") or "", meta.get("arguments") or {})
                decision = PermissionDecision.ALLOW_SESSION
            self._permission_decisions[request_id] = decision
            send_reply = clean_free and (card_kind in {"form", "question"} or decision == PermissionDecision.DENY)
            if send_reply:
                self._permission_answers[request_id] = {"_mode": "free_text", "free_text": clean_free}
            elif decision == PermissionDecision.DENY and clean_reason == "prefer_free_text" and card_kind in {"form", "question"}:
                self._permission_answers[request_id] = {"_mode": "prefer_free_text"}
            elif isinstance(answers, dict):
                self._permission_answers[request_id] = answers
            event = self._permission_events.pop(request_id, None)
            self._permission_meta.pop(request_id, None)
        if send_reply:
            persisted_msg = self.store.append(
                actor,
                session_id,
                "user",
                {"text": clean_free, "interaction_request_id": request_id},
            )
            if turn_id:
                self.store.append_event(
                    turn_id,
                    "interaction_free_text",
                    {"request_id": request_id, "text": clean_free, "seq": persisted_msg.get("seq")},
                )
        if event is not None:
            event.set()
        return {"ok": True, "decision": decision, **({"message": persisted_msg} if persisted_msg else {})}

    def turn_events(self, actor: str, session_id: str, turn_id: str, after: int = 0) -> dict:
        self._maybe_close_orphan(actor, session_id)
        item = self.store.get_turn(actor, session_id, turn_id, after)
        events = item["events"]
        # The reply commits before title and usage bookkeeping. Don't advertise
        # readiness for the next input until the worker has released this turn.
        if item["status"] != "running":
            with self._lock:
                if self._running.get(session_id) == turn_id:
                    return {"turn": {"id": turn_id, "status": "running", "result": {}}, "events": events}
        return {"turn": {"id": item["id"], "status": item["status"], "result": item.get("result")}, "events": events}

    def job_session_busy(self, db, actor, session_id):
        # A pre-restart orphan must reach run_turn so it can be finalized there.
        return self.store.turn_running(db, actor, session_id, since=self._started_at)

    def run_job(self, actor: str, *, prompt: str, session_id: str | None = None, title: str = "") -> tuple[str, str]:
        name = f"定时任务：{title}" if title else "定时任务"
        if session_id:
            try:
                self.store.require_session(actor, session_id)
            except Missing:
                created = self.create(actor, title=name, source="job")
                session_id = created["id"]
        else:
            created = self.create(actor, title=name, source="job")
            session_id = created["id"]
        result = self.turn(actor, session_id, prompt, non_interactive=True)
        status = str(result.get("status") or "")
        if status in {"error", "failed", "stopped"} or result.get("error_code"):
            err = RuntimeError(str(result.get("error") or result.get("text") or "定时任务执行失败"))
            err.session_id = session_id  # type: ignore[attr-defined]
            err.text = result.get("text")  # type: ignore[attr-defined]
            raise err
        return session_id, result["text"]


    # --- folders, tags, usage, manual compact (product items 3 and 5) ---
    def list_folders(self, actor: str) -> list[dict]:
        return self.store.list_folders(actor)

    def notifications(self, actor: str) -> dict:
        """In-app notifications: pending permission cards + finished scheduled jobs / errors."""
        read_ids = self.store.read_notification_ids(actor)
        items: list[dict] = []
        with self._lock:
            pending = [dict(v) for v in self._permission_meta.values()]
        for meta in pending:
            sid = meta.get("session_id") or ""
            try:
                sess = self.store.get(actor, sid, message_limit=0)
            except Exception:
                continue
            meta_kind = meta.get("kind") or "permission"
            if meta_kind == "form":
                notif_title = f"等待填写表单 · {sess.get('title') or '对话'}"
                notif_body = meta.get("title") or "助手发来一份交互表单"
            elif meta_kind == "question":
                notif_title = f"等待你的选择 · {sess.get('title') or '对话'}"
                notif_body = "助手有几个问题需要你确认"
            else:
                notif_title = f"等待工具确认 · {sess.get('title') or '对话'}"
                notif_body = f"助手请求使用「{meta.get('tool') or '工具'}」"
            items.append(
                {
                    "id": f"perm:{meta['request_id']}",
                    "kind": "permission",
                    "session_id": sid,
                    "builder_id": sess.get("builder_id"),
                    "title": notif_title,
                    "body": notif_body,
                    "created_at": meta.get("created_at") or "",
                    "read": False,
                    "urgent": True,
                }
            )
        if getattr(self.skills, "access", None) and self.skills.access.can_manage_skills(actor):
            try:
                pending_skills = self.skills.store.list_submissions(status="pending")
                for sub in pending_skills[:10]:
                    sub_id = sub.get("id") or ""
                    items.append(
                        {
                            "id": f"skill_review:{sub_id}",
                            "kind": "skill_review",
                            "session_id": None,
                            "title": f"待审技能投稿 · {sub.get('title') or sub.get('name') or '技能'}",
                            "body": f"{sub.get('actor') or '成员'} 提交了技能「{sub.get('target_name') or sub.get('name')}」待纳入企业技能池",
                            "created_at": sub.get("created_at") or "",
                            "read": False,
                            "urgent": True,
                        }
                    )
            except Exception:
                LOGGER.debug("could not list pending skill submissions for notifications", exc_info=True)
        for row in self.store.recent_turns(actor, limit=30):
            source = row.get("source") or "chat"
            status = row.get("status") or ""
            if source != "job" and status != "error":
                continue
            nid = f"turn:{row['turn_id']}"
            if source == "job":
                kind = "job_done" if status == "done" else "job_error"
                body = (row.get("excerpt") or "本次运行已结束，点击查看结果") if status == "done" else "定时任务执行失败，点击查看详情"
            else:
                kind = "turn_error"
                body = "后台回复出错，点击重试或查看"
            items.append(
                {
                    "id": nid,
                    "kind": kind,
                    "session_id": row["session_id"],
                    "title": row.get("title") or "对话",
                    "body": body,
                    "created_at": row.get("updated_at") or "",
                    "read": nid in read_ids,
                    "urgent": False,
                }
            )
        for uid, sender, kind, oid, revision, stamp in self.store.handoffs(actor):
            # No title, content, dialogue or access grant travels with the link.
            nid = f"handoff:{uid}"
            endpoint = ""
            if getattr(self, "workbench", None):
                try:
                    outcome = self.workbench.ledger.archived_outcome(actor, kind, oid, revision)
                    endpoint = outcome.get("endpoint", "")
                    if "provisional" in outcome["flags"] + outcome["child_flags"]:
                        endpoint = (endpoint + " · " if endpoint else "") + "含暂用待补原件"
                except (Missing, PermissionError):
                    pass
            items.append({
                "id": nid, "kind": "archive_handoff", "session_id": None,
                "work_kind": kind, "work_id": oid, "revision": revision,
                "title": f"{sender} 请你承接归档原件",
                "body": (endpoint + " · " if endpoint else "") + f"在台账查看修订 #{revision}，按需继续办理",
                "created_at": stamp, "read": nid in read_ids, "urgent": False,
            })
        for row in self.store.async_receipt_notifications(actor):
            nid = f"async_receipt:{row['receipt_id']}"
            step_lbl = row.get("step_label") or row.get("step") or ""
            items.append({
                "id": nid,
                "kind": "async_receipt",
                "session_id": row.get("session_id") or None,
                "work_kind": row["work_kind"],
                "work_id": row["work_id"],
                "step": row["step"],
                "request_id": row["request_id"],
                "receipt_id": row["receipt_id"],
                "title": f"外部新回执 · {step_lbl}",
                "body": f"步骤「{step_lbl}」收到新的外部回执，点击查看最新进展",
                "created_at": row["created_at"],
                "read": nid in read_ids,
                "urgent": False,
            })
        items.sort(key=lambda item: (item["urgent"], item["created_at"]), reverse=True)
        dismissed = self.store.dismissed_notification_ids(actor)
        items = [item for item in items if item["id"] not in dismissed]
        unread = sum(1 for item in items if not item["read"])
        return {"items": items[:25], "unread": unread}

    def mark_notifications_read(self, actor: str, ids: list[str] | None = None) -> dict:
        if ids is None:
            current = self.notifications(actor)["items"]
            target = [item["id"] for item in current if not item["urgent"] and not item["read"]]
        else:
            target = [
                str(i)
                for i in ids
                if str(i)
                and not str(i).startswith("perm:")
                and not str(i).startswith("review:")
                and not str(i).startswith("skill_review:")
            ]
        self.store.mark_notifications_read(actor, target)
        return self.notifications(actor)

    def dismiss_notifications(self, actor: str, ids: list[str]) -> dict:
        """Dismiss an inbox item without modifying its session, task or permission."""
        current = {item["id"] for item in self.notifications(actor)["items"]}
        self.store.dismiss_notifications(actor, [item_id for item_id in ids if item_id in current])
        return self.notifications(actor)

    def create_folder(self, actor: str, name: str) -> dict:
        return self.store.create_folder(actor, name)

    def rename_folder(self, actor: str, folder_id: str, name: str) -> dict:
        return self.store.rename_folder(actor, folder_id, name)

    def delete_folder(self, actor: str, folder_id: str) -> dict:
        return self.store.delete_folder(actor, folder_id)

    def classify(self, actor: str, session_id: str, payload: dict) -> dict:
        self.store.set_classification(
            actor,
            session_id,
            folder_id=(payload.get("folder_id") or "") if "folder_id" in payload else None,
            tags=payload.get("tags") if "tags" in payload else None,
        )
        return self.get(actor, session_id)

    def _resolve_context_limit(
        self,
        reported_limit,
        current: dict,
        *,
        model_name: str = "",
        model_preset: str = "",
    ) -> tuple[int, bool]:
        if isinstance(reported_limit, (int, float)) and reported_limit > 0:
            limit = int(reported_limit)
            if model_name:
                self._model_context_limits[model_name] = limit
            return limit, True
        cur_limit = current.get("context_limit")
        cur_verified = bool(current.get("context_limit_verified")) or int(current.get("turns") or 0) > 0
        if isinstance(cur_limit, (int, float)) and cur_limit > 0 and cur_verified:
            return int(cur_limit), True
        cached = self._model_context_limits.get(model_name) if model_name else None
        if not cached:
            cached = self.store.known_context_limit(model_name=model_name, model_preset=model_preset)
            if cached and model_name:
                self._model_context_limits[model_name] = cached
        if cached:
            return int(cached), True
        if isinstance(cur_limit, (int, float)) and cur_limit > 0:
            return int(cur_limit), False
        return CONTEXT_LIMIT, False

    def record_context(
        self,
        actor: str,
        session_id: str,
        usage: dict,
        *,
        model_name: str = "",
        model_preset: str = "",
        cached_current: dict | None = None,
        persist: bool = True,
    ) -> dict:
        current = cached_current if cached_current is not None else dict(
            load_usage(self.store.get(actor, session_id, message_limit=0).get("usage"))
        )
        limit, verified = self._resolve_context_limit(
            usage.get("context_limit"),
            current,
            model_name=model_name,
            model_preset=model_preset,
        )
        ctx_tokens = int(usage["context_tokens"])
        ratio = round(min(1.0, ctx_tokens / limit), 4) if limit else 0
        current.update(
            context_tokens=ctx_tokens,
            context_source="model_request",
            context_limit=limit,
            context_limit_verified=verified,
            ratio=ratio,
        )
        if model_name:
            current["model"] = model_name
        if "turn_input_tokens" in usage:
            current["turn_input_tokens"] = int(usage.get("turn_input_tokens") or 0)
        if "turn_output_tokens" in usage:
            current["turn_output_tokens"] = int(usage.get("turn_output_tokens") or 0)
        if "turn_cache_tokens" in usage:
            current["turn_cache_tokens"] = int(usage.get("turn_cache_tokens") or 0)
        if persist:
            self.store.set_usage(actor, session_id, current)
        return {
            "context_tokens": ctx_tokens,
            "context_source": "model_request",
            "context_limit": limit,
            "ratio": ratio,
            "turn_input_tokens": int(current.get("turn_input_tokens") or 0),
            "turn_output_tokens": int(current.get("turn_output_tokens") or 0),
            "turn_cache_tokens": int(current.get("turn_cache_tokens") or 0),
        }

    def record_usage(self, actor: str, session_id: str, usage: dict, *, model_name: str = "") -> None:
        if not usage:
            return
        item = self.store.get(actor, session_id, message_limit=0)
        current = load_usage(item.get("usage"))
        last_in = usage.get("context_tokens")
        if last_in is None and current.get("context_source") == "model_request":
            last_in = current.get("context_tokens")
        limit, verified = self._resolve_context_limit(
            usage.get("context_limit"),
            current,
            model_name=model_name or str(current.get("model") or ""),
            model_preset=str(item.get("model_preset") or ""),
        )
        totals = {
            "input_tokens": int(current.get("input_tokens") or 0) + int(usage.get("input_tokens") or 0),
            "output_tokens": int(current.get("output_tokens") or 0) + int(usage.get("output_tokens") or 0),
            "cache_tokens": int(current.get("cache_tokens") or 0)
            + int(usage.get("cache_read_input_tokens") or 0)
            + int(usage.get("cache_creation_input_tokens") or 0),
            "turn_input_tokens": 0,
            "turn_output_tokens": 0,
            "turn_cache_tokens": 0,
            "context_tokens": last_in,
            "context_source": "model_request" if last_in is not None else "unknown",
            "context_limit": limit,
            "context_limit_verified": verified,
            "turns": int(current.get("turns") or 0) + 1,
        }
        if model_name or current.get("model"):
            totals["model"] = model_name or str(current.get("model") or "")
        totals["ratio"] = round(min(1.0, last_in / totals["context_limit"]), 4) if last_in is not None and totals["context_limit"] else None
        self.store.set_usage(actor, session_id, totals)

    def clear_context(self, actor: str, session_id: str) -> dict:
        """Reset model context and SDK transcript to zero while keeping visual chat log."""
        item = self.store.get(actor, session_id)
        with self._lock:
            if self._running.get(session_id):
                raise ValueError("这一轮还在回复，先停止再清空上下文")
        self.store.set_sdk_session(actor, session_id, None)
        self.store.clear_step_guidance_seen(actor, session_id)
        before = load_usage(item.get("usage"))
        after = dict(before)
        after["context_tokens"] = 0
        after["ratio"] = 0
        self.store.set_usage(actor, session_id, after)
        self.store.append(
            actor,
            session_id,
            "system",
            {"kind": "clear", "text": "上下文已清空，以下从新上下文开始。"},
        )
        return {"ok": True, "session": self.get(actor, session_id)}

    def compact(self, actor: str, session_id: str, note: str = "") -> dict:
        from pulla.execution import CURRENT, ExecutionScope
        self.store.require_session(actor, session_id)
        turn_id = "compact-" + str(uuid4())
        scope = ExecutionScope(lambda: turn_id in self._stops or session_id in self._stops, timeout=300)
        with self._lock:
            if self._running.get(session_id):
                raise Conflict("这一轮还在回复，先停止再整理")
            self.store.record_turn(actor, session_id, turn_id)
            self._running[session_id] = turn_id
            self._execution_scopes[session_id] = scope
        token = CURRENT.set(scope)
        status, failure = "done", {}
        try:
            result = self._compact(actor, session_id, note, turn_id, scope)
        except BaseException as exc:
            status = "stopped" if scope.cancelled.is_set() or scope.stopped() else "error"
            failure = {"text": "整理已停止" if status == "stopped" else "上下文整理未完成，请重试", "error_code": "interrupted"}
            if isinstance(exc, InterruptedError):
                raise ValueError("已停止整理上下文") from None
            raise
        finally:
            scope.cancel()
            CURRENT.reset(token)
            self.store.finish_turn(turn_id, status, failure)
            self._release_turn(session_id, turn_id)
            self._drain_deferred_relays(turn_id)
        result["session"] = self.get(actor, session_id)
        return result

    def _compact(self, actor: str, session_id: str, note: str, turn_id: str, scope) -> dict:
        """Manual /compact: always update .pulla/progress.md; when a live SDK
        transcript exists, attempt native SDK /compact first so contextWindow
        and compact_metadata stay accurate, falling back to transcript reset."""
        from pulla.harness.bindings import chat_request
        from pulla.sdkhost.progress import PROGRESS_REL, write_progress

        item = self.store.get(actor, session_id)
        lines = []
        for message in (item.get("messages") or [])[-12:]:
            role = "用户" if message.get("role") == "user" else "助手"
            text = ((message.get("body") or {}).get("text") or "").strip()
            if text:
                lines.append(f"- {role}：{text[:600]}")
        body = (note or "").strip()
        if lines:
            body = (body + "\n\n## 最近对话摘录\n" + "\n".join(lines)).strip()
        binding = None
        if item.get("work_id") and self.work:
            from pulla.harness.adapter import after_compaction, HarnessAdapter
            from pulla.executor.surface import EngineSurface
            aligned = after_compaction(HarnessAdapter(EngineSurface(self.work)), actor, item["work_id"], kind=item["work_kind"])
            binding = aligned["view"]
            body += "\n"+aligned["attention"]
        workspace = self._account_workspace(actor, session_id, item["workspace"])
        write_progress(workspace.root, text=body, work=binding)
        before = load_usage(item.get("usage"))
        native_meta = None
        cred = self._credential(actor, item.get("model_preset"))
        if item.get("sdk_session_id") and self._model_override is None and sdk_available() and cred is not None:
            try:
                runtime = self._runtime(cred)
                with self._lock:
                    self._active_runtimes[session_id] = runtime
                cmd = f"/compact {note.strip()}".strip() if note and note.strip() else "/compact"
                req = chat_request(
                    session_id=session_id,
                    actor=actor,
                    text=cmd,
                    work=binding, work_service=self.work,
                    workspace=workspace,
                    skills=self.skills,
                    frozen_mcp={"services": [], "tools": [], "degraded": []},
                    mcp_service=self.mcp,
                    browser=self.browser,
                    history=[],
                    credential=cred,
                    runtime_name=runtime.name,
                    sdk_session_id=item.get("sdk_session_id"),
                    data_root=self.data_dir,
                    secrets_root=self.data_dir / "secrets",
                    config_root=self.data_dir / "sdk-config" / actor_dirname(actor),
                    session_store=self.store,
                    non_interactive=True,
                )
                req.turn_id, req.max_seconds = turn_id, 300
                compacted = runtime.run(req, TurnController(
                    emit=lambda event: self.store.append_event(turn_id, event.type, event.public()["data"]),
                    should_stop=lambda: scope.cancelled.is_set() or scope.stopped()))
                scope.check()
                if compacted.get("status") == "done" and compacted.get("sdk_session_id"):
                    native_meta = compacted.get("compacted") or {"trigger": "manual"}
                    self.store.set_sdk_session(actor, session_id, compacted["sdk_session_id"], runtime=compacted.get("runtime"))
            except Exception:
                scope.check()
                LOGGER.info("native /compact fell back to progress.md reset", exc_info=True)
                native_meta = None
        scope.check()
        attention = ""
        if item.get("work_id") and self.work:
            from pulla.executor.attention import focus
            attention = "上下文已整理，已自动对齐当前待办步骤。" + focus(self.work.read(actor, item["work_kind"], item["work_id"]))
        after = dict(before)
        if native_meta:
            if native_meta.get("post_tokens"):
                after["context_tokens"] = int(native_meta["post_tokens"])
                limit = int(after.get("context_limit") or CONTEXT_LIMIT)
                after["ratio"] = round(min(1.0, after["context_tokens"] / limit), 4) if limit else 0
            after["compacted_mode"] = "native"
            after["compact_metadata"] = native_meta
        else:
            self.store.set_sdk_session(actor, session_id, None, runtime=item.get("runtime"))
            after["context_tokens"] = 0
            after["ratio"] = 0
            after["compacted_mode"] = "progress"
        after["compacted_at"] = __import__("pulla.persist", fromlist=["now"]).now()
        self.store.set_usage(actor, session_id, after)
        self.store.append(
            actor,
            session_id,
            "system",
            {
                "text": attention or ("已整理上下文，历史摘要保存在进度文件中。" if not native_meta else "已通过原生压缩整理上下文，进度已同步写入进度文件。"),
                "kind": "compact",
                "mode": "native" if native_meta else "progress",
                "metadata": native_meta,
                "path": PROGRESS_REL.as_posix(),
            },
        )
        return {
            "ok": True,
            "mode": "native" if native_meta else "progress",
            "metadata": native_meta,
            "path": PROGRESS_REL.as_posix(),
            "before": before,
            "session": self.get(actor, session_id),
        }


CONTEXT_LIMIT = 200000


def load_usage(value) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value:
        try:
            import json

            data = json.loads(value)
            return data if isinstance(data, dict) else {}
        except ValueError:
            return {}
    return {}


def load_usage_list(value) -> list:
    if isinstance(value, list):
        return value
    if isinstance(value, str) and value:
        try:
            import json

            data = json.loads(value)
            return data if isinstance(data, list) else []
        except ValueError:
            return []
    return []
