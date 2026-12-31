"""HTTP routes for the harness product surface: sessions, skills, MCP, jobs, settings."""

from __future__ import annotations

import json
import os
from pathlib import Path

from pulla.auth import COOKIE, AccountStore, clean_name, request_actor, request_token
from pulla.browser.runtime import UnavailableBrowser
from pulla.mcp.client import ConnectorHub
from pulla.mcp.service import McpService
from pulla.mcp.store import McpStore
from pulla.schedule.service import JobService
from pulla.schedule.store import JobStore
from pulla.sessions.service import SessionInputClosed, SessionService
from pulla.sessions.store import SessionStore
from pulla.settings.service import SettingsService
from pulla.skills.service import SkillService
from pulla.skills.routes import skill_routes as _skill_routes
from pulla.skills.store import SkillStore
from pulla.templates.access import Access, Forbidden
from pulla.work.errors import Conflict, Missing


class Unauthorized(Exception):
    pass


class HarnessApp:
    def __init__(
        self,
        data_dir,
        access: Access,
        *,
        accounts: AccountStore | None = None,
        model=None,
        clock=None,
        connectors=None,
        browser=None,
        environ=None,
        work=None,
    ):
        data_dir = Path(data_dir)
        data_dir.mkdir(parents=True, exist_ok=True)
        self.access = access
        self.data_dir = data_dir
        self.work = work
        self.clock = clock
        self._environ = environ
        db = data_dir / "harness.sqlite"
        self.accounts = accounts or AccountStore(db)
        self.secrets = self.accounts.secrets
        self.settings = SettingsService(self.secrets, environ=environ)
        self.skills = SkillService(SkillStore(db), access, files_root=data_dir / "skills")
        self.mcp = McpService(McpStore(db), access, self.secrets, hub=ConnectorHub(connectors or {}, data_dir=self.data_dir, environ=environ))
        self.browser = browser or UnavailableBrowser()
        self.sessions = SessionService(
            SessionStore(db, connector_guard=access.require_connector_admin),
            data_dir / "sessions",
            skills=self.skills,
            mcp=self.mcp,
            settings=self.settings,
            browser=self.browser,
            model=model,
            work=work,
            data_dir=data_dir,
        )
        self.jobs = JobService(JobStore(db), clock=clock, runner=self.sessions.run_job)
        _migrate_accounts(data_dir, db)
        self._scheduler = None
        self._async_poller = None
        import threading
        self._async_poll_lock = threading.Lock()
        self._async_poll_inflight: set[str] = set()
        self._async_retry_offset = 0
        attach_error_wrappers(self)

    def _deliver_receipt(self, item: dict) -> dict:
        return self.sessions.deliver_async_receipt(
            item["actor"], item["session_id"], item["kind"], item["order_id"], item["step"],
            item["step_label"], item["request_id"], item["receipt_id"], dispatch_id=item["dispatch_id"],
        )

    def tick_async_receipts(self, *, now_dt=None) -> list[dict]:
        """Retry durable deliveries and poll due external requests."""
        from concurrent.futures import ThreadPoolExecutor
        import logging

        if self.work is None:
            return []
        log = logging.getLogger("pulla.work.async")
        recovered = []
        pending = self.work.list_pending_async_deliveries(limit=None)
        # Long-running turns may keep the first batch queued for many ticks.
        # Rotate the retry window so they cannot starve unrelated sessions.
        batch = 50
        start = self._async_retry_offset if self._async_retry_offset < len(pending) else 0
        self._async_retry_offset = start + batch if start + batch < len(pending) else 0
        for item in pending[start:start + batch]:
            try:
                delivery = self._deliver_receipt(item)
                recovered.append({**item, "recorded": False, "recovered_delivery": True, "delivery": delivery})
            except Exception:
                log.exception("async receipt delivery retry failed dispatch_id=%s", item["dispatch_id"])

        effective_now = now_dt if now_dt is not None else (self.clock() if callable(self.clock) else None)
        due = self.work.list_due_async_dispatches(now_dt=effective_now)
        if not due:
            return recovered
        claimed: list[tuple[str, str]] = []
        with self._async_poll_lock:
            for kind, row in due:
                did = row["dispatch_id"]
                if did not in self._async_poll_inflight:
                    self._async_poll_inflight.add(did)
                    claimed.append((kind, did))
        if not claimed:
            return recovered

        def _run_one(kind: str, dispatch_id: str) -> dict:
            try:
                outcome = self.work.poll_async_dispatch(kind, dispatch_id, now_dt=effective_now)
                if outcome.get("recorded"):
                    try:
                        outcome["delivery"] = self._deliver_receipt(outcome)
                    except Exception:  # noqa: BLE001 — keep poller alive and retry via pending_delivery_receipt_id
                        log.exception("async receipt delivery failed dispatch_id=%s", dispatch_id)
                return outcome
            except Exception:  # noqa: BLE001 — keep poller alive
                log.exception("async receipt poll failed kind=%s dispatch_id=%s", kind, dispatch_id)
                return {"recorded": False, "error": True}
            finally:
                with self._async_poll_lock:
                    self._async_poll_inflight.discard(dispatch_id)

        if len(claimed) == 1:
            return [*recovered, _run_one(*claimed[0])]
        with ThreadPoolExecutor(max_workers=min(4, len(claimed)), thread_name_prefix="pulla-async-poll") as pool:
            futures = [pool.submit(_run_one, kind, did) for kind, did in claimed]
            return [*recovered, *(f.result() for f in futures)]

    def start_scheduler(self, interval: float = 15.0, async_interval: float = 10.0):
        """Run due jobs and async receipt polls in separate background threads."""
        import logging
        import threading

        if self._scheduler is None:
            log = logging.getLogger("pulla.schedule")
            stop = threading.Event()

            def loop():
                while not stop.is_set():
                    try:
                        runs = self.jobs.tick()
                        if runs:
                            log.info("scheduled jobs ran: %d", len(runs))
                    except Exception:  # noqa: BLE001 — keep the loop alive
                        log.exception("scheduled job tick failed")
                    stop.wait(interval)

            thread = threading.Thread(target=loop, name="pulla-scheduler", daemon=True)
            thread.start()
            self._scheduler = (thread, stop)

        if self._async_poller is None and self.work is not None:
            async_log = logging.getLogger("pulla.work.async")
            async_stop = threading.Event()

            def async_loop():
                while not async_stop.is_set():
                    try:
                        results = self.tick_async_receipts()
                        recorded = sum(1 for r in results if r.get("recorded"))
                        if recorded:
                            async_log.info("async receipts recorded: %d", recorded)
                    except Exception:  # noqa: BLE001 — keep the loop alive
                        async_log.exception("async receipt poll tick failed")
                    async_stop.wait(async_interval)

            async_thread = threading.Thread(target=async_loop, name="pulla-async-receipts", daemon=True)
            async_thread.start()
            self._async_poller = (async_thread, async_stop)

        return self._scheduler

    def _shutdown(self):
        import time
        threads = []
        for attr in ("_scheduler", "_async_poller"):
            pair = getattr(self, attr, None)
            if pair:
                thread, stop = pair
                stop.set()
                threads.append(thread)
                setattr(self, attr, None)
        for thread in threads:
            thread.join(timeout=1)
        with self.sessions._lock:
            running = list(self.sessions._running.items())
        for sid, turn_id in running:
            with self.sessions.store.tx(write=False) as db:
                row = db.execute("SELECT actor FROM chat_session WHERE id=?", (sid,)).fetchone()
            if row:
                self.sessions.interrupt(row[0], sid, turn_id)
        deadline = time.monotonic() + 2
        while self.sessions._running and time.monotonic() < deadline:
            time.sleep(0.05)
        from pulla.container.docker import manager_for, runtime_mode

        docker_mode = runtime_mode(self._environ) == "docker"
        if docker_mode:
            manager_for(self.data_dir).revoke_turns()
        if callable(getattr(self.browser, "shutdown", None)):
            self.browser.shutdown()
        self.sessions.store.recover_running()
        if docker_mode:
            manager_for(self.data_dir).shutdown()

    def routes(self):
        from starlette.routing import Route

        return [
            Route("/api/auth/setup", self.auth_setup_status, methods=["GET"]),
            Route("/api/auth/setup-status", self.auth_setup_status, methods=["GET"]),
            Route("/api/auth/setup", self.auth_setup_create, methods=["POST"]),
            Route("/api/auth/login", self.login, methods=["POST"]),
            Route("/api/login", self.login, methods=["POST"]),
            Route("/api/auth/logout", self.logout, methods=["POST"]),
            Route("/api/auth/password", self.change_password, methods=["POST"]),
            Route("/api/auth/accounts", self.list_accounts, methods=["GET"]),
            Route("/api/auth/accounts/{name}/designer", self.set_designer, methods=["PUT"]),
            Route("/api/auth/accounts", self.create_account, methods=["POST"]),
            Route("/api/sessions", self.list_sessions, methods=["GET"]),
            Route("/api/sessions/{session_id}/rewind", self.rewind_session, methods=["POST"]),
            Route("/api/sessions", self.create_session, methods=["POST"]),
            Route("/api/session-folders", self.list_folders),
            Route("/api/session-folders", self.create_folder, methods=["POST"]),
            Route("/api/session-folders/{folder_id}", self.rename_folder, methods=["PATCH"]),
            Route("/api/session-folders/{folder_id}", self.delete_folder, methods=["DELETE"]),
            Route("/api/sessions/{session_id}/compact", self.compact_session, methods=["POST"]),
            Route("/api/sessions/{session_id}/clear-context", self.clear_context, methods=["POST"]),
            Route("/api/sessions/start", self.start_session, methods=["POST"]),
            Route("/api/sessions/{session_id}", self.get_session),
            Route("/api/sessions/{session_id}", self.patch_session, methods=["PATCH"]),
            Route("/api/sessions/{session_id}", self.delete_session, methods=["DELETE"]),
            Route("/api/sessions/{session_id}/messages", self.list_messages),
            Route("/api/sessions/{session_id}/messages", self.post_message, methods=["POST"]),
            Route("/api/sessions/{session_id}/turns/{turn_id}/events", self.turn_events, methods=["GET"]),
            Route("/api/sessions/{session_id}/turns/{turn_id}/stop", self.stop_turn, methods=["POST"]),
            Route("/api/sessions/{session_id}/turns/{turn_id}/supplement/{input_id}", self.cancel_supplement, methods=["DELETE"]),
            Route("/api/sessions/{session_id}/turns/{turn_id}/supplement", self.supplement_turn, methods=["POST"]),
            Route("/api/sessions/{session_id}/tasks/{task_id}/stop", self.stop_task, methods=["POST"]),
            Route("/api/sessions/{session_id}/permissions", self.resolve_permission, methods=["POST"]),
            Route("/api/sessions/{session_id}/workspace", self.set_workspace, methods=["POST"]),
            Route("/api/sessions/{session_id}/work", self.bind_work, methods=["POST"]),
            Route("/api/sessions/{session_id}/work", self.unbind_work, methods=["DELETE"]),
            Route("/api/notifications", self.list_notifications, methods=["GET"]),
            Route("/api/notifications/read", self.read_notifications, methods=["POST"]),
            Route("/api/notifications/dismiss", self.dismiss_notifications, methods=["POST"]),
            Route("/api/works", self.list_works, methods=["GET"]),
            Route("/api/works/{kind}/{order_id}", self.get_work, methods=["GET"]),
            Route("/api/runtime", self.runtime_status, methods=["GET"]),
            Route("/api/sessions/{session_id}/files", self.list_files, methods=["GET"]),
            Route("/api/sessions/{session_id}/files", self.upload_file, methods=["POST"]),
            Route("/api/sessions/{session_id}/files/{path:path}", self.read_file),
            Route("/api/sessions/{session_id}/files/{path:path}", self.delete_file, methods=["DELETE"]),
            Route("/api/skills", self.list_skills, methods=["GET"]),
            Route("/api/skills", self.save_skill, methods=["POST"]),
            *_skill_routes(self),
            Route("/api/skills/{name}", self.get_skill),
            Route("/api/skills/{name}", self.save_named_skill, methods=["PUT"]),
            Route("/api/skills/{name}/install", self.install_skill, methods=["POST"]),
            Route("/api/skills/{name}/enable", self.enable_skill, methods=["POST"]),
            Route("/api/skills/{name}/disable", self.disable_skill, methods=["POST"]),
            Route("/api/skills/{name}", self.uninstall_skill, methods=["DELETE"]),
            Route("/api/catalog/skills", self.catalog_skills),
            Route("/api/enterprise/skills", self.enterprise_skills, methods=["GET"]),
            Route("/api/enterprise/skills", self.publish_skill, methods=["POST"]),
            Route("/api/enterprise/skills/{name}", self.enterprise_skill),
            Route("/api/enterprise/skills/{name}/disable", self.disable_enterprise_skill, methods=["POST"]),
            Route("/api/enterprise/skills/{name}/enable", self.enable_enterprise_skill, methods=["POST"]),
            Route("/api/enterprise/skills/{name}/mandatory", self.set_enterprise_skill_mandatory, methods=["POST"]),
            Route("/api/mcp", self.list_mcp, methods=["GET"]),
            Route("/api/mcp/subscriptions", self.subscribe_mcp, methods=["POST"]),
            Route("/api/mcp/subscriptions/{name}", self.patch_mcp, methods=["PATCH"]),
            Route("/api/mcp/subscriptions/{name}", self.unsubscribe_mcp, methods=["DELETE"]),
            Route("/api/catalog/mcp", self.catalog_mcp),
            Route("/api/enterprise/mcp", self.enterprise_mcp_list, methods=["GET"]),
            Route("/api/enterprise/mcp", self.register_mcp, methods=["POST"]),
            Route("/api/enterprise/mcp/discover", self.discover_mcp, methods=["POST"]),
            Route("/api/enterprise/mcp/health", self.mcp_health, methods=["GET"]),
            Route("/api/enterprise/mcp/{name}/check", self.check_mcp, methods=["POST"]),
            Route("/api/enterprise/mcp/{name}", self.enterprise_mcp),
            Route("/api/enterprise/mcp/{name}/tools", self.set_mcp_tools, methods=["POST"]),
            Route("/api/enterprise/mcp/{name}/disable", self.disable_mcp, methods=["POST"]),
            Route("/api/enterprise/mcp/{name}/enable", self.enable_mcp, methods=["POST"]),
            Route("/api/jobs", self.list_jobs, methods=["GET"]),
            Route("/api/jobs", self.create_job, methods=["POST"]),
            Route("/api/jobs/preview", self.preview_job, methods=["POST"]),
            Route("/api/jobs/tick", self.tick_jobs, methods=["POST"]),
            Route("/api/jobs/{job_id}", self.get_job),
            Route("/api/jobs/{job_id}", self.patch_job, methods=["PATCH"]),
            Route("/api/jobs/{job_id}", self.delete_job, methods=["DELETE"]),
            Route("/api/jobs/{job_id}/enable", self.enable_job, methods=["POST"]),
            Route("/api/jobs/{job_id}/disable", self.disable_job, methods=["POST"]),
            Route("/api/jobs/{job_id}/run", self.run_job, methods=["POST"]),
            Route("/api/jobs/{job_id}/runs", self.job_runs),
            Route("/api/settings/command-allows", self.get_command_allows, methods=["GET"]),
            Route("/api/settings/command-allows/{allow_id}", self.delete_command_allow, methods=["DELETE"]),
            Route("/api/settings/tools", self.get_tools, methods=["GET"]),
            Route("/api/settings/tools", self.put_tools, methods=["PUT"]),
            Route("/api/settings/model", self.get_model, methods=["GET"]),
            Route("/api/settings/model", self.put_model, methods=["PUT"]),
            Route("/api/settings/models", self.get_models, methods=["GET"]),
            Route("/api/settings/models/test", self.test_model_preset, methods=["POST"]),
            Route("/api/settings/models/discover", self.discover_models, methods=["POST"]),
            Route("/api/settings/models/choices", self.model_choices, methods=["GET"]),
            Route("/api/settings/models/{scope}", self.put_model_slots, methods=["PUT"]),
            Route("/api/settings/models/{scope}/connections", self.create_model_connection, methods=["POST"]),
            Route("/api/settings/models/{scope}/connections/{connection_id}", self.update_model_connection, methods=["PUT"]),
            Route("/api/settings/models/{scope}/connections/{connection_id}", self.delete_model_connection, methods=["DELETE"]),
            Route("/api/settings/models/{scope}/presets", self.create_model_preset, methods=["POST"]),
            Route("/api/settings/models/{scope}/presets/{preset_id}", self.update_model_preset, methods=["PUT"]),
            Route("/api/settings/models/{scope}/presets/{preset_id}", self.delete_model_preset, methods=["DELETE"]),
            Route("/api/sessions/{session_id}/permission", self.session_permission, methods=["GET", "PATCH"]),
            Route("/api/settings/execution/consent", self.draft_consent, methods=["POST"]),
            Route("/api/settings/execution", self.execution_preferences, methods=["GET", "PUT"]),
            Route("/api/settings/enterprise/execution", self.enterprise_execution, methods=["PUT"]),
            Route("/api/sessions/{session_id}/model", self.set_session_model, methods=["PUT"]),
            Route("/api/browser/status", self.browser_status),
            *_browser_routes(self),
            *_account_file_routes(self),
            *_container_routes(self),
        ]

    def _actor(self, request) -> str:
        actor = request_actor(request, self.accounts)
        if not actor:
            raise Unauthorized("请先登录")
        if sid := request.path_params.get("session_id"):
            self.sessions.store.require_session(actor, sid)
        return actor

    async def auth_setup_status(self, request):
        initialized = self.accounts.has_accounts()
        default_admin = next(iter(sorted(self.access.admins)), "admin")
        return _ok(
            {
                "initialized": initialized,
                "needs_setup": not initialized,
                "default_admin": default_admin,
            }
        )

    async def auth_setup_create(self, request):
        payload = await _json(request)
        name = self.accounts.setup_first_admin(
            payload.get("name") or payload.get("account") or "",
            payload.get("password") or "",
        )
        token = self.accounts.issue(name)
        response = _ok({"token": token, "actor": name, "is_admin": True}, 201)
        _set_login_cookie(request, response, token)
        return response

    async def login(self, request):
        payload = await _json(request)
        try:
            name = clean_name(payload.get("name") or payload.get("account") or "")
        except ValueError as exc:
            return self._error(exc, 400)
        if not self.accounts.verify(name, payload.get("password") or ""):
            return self._error("账号或密码不对", 401)
        token = self.accounts.issue(name)
        response = _ok({"token": token, "actor": name, "is_admin": self.access.is_admin(name)})
        _set_login_cookie(request, response, token)
        return response

    async def logout(self, request):
        token = request_token(request)
        if token:
            self.accounts.revoke(token)
        response = _ok({"ok": True})
        response.delete_cookie(COOKIE, path="/")
        return response

    async def change_password(self, request):
        actor = self._actor(request)
        payload = await _json(request)
        if self.accounts.exists(actor) and not self.accounts.verify(actor, payload.get("current") or ""):
            return self._error("当前密码不对", 400)
        self.accounts.set_password(actor, payload.get("password") or "")
        token = self.accounts.issue(actor)
        response = _ok({"ok": True, "token": token})
        _set_login_cookie(request, response, token)
        return response

    async def list_accounts(self, request):
        actor = self.access.require_template_admin(self._actor(request))
        params = request.query_params
        return _ok(self.accounts.member_page(params.get("q", ""), params.get("role", ""),
                    max(0, int(params.get("offset", 0))), min(200, max(1, int(params.get("limit", 50)))),
                    basic=not self.access.is_super_admin(actor)))

    async def set_designer(self, request):
        self.access.require_admin(self._actor(request))
        name = request.path_params["name"]
        body = await request.json()
        self.accounts.set_designer(name, body.get("enabled"))
        return _ok({"name": name, "can_design_templates": self.access.can_design_templates(name)})

    async def create_account(self, request):
        self.access.require_admin(self._actor(request))
        payload = await _json(request)
        name = clean_name(payload.get("name") or "")
        if self.accounts.exists(name):
            raise Conflict("这个账号已经存在")
        self.accounts.set_password(name, payload.get("password") or "")
        return _ok({"name": name, "is_admin": self.access.is_admin(name)}, 201)

    def _error(self, exc, status=400):
        from starlette.responses import JSONResponse

        payload = {"error": str(exc), **({"detail": exc.detail} if hasattr(exc, "detail") else {})}
        if code := getattr(exc, "code", None):
            payload.update(rejected=True, code=code, message=str(exc))
        return JSONResponse(payload, status_code=status)

    def _catch(self, handler):
        async def wrapped(request):
            try:
                return await handler(request)
            except Unauthorized as exc:
                return self._error(exc, 401)
            except Forbidden as exc:
                return self._error(exc, 403)
            except Missing as exc:
                return self._error(exc, 404)
            except Conflict as exc:
                return self._error(exc, 409)
            except (ValueError, FileNotFoundError) as exc:
                return self._error(exc, 400)

        return wrapped

    async def list_sessions(self, request):
        query = (request.query_params.get("q") or "").strip()
        source = (request.query_params.get("source") or "").strip() or None
        return _ok({"sessions": await run_in_threadpool(self.sessions.list, self._actor(request), query=query, source=source)})

    async def rewind_session(self, request):
        payload = await _json(request)
        seq = payload.get("seq")
        if not isinstance(seq, int):
            raise ValueError("缺少要回退到的消息")
        return _ok(await run_in_threadpool(self.sessions.rewind, self._actor(request), request.path_params["session_id"], seq))

    async def create_session(self, request):
        payload = await _json(request)
        actor = self._actor(request)
        template = payload.get("intended_template_kind")
        card = None
        if template:
            card = self.sessions.workbench.opening_details(
                actor,
                template,
                payload.get("intent"),
                payload.get("scope"),
                continues=payload.get("continues"),
                continues_kind=payload.get("continues_kind"),
                allow_partial=True,
                allow_new_from_active=payload.get("allow_new_from_active", True) is True,
            )
        title = payload.get("title") or (f"办理：{card['title']}" if card else "")
        created = self.sessions.create(actor, title=title, source="work_opening" if card or payload.get("work_opening") is True else "chat", opening_card=card)
        return _ok(created, 201)

    async def get_session(self, request):
        raw = request.query_params.get("message_limit")
        limit = max(1, min(200, int(raw))) if raw is not None else None
        return _ok(await run_in_threadpool(self.sessions.get, self._actor(request), request.path_params["session_id"],
                                           message_limit=limit))

    async def list_messages(self, request):
        query = request.query_params
        before = int(query["before"]) if "before" in query else None
        limit = max(1, min(200, int(query.get("limit", "48"))))
        return _ok(await run_in_threadpool(self.sessions.store.message_page, self._actor(request),
                                           request.path_params["session_id"], before=before, limit=limit))

    async def session_permission(self, request):
        actor, sid = self._actor(request), request.path_params["session_id"]
        store = self.sessions.store.execution
        if request.method == "GET":
            return _ok(store.session(actor, sid))
        body = await _json(request)
        return _ok(store.switch(actor, sid, body.get("permission_level"), body.get("full_auto_consent"),
                                make_default=body.get("make_default", False)))

    async def execution_preferences(self, request):
        actor = self._actor(request)
        store = self.sessions.store.execution
        if request.method == "GET":
            return _ok(store.preferences(actor))
        return _ok(store.set_default(actor, (await _json(request)).get("permission_level")))

    async def draft_consent(self, request):
        return _ok(self.sessions.store.execution.validate_draft(self._actor(request), (await _json(request)).get("full_auto_consent")))

    async def enterprise_execution(self, request):
        self.access.require_super_admin(self._actor(request))
        return _ok(self.sessions.store.execution.set_enterprise((await _json(request)).get("allow_full_auto")))

    async def patch_session(self, request):
        payload = await _json(request)
        actor = self._actor(request)
        session_id = request.path_params["session_id"]
        if "folder_id" in payload or "tags" in payload:
            self.sessions.classify(actor, session_id, payload)
        if "pinned" in payload or "builder_sandbox" in payload:
            self.sessions.set_flags(
                actor,
                session_id,
                pinned=payload.get("pinned"),
                builder_sandbox=payload.get("builder_sandbox"),
            )
        if "title" in payload:
            return _ok(self.sessions.rename(actor, session_id, payload["title"] or ""))
        if not payload.keys() & {"folder_id", "tags", "pinned", "builder_sandbox"}:
            raise ValueError("请指定要修改的会话信息")
        return _ok(self.sessions.get(actor, session_id))

    async def list_folders(self, request):
        return _ok({"folders": self.sessions.list_folders(self._actor(request))})

    async def create_folder(self, request):
        payload = await _json(request)
        return _ok(self.sessions.create_folder(self._actor(request), payload.get("name") or ""), 201)

    async def rename_folder(self, request):
        payload = await _json(request)
        return _ok(self.sessions.rename_folder(self._actor(request), request.path_params["folder_id"], payload.get("name") or ""))

    async def delete_folder(self, request):
        return _ok(self.sessions.delete_folder(self._actor(request), request.path_params["folder_id"]))

    async def compact_session(self, request):
        payload = await _json(request)
        return _ok(await run_in_threadpool(self.sessions.compact, self._actor(request), request.path_params["session_id"], payload.get("note") or ""))

    async def clear_context(self, request):
        return _ok(await run_in_threadpool(self.sessions.clear_context, self._actor(request), request.path_params["session_id"]))

    async def delete_session(self, request):
        return _ok(await run_in_threadpool(self.sessions.delete, self._actor(request), request.path_params["session_id"], if_empty=request.query_params.get("if_empty") == "1"))

    async def post_message(self, request):
        payload = await _json(request)
        text = payload.get("text") or payload.get("message") or ""
        actor = self._actor(request)
        session_id = request.path_params["session_id"]
        if "continue_work" in payload:
            return _ok(await run_in_threadpool(self.sessions.continue_work, actor, session_id,
                                               payload["continue_work"], text), 202)
        if payload.get("relay_id"):
            return _ok(await run_in_threadpool(self.sessions.start_relay, actor, session_id,
                                               payload["relay_id"], payload.get("retry_turn_id"),
                                               payload.get("manual_retry") is True), 202)
        async_mode = bool(payload.get("async")) or request.query_params.get("async") == "1"
        if async_mode:
            return _ok(await run_in_threadpool(self.sessions.start_turn, actor, session_id, text,
                                               include_session=request.query_params.get("ack") != "1"), 202)
        return _ok(await run_in_threadpool(self.sessions.turn, actor, session_id, text))

    async def start_session(self, request):
        payload = await _json(request)
        text = (payload.get("text") or payload.get("message") or "").strip()
        if not text:
            return self._error(ValueError("请先说一句"), 400)
        async_mode = bool(payload.get("async")) or request.query_params.get("async") == "1"
        started = await run_in_threadpool(
            lambda: self.sessions.start_new(
                self._actor(request), text, title=payload.get("title") or "", wait=not async_mode
            )
        )
        return _ok(started, 202 if async_mode else 200)

    async def turn_events(self, request):
        actor = self._actor(request)
        session_id = request.path_params["session_id"]
        turn_id = request.path_params["turn_id"]
        after = int(request.query_params.get("after") or 0)
        stream = request.query_params.get("stream") == "1" or "text/event-stream" in (request.headers.get("accept") or "")
        if not stream:
            return _ok(await run_in_threadpool(self.sessions.turn_events, actor, session_id, turn_id, after=after))
        after = max(after, int(request.headers.get("last-event-id") or 0))
        await run_in_threadpool(self.sessions.store.require_turn, actor, session_id, turn_id)
        return _sse(lambda cursor: self.sessions.turn_events(actor, session_id, turn_id, after=cursor),
                    after=after, subscribe=lambda: self.sessions.store.subscribe(turn_id))

    async def stop_turn(self, request):
        return _ok(
            await run_in_threadpool(
                self.sessions.interrupt, self._actor(request),
                request.path_params["session_id"],
                request.path_params["turn_id"],
            )
        )

    async def cancel_supplement(self, request):
        return _ok(await run_in_threadpool(self.sessions.cancel_supplement, self._actor(request), **request.path_params))

    async def supplement_turn(self, request):
        payload = await _json(request)
        text = payload.get("text") or payload.get("message") or ""
        try:
            result = await run_in_threadpool(self.sessions.supplement, self._actor(request),
                                             request.path_params["session_id"], request.path_params["turn_id"], text)
        except SessionInputClosed as exc:
            return _ok({"error": str(exc), "code": "turn_input_closed"}, exc.status)
        return _ok(result)

    async def stop_task(self, request):
        return _ok(
            await run_in_threadpool(
                self.sessions.stop_task,
                self._actor(request),
                request.path_params["session_id"],
                request.path_params["task_id"],
            )
        )

    async def set_workspace(self, request):
        payload = await _json(request)
        return _ok(await run_in_threadpool(self.sessions.set_workspace, self._actor(request), request.path_params["session_id"], payload.get("path") or ""))

    async def get_command_allows(self, request):
        actor = self._actor(request)
        return _ok({"allows": self.settings.command_allows(actor)})

    async def delete_command_allow(self, request):
        actor = self._actor(request)
        allow_id = request.path_params["allow_id"]
        return _ok({"allows": self.settings.remove_command_allow(actor, allow_id)})

    async def resolve_permission(self, request):
        payload = await _json(request)
        return _ok(
            await run_in_threadpool(
                self.sessions.resolve_permission,
                self._actor(request),
                request.path_params["session_id"],
                payload.get("request_id") or "",
                payload.get("decision") or "",
                answers=payload.get("answers") if isinstance(payload.get("answers"), dict) else None,
                free_text=payload.get("free_text") if isinstance(payload.get("free_text"), str) else None,
                reason=payload.get("reason") if isinstance(payload.get("reason"), str) else None,
            )
        )

    async def bind_work(self, request):
        payload = await _json(request)
        return _ok(
            await run_in_threadpool(
                self.sessions.bind_work,
                self._actor(request),
                request.path_params["session_id"],
                payload.get("kind") or "",
                payload.get("order_id") or payload.get("id") or "",
            )
        )

    async def unbind_work(self, request):
        return _ok(await run_in_threadpool(self.sessions.unbind_work, self._actor(request), request.path_params["session_id"]))

    async def list_notifications(self, request):
        return _ok(await run_in_threadpool(self.sessions.notifications, self._actor(request)))

    async def read_notifications(self, request):
        payload = await _json(request)
        ids = payload.get("ids") if isinstance(payload.get("ids"), list) else None
        return _ok(await run_in_threadpool(self.sessions.mark_notifications_read, self._actor(request), ids))

    async def dismiss_notifications(self, request):
        payload = await _json(request)
        ids = payload.get("ids")
        if not isinstance(ids, list) or len(ids) > 100 or any(not isinstance(item, str) for item in ids):
            raise ValueError("请选择要删除的通知")
        return _ok(await run_in_threadpool(self.sessions.dismiss_notifications, self._actor(request), ids))

    async def list_works(self, request):
        if self.work is None:
            return _ok({"works": []})
        return _ok({"works": await run_in_threadpool(self.work.list_for, self._actor(request), kind=request.query_params.get("kind"))})

    async def get_work(self, request):
        if self.work is None:
            return self._error(Missing("工单服务尚未接入"), 404)
        return _ok(
            self.work.read(
                self._actor(request),
                request.path_params["kind"],
                request.path_params["order_id"],
            )
        )

    async def runtime_status(self, request):
        from pulla.container.docker import runtime_mode
        from pulla.harness.factory import sdk_available

        public = self.settings.public_model(self._actor(request))
        return _ok(
            {
                "sdk_available": sdk_available(),
                "model_configured": public.get("configured"),
                "runtime": runtime_mode(self._environ),
            }
        )

    async def list_files(self, request):
        return _ok(
            {
                "files": self.sessions.list_files(
                    self._actor(request), request.path_params["session_id"], request.query_params.get("subdir") or ""
                )
            }
        )

    async def upload_file(self, request):
        from starlette.concurrency import run_in_threadpool
        actor = self._actor(request)
        sid = request.path_params["session_id"]
        workspace = self.sessions.workspace(actor, sid)
        builder = self.sessions.store.get(actor, sid, message_limit=0).get("builder_id")
        async with request.form(max_part_size=65536, max_files=1, max_fields=8) as form:
            upload = form.get('file')
            if upload is None or not hasattr(upload, 'file'):
                raise ValueError('请选择文件')
            rel = str(form.get('path') or upload.filename or 'upload.bin')
            if builder and (upload.size or 0) > 16 * 1024 * 1024:
                raise ValueError('模板素材单次最多 16 MB；较大文件请通过文件管理器上传')
            written = await run_in_threadpool(workspace.put_stream, rel, upload.file, upload.size)
        path = written["path"]
        self.sessions.store.record_upload(actor, sid, path)
        if builder:
            from pulla.templates.materials import import_files
            body = await run_in_threadpool(workspace.resolve(path).read_bytes)
            import_files(self.sessions.workbench.templates,actor,builder,[(path.removeprefix("uploads/"),body)])
        return _ok(written, 201)

    async def read_file(self, request):
        actor = self._actor(request)
        session_id = request.path_params["session_id"]
        rel = request.path_params["path"]
        if request.query_params.get("download") in {"1", "true", "yes"}:
            from starlette.responses import FileResponse
            path = self.sessions.workspace(actor, session_id).resolve(rel, exist_ok=False)
            if not path.is_file(): raise ValueError('请选择文件')
            return FileResponse(path, filename=path.name, media_type='application/octet-stream')
        return _ok(await run_in_threadpool(self.sessions.read_file, actor, session_id, rel))

    async def delete_file(self, request):
        return _ok(self.sessions.delete_file(self._actor(request), request.path_params["session_id"], request.path_params["path"]))

    async def list_skills(self, request):
        return _ok({"skills": await run_in_threadpool(self.skills.inventory, self._actor(request),
                                                       bodies=request.query_params.get("summary") != "1")})

    async def get_skill(self, request):
        actor = self._actor(request)
        name = request.path_params["name"]
        matches = await run_in_threadpool(self.skills.inventory, actor, name=name)
        if not matches:
            raise Missing("账号下没有这个技能")
        return _ok(matches[0])

    async def save_skill(self, request):
        payload = await _json(request)
        return _ok(
            self.skills.save_personal(
                self._actor(request),
                name=payload.get("name") or "",
                body=payload.get("body") or "",
                title=payload.get("title") or "",
                description=payload.get("description") or "",
            ),
            201,
        )

    async def save_named_skill(self, request):
        payload = await _json(request)
        payload["name"] = request.path_params["name"]
        request._json = payload  # noqa: SLF001
        saved = self.skills.save_personal(
            self._actor(request),
            name=payload["name"],
            body=payload.get("body") or "",
            title=payload.get("title") or "",
            description=payload.get("description") or "",
        )
        return _ok(saved)

    async def install_skill(self, request):
        payload = await _json(request)
        version = payload.get("version")
        follow = payload.get("follow")
        overwrite = payload.get("overwrite_personal", False)
        if not isinstance(overwrite, bool):
            raise ValueError("overwrite_personal 必须是布尔值，只有明确传入 true 才会替换个人原稿")
        return _ok(
            self.skills.install(
                self._actor(request),
                request.path_params["name"],
                version=version,
                follow=follow,
                overwrite_personal=overwrite,
            )
        )

    async def enable_skill(self, request):
        return _ok(self.skills.set_enabled(self._actor(request), request.path_params["name"], True))

    async def disable_skill(self, request):
        return _ok(self.skills.set_enabled(self._actor(request), request.path_params["name"], False))

    async def uninstall_skill(self, request):
        return _ok(self.skills.uninstall(self._actor(request), request.path_params["name"]))

    async def catalog_skills(self, request):
        self._actor(request)
        return _ok({"skills": self.skills.catalog(self._actor(request))})

    async def enterprise_skills(self, request):
        actor = self.skills.require_designer(self._actor(request))
        return _ok({"skills": self.skills.catalog(actor, include_disabled=True)})

    async def publish_skill(self, request):
        payload = await _json(request)
        return _ok(
            self.skills.publish(
                self._actor(request),
                name=payload.get("name") or "",
                body=payload.get("body") or "",
                title=payload.get("title") or "",
                description=payload.get("description") or "",
                mandatory=payload.get("mandatory") if "mandatory" in payload else None,
            ),
            201,
        )

    async def set_enterprise_skill_mandatory(self, request):
        payload = await _json(request)
        return _ok(
            self.skills.set_mandatory(
                self._actor(request),
                request.path_params["name"],
                bool(payload.get("mandatory")),
            )
        )

    async def enterprise_skill(self, request):
        return _ok(self.skills.enterprise(self._actor(request), request.path_params["name"]))

    async def disable_enterprise_skill(self, request):
        return _ok(self.skills.disable(self._actor(request), request.path_params["name"]))

    async def enable_enterprise_skill(self, request):
        return _ok(self.skills.enable(self._actor(request), request.path_params["name"]))

    async def list_mcp(self, request):
        return _ok({"subscriptions": self.mcp.subscriptions(self._actor(request))})

    async def subscribe_mcp(self, request):
        return _ok(self.mcp.subscribe(self._actor(request), await _json(request)), 201)

    async def patch_mcp(self, request):
        return _ok(self.mcp.update_subscription(self._actor(request), request.path_params["name"], await _json(request)))

    async def unsubscribe_mcp(self, request):
        return _ok(self.mcp.unsubscribe(self._actor(request), request.path_params["name"]))

    async def catalog_mcp(self, request):
        self._actor(request)
        return _ok({"services": self.mcp.catalog(self._actor(request))})

    async def enterprise_mcp_list(self, request):
        actor = self.mcp.require_admin(self._actor(request))
        return _ok({"services": self.mcp.catalog(actor, include_disabled=True)})

    async def register_mcp(self, request):
        return _ok(self.mcp.register(self._actor(request), await _json(request)), 201)

    async def discover_mcp(self, request):
        actor = self._actor(request)
        return _ok(await run_in_threadpool(self.mcp.discover, actor, await _json(request)))

    async def mcp_health(self, request):
        return _ok({"health": self.mcp.health(self._actor(request))})

    async def check_mcp(self, request):
        actor = self._actor(request)
        payload = await _json(request)
        return _ok(await run_in_threadpool(self.mcp.check, actor, request.path_params["name"], payload))

    async def enterprise_mcp(self, request):
        return _ok(self.mcp.enterprise(self._actor(request), request.path_params["name"]))

    async def set_mcp_tools(self, request):
        payload = await _json(request)
        return _ok(self.mcp.set_tools(self._actor(request), request.path_params["name"], payload.get("tools") or []))

    async def disable_mcp(self, request):
        return _ok(self.mcp.disable(self._actor(request), request.path_params["name"]))

    async def enable_mcp(self, request):
        return _ok(self.mcp.enable(self._actor(request), request.path_params["name"]))

    async def list_jobs(self, request):
        return _ok({"jobs": self.jobs.list(self._actor(request))})


    def _check_job_session(self, actor: str, payload: dict) -> None:
        mode = payload.get("session_mode") or ("continue" if payload.get("session_id") else "new")
        if mode != "continue":
            return
        session_id = payload.get("session_id")
        if not session_id:
            raise ValueError("请选择要继续的对话")
        try:
            self.sessions.get(actor, str(session_id))
        except Exception as exc:
            raise ValueError("找不到这场对话，请重新选择") from exc

    async def preview_job(self, request):
        payload = await _json(request)
        self._actor(request)
        return _ok(self.jobs.preview(payload.get("schedule") or ""))

    async def get_tools(self, request):
        from pulla.harness.tools_catalog import public_catalog

        actor = self._actor(request)
        return _ok({"tools": public_catalog(self.settings.tool_policy(actor))})

    async def put_tools(self, request):
        from pulla.harness.tools_catalog import public_catalog

        actor = self._actor(request)
        policy = self.settings.update_tool_policy(actor, await _json(request))
        return _ok({"tools": public_catalog(policy)})

    async def create_job(self, request):
        actor = self._actor(request)
        payload = await _json(request)
        self._check_job_session(actor, payload)
        return _ok(self.jobs.create(actor, payload), 201)

    async def get_job(self, request):
        return _ok(self.jobs.get(self._actor(request), request.path_params["job_id"]))

    async def patch_job(self, request):
        actor = self._actor(request)
        payload = await _json(request)
        self._check_job_session(actor, payload)
        return _ok(self.jobs.update(actor, request.path_params["job_id"], payload))

    async def delete_job(self, request):
        return _ok(self.jobs.delete(self._actor(request), request.path_params["job_id"]))

    async def enable_job(self, request):
        return _ok(self.jobs.set_enabled(self._actor(request), request.path_params["job_id"], True))

    async def disable_job(self, request):
        return _ok(self.jobs.set_enabled(self._actor(request), request.path_params["job_id"], False))

    async def run_job(self, request):
        actor = self._actor(request)
        return _ok(await run_in_threadpool(self.jobs.run_one, actor, request.path_params["job_id"]))

    async def job_runs(self, request):
        return _ok({"runs": self.jobs.runs(self._actor(request), request.path_params["job_id"])})

    async def tick_jobs(self, request):
        # Manual ticks are limited to the caller; background scheduling is internal.
        actor = self._actor(request)
        payload = await _json(request)
        if payload.get("now"):
            self.access.require_admin(actor)
        from pulla.persist import parse_time
        when = parse_time(payload["now"]) if payload.get("now") else None
        return _ok({"runs": await run_in_threadpool(lambda: self.jobs.tick(when, actor=actor))})

    async def get_model(self, request):
        return _ok(self.settings.public_model(self._actor(request)))

    async def put_model(self, request):
        actor = self._actor(request)
        return _ok(self.settings.update_model(await _json(request), actor, self.access.is_admin(actor)))

    # ---- model presets (需求 6) -------------------------------------
    def _model_scope(self, request) -> tuple[str, str]:
        actor = self._actor(request)
        scope = request.path_params.get("scope") or ""
        if scope not in {"enterprise", "personal"}:
            raise Missing("没有这个模型配置层")
        if scope == "enterprise":
            self.access.require_admin(actor)
        return actor, scope

    async def get_models(self, request):
        actor = self._actor(request)
        return _ok(self.settings.models_overview(actor, self.access.is_admin(actor)))

    async def model_choices(self, request):
        actor = self._actor(request)
        return _ok({"choices": self.settings.session_choices(actor), "resolved": self.settings.public_model(actor)})

    async def put_model_slots(self, request):
        actor, scope = self._model_scope(request)
        return _ok(self.settings.presets.set_slots(scope, actor, await _json(request)))

    async def create_model_connection(self, request):
        actor, scope = self._model_scope(request)
        return _ok(self.settings.presets.save_connection(scope, actor, await _json(request)), 201)

    async def update_model_connection(self, request):
        actor, scope = self._model_scope(request)
        return _ok(self.settings.presets.save_connection(scope, actor, await _json(request), request.path_params["connection_id"]))

    async def delete_model_connection(self, request):
        actor, scope = self._model_scope(request)
        self.settings.presets.delete_connection(scope, actor, request.path_params["connection_id"])
        return _ok({"ok": True})

    async def create_model_preset(self, request):
        actor, scope = self._model_scope(request)
        return _ok(self.settings.presets.create(scope, actor, await _json(request)), 201)

    async def update_model_preset(self, request):
        actor, scope = self._model_scope(request)
        return _ok(self.settings.presets.update(scope, actor, request.path_params["preset_id"], await _json(request)))

    async def delete_model_preset(self, request):
        actor, scope = self._model_scope(request)
        self.settings.presets.delete(scope, actor, request.path_params["preset_id"])
        return _ok({"ok": True})

    async def test_model_preset(self, request):
        actor = self._actor(request)
        payload = await _json(request)
        return _ok(await run_in_threadpool(self.settings.test_preset, actor, self.access.is_admin(actor), payload))

    async def discover_models(self, request):
        actor = self._actor(request)
        payload = await request.json()
        return _ok(await run_in_threadpool(self.settings.test_preset, actor, self.access.is_admin(actor), payload, discover=True))

    async def set_session_model(self, request):
        actor = self._actor(request)
        session_id = request.path_params["session_id"]
        choice = ((await _json(request)).get("preset") or "").strip()
        if choice and not any(item["id"] == choice for item in self.settings.session_choices(actor)):
            raise ValueError("这个模型不可用，请先在个人设置里配置")
        self.sessions.store.require_session(actor, session_id)
        with self.sessions._lock:
            if session_id in self.sessions._running:
                raise ValueError("当前回复结束或停止后可切换模型")
            self.sessions.store.set_classification(actor, session_id, model_preset=choice)
        return _ok(self.sessions.get(actor, session_id))

    async def browser_status(self, request):
        from pulla.browser.api import browser_status_payload

        return _ok(browser_status_payload(self, self._actor(request)))


def attach_error_wrappers(app: HarnessApp):
    """Wrap every route handler so Forbidden/Missing/Conflict become HTTP errors."""
    skip = {
        "routes", "accounts", "start_scheduler", "tick_async_receipts", "clock",
        "access", "secrets", "settings", "skills", "mcp", "browser", "sessions", "jobs", "work", "data_dir",
    }
    for name in dir(app):
        if name.startswith("_") or name in skip:
            continue
        value = getattr(app, name)
        if callable(value) and not name[0].isupper():
            setattr(app, name, app._catch(value))
    return app


def _migrate_accounts(data_dir, db):
    """Move legacy sessions/<id> folders into accounts/<actor>/sessions/<id> (idempotent)."""
    import logging

    from pulla.accounts.migrate import migrate

    try:
        report = migrate(data_dir, db_path=db)
    except Exception:  # noqa: BLE001 — never block startup; old paths still resolve
        logging.getLogger("pulla.accounts").exception("account layout migration failed")
        return
    if report["moved"] or report["failed"]:
        logging.getLogger("pulla.accounts").info(
            "account layout migration: moved=%d failed=%d", len(report["moved"]), len(report["failed"])
        )


def _browser_routes(app):
    from pulla.browser.api import browser_routes

    return browser_routes(app)


def _container_routes(app):
    from pulla.container.api import container_routes

    return container_routes(app)


def _account_file_routes(app):
    from pulla.accounts.api import account_file_routes

    return account_file_routes(app)


def _ok(payload, status=200):
    from starlette.responses import JSONResponse

    return JSONResponse(payload, status_code=status)


async def _json(request) -> dict:
    if request.headers.get("content-type", "").startswith("application/json"):
        try:
            data = await request.json()
        except json.JSONDecodeError as exc:
            if not (await request.body()).strip(): return {}
            raise ValueError("请求 JSON 格式无效") from exc
        if not isinstance(data, dict): raise ValueError("请求内容必须是 JSON 对象")
        return data
    return {}


def _sse(pull, *, after=0, subscribe):
    from starlette.responses import StreamingResponse
    import asyncio
    import json

    async def events():
        cursor = after
        with subscribe() as changed:
            while True:
                changed.clear()
                page = await asyncio.to_thread(pull, cursor)
                for event in page.get("events") or []:
                    cursor = event["seq"]
                    payload = {"type": event["type"], "data": event.get("data") or {}, "seq": event["seq"]}
                    yield f"id: {cursor}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                status = (page.get("turn") or {}).get("status") or "running"
                if status != "running":
                    yield f"event: done\ndata: {json.dumps(page.get('turn') or {}, ensure_ascii=False)}\n\n"
                    break
                try:
                    await asyncio.wait_for(changed.wait(), 10)
                except TimeoutError:
                    yield ": heartbeat\n\n"

    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


async def run_in_threadpool(func, *args, **kwargs):
    from starlette.concurrency import run_in_threadpool as _run

    return await _run(func, *args, **kwargs)


def _set_login_cookie(request, response, token):
    secure = request.url.scheme == "https" or os.environ.get("PULLA_SECURE_COOKIE") == "1"
    response.set_cookie(COOKIE, token, httponly=True, secure=secure, samesite="lax", max_age=30 * 86400, path="/")
