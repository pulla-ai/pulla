"""Skill enterprise pool and account pool.

Skills are instruction folders (SKILL.md). They cannot close work-order slots
and this service does not write work-order completion records.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from uuid import uuid4

from pulla.persist import require_name
from pulla.skill.flywheel import cannot_close_slot
from pulla.skills import bundle
from pulla.skills.parse import compose_skill, parse_skill, plain_description
from pulla.skills.store import SkillStore
from pulla.templates.access import Access, Forbidden
from pulla.work.errors import Conflict, Missing

SCRIPT_SUFFIXES = {".py", ".sh", ".bash", ".zsh", ".js", ".mjs", ".ts", ".exe", ".bin", ".ps1"}


class SkillService:
    def __init__(self, store: SkillStore, access: Access, *, files_root=None):
        self.store = store
        self.access = access
        self.files_root = Path(files_root) if files_root else None

    def require_designer(self, actor: str) -> str:
        return self.access.require_skill_admin(actor)

    def publish(
        self,
        actor: str,
        *,
        name: str,
        body: str,
        title: str = "",
        description: str = "",
        files: dict | None = None,
        mandatory: bool | None = None, submission_id=None, review_note="", expected_version=None,
    ) -> dict:
        self.require_designer(actor)
        name = require_name(name, label="技能名")
        parsed = parse_skill(body)
        title = title or parsed["title"] or name
        description = plain_description(description or parsed["description"], title)
        composed = compose_skill(
            name=name, title=title, description=description, body=body
        )
        self._reject_scripts(composed)
        clean = self._clean_files(files)
        record = self.store.publish(
            actor, name=name, body=composed, title=title, description=description, mandatory=mandatory,
            submission_id=submission_id, review_note=review_note, expected_version=expected_version, files=clean,
        )
        self._write_enterprise_file(name, record["version"], composed, clean)
        record["files"] = self.store.file_index("enterprise", "", name, record["version"])
        return record

    def set_mandatory(self, actor: str, name: str, mandatory: bool) -> dict:
        self.require_designer(actor)
        return self.store.set_mandatory(name, bool(mandatory))

    def disable(self, actor: str, name: str) -> dict:
        self.require_designer(actor)
        return self.store.set_status(name, "disabled")

    def enable(self, actor: str, name: str) -> dict:
        self.require_designer(actor)
        return self.store.set_status(name, "published")

    def catalog(self, actor: str, *, include_disabled=False) -> list[dict]:
        if include_disabled:
            self.require_designer(actor)
        items = self.store.list_enterprise(include_disabled=include_disabled)
        usage = self.store.usage_summary()
        for item in items:
            stat = usage.get(item["name"])
            item["usage_count"] = stat["loads"] if stat else 0
            item["completed_orders"] = stat["completed_orders"] if stat else 0
            item["unique_actors"] = stat["unique_actors"] if stat else 0
            item["last_used_at"] = stat["last_used_at"] if stat else None
        return items

    def record_usage(
        self,
        actor: str,
        *,
        name: str,
        session_id: str = "",
        source: str = "",
        version: int | None = None,
        ok: bool = True,
        order_id=None, work_kind=None, order_completed=False,
    ) -> None:
        if not name:
            return
        self.store.record_usage(
            actor,
            skill_name=name, order_id=order_id, work_kind=work_kind, order_completed=order_completed,
            session_id=session_id,
            source=source,
            version=version,
            ok=ok,
        )

    def usage_stats(self, actor: str, *, scope: str = "mine") -> list[dict]:
        if scope == "enterprise":
            self.require_designer(actor)
            summary = self.store.usage_summary()
        else:
            summary = self.store.usage_summary(actor=actor)
        return sorted(summary.values(), key=lambda x: (-x["loads"], x["name"]))

    def enterprise(self, actor: str, name: str, version: int | None = None) -> dict:
        meta = self.store.enterprise_meta(name)
        if meta["status"] != "published" and not self.access.can_manage_skills(actor):
            raise Missing("没有这个企业技能")
        ver = version or meta["current_version"]
        if not ver:
            raise Missing("这个企业技能还没有版本")
        item = self.store.enterprise_version(name, ver)
        item["mandatory"] = meta.get("mandatory", False)
        item["status"] = meta["status"]
        item["versions"] = self.store.versions(name)
        item["files"] = self.store.file_index("enterprise", "", name, ver)
        return item

    def _is_mandatory_enterprise(self, name: str) -> bool:
        try:
            meta = self.store.enterprise_meta(name)
            return meta["status"] == "published" and bool(meta.get("mandatory"))
        except Missing:
            return False

    def _mandatory_items(self) -> list[dict]:
        out = []
        for meta in self.store.list_enterprise(include_disabled=False):
            if not meta.get("mandatory") or not meta.get("current_version"):
                continue
            try:
                published = self.store.enterprise_version(meta["name"], meta["current_version"])
            except Missing:
                continue
            out.append(
                {
                    "name": meta["name"],
                    "source": "enterprise",
                    "follow_latest": True,
                    "pin_version": None,
                    "version": published["version"],
                    "title": published["title"],
                    "description": published["description"],
                    "body": published["body"],
                    "enabled": True,
                    "mandatory": True,
                    "readonly": True,
                    "unavailable": False,
                    "forked_from": None,
                }
            )
        return out

    def inventory(self, actor: str) -> list[dict]:
        items = []
        seen = set()
        usage = self.store.usage_summary(actor=actor)
        account_rows = {r["name"]: r for r in self.store.list_account(actor)}
        for mandatory in self._mandatory_items():
            mandatory["file_count"] = len(self._file_index(actor, mandatory))
            existing = account_rows.get(mandatory["name"])
            if existing and existing.get("source") == "personal" and (existing.get("body") or "").strip():
                mandatory["has_shadowed_personal"] = True
            stat = usage.get(mandatory["name"])
            mandatory["usage_count"] = stat["loads"] if stat else 0
            mandatory["completed_orders"] = stat["completed_orders"] if stat else 0
            mandatory["last_used_at"] = stat["last_used_at"] if stat else None
            items.append(mandatory)
            seen.add(mandatory["name"])
        for record in account_rows.values():
            if record["name"] in seen:
                continue
            item = self._resolve(actor, record)
            item["file_count"] = len(self._file_index(actor, item))
            stat = usage.get(item["name"])
            if item.get("source") == "enterprise":
                item["completed_orders"] = stat["completed_orders"] if stat else 0
            item["usage_count"] = stat["loads"] if stat else 0
            item["last_used_at"] = stat["last_used_at"] if stat else None
            items.append(item)
        return items

    def install(
        self,
        actor: str,
        name: str,
        *,
        version: int | None = None,
        follow: bool | None = None,
        overwrite_personal: bool = False,
    ) -> dict:
        meta = self.store.enterprise_meta(name)
        if meta["status"] != "published":
            raise Conflict("这个企业技能已停用，不能安装")
        if not overwrite_personal:
            try:
                existing = self.store.get_account(actor, name)
            except Missing:
                existing = None
            if existing and existing.get("source") == "personal" and (existing.get("body") or "").strip():
                raise Conflict(
                    f"你已有同名个人技能「{name}」，直接安装会覆盖个人原稿；请先改名保留个人版，或显式确认替换"
                )
        if version is None and follow is None:
            follow = True
        if version is not None:
            follow = False
            self.store.enterprise_version(name, version)
            pin = version
        else:
            pin = None
        title = meta["title"]
        description = meta["description"]
        return self.store.put_account(
            actor,
            {
                "name": name,
                "source": "enterprise",
                "follow_latest": bool(follow),
                "pin_version": pin,
                "body": None,
                "title": title,
                "description": description,
                "enabled": True,
                "forked_from": None,
            },
        )

    def save_personal(
        self, actor: str, *, name: str, body: str, title: str = "", description: str = "", files: dict | None = None
    ) -> dict:
        name = require_name(name, label="技能名")
        if self._is_mandatory_enterprise(name):
            raise Conflict("这是企业强制推送的基础技能，不能在个人池覆盖")
        parsed = parse_skill(body)
        title = title or parsed["title"] or name
        description = plain_description(description or parsed["description"], title)
        composed = compose_skill(
            name=name, title=title, description=description, body=body
        )
        self._reject_scripts(composed)
        clean = self._clean_files(files) if files is not None else None
        forked = None
        inherited = None
        try:
            current = self.store.get_account(actor, name)
            if current["source"] == "enterprise":
                resolved = self._resolve(actor, current)
                forked = f"{name}/{resolved.get('version') or '?'}"
                if resolved.get("version"):
                    inherited = self.store.files("enterprise", "", name, resolved["version"])
            else:
                forked = current.get("forked_from")
        except Missing:
            current = None
        if clean is not None:
            self.store.replace_files("account", actor, name, clean)
        elif inherited is not None:
            self.store.replace_files("account", actor, name, inherited)
        return self.store.put_account(
            actor,
            {
                "name": name,
                "source": "personal",
                "follow_latest": False,
                "pin_version": None,
                "body": composed,
                "title": title,
                "description": description,
                "enabled": True if current is None else current["enabled"],
                "forked_from": forked,
            },
        )

    def set_enabled(self, actor: str, name: str, enabled: bool) -> dict:
        if not enabled and self._is_mandatory_enterprise(name):
            raise Conflict("这是企业强制推送的基础技能，不能停用")
        item = self.store.get_account(actor, name)
        item["enabled"] = enabled
        return self.store.put_account(actor, item)

    def uninstall(self, actor: str, name: str):
        if self._is_mandatory_enterprise(name):
            raise Conflict("这是企业强制推送的基础技能，不能移除")
        self.store.delete_account(actor, name)
        self.store.replace_files("account", actor, name, {})
        return {"ok": True, "name": name}

    # ---- detail / edit of folder skills ----

    def resolve_effective(self, actor: str, name: str, *, require_enabled: bool = False) -> dict:
        """Single authoritative resolution: mandatory enterprise > account installed/personal."""
        mandatory = next((m for m in self._mandatory_items() if m["name"] == name), None)
        if mandatory is not None:
            item = dict(mandatory)
            try:
                existing = self.store.get_account(actor, name)
            except Missing:
                existing = None
            if existing and existing.get("source") == "personal" and (existing.get("body") or "").strip():
                item["has_shadowed_personal"] = True
            return item
        record = self.store.get_account(actor, name)
        if require_enabled and not record.get("enabled", True):
            raise Missing("找不到本账号技能池中的该技能")
        item = self._resolve(actor, record)
        if require_enabled and item.get("unavailable"):
            raise Missing("找不到本账号技能池中的该技能")
        return item

    def _resolve_for_view(self, actor: str, name: str) -> dict:
        return self.resolve_effective(actor, name, require_enabled=False)

    def detail(self, actor: str, name: str) -> dict:
        item = self._resolve_for_view(actor, name)
        item["files"] = self._file_index(actor, item)
        item["editable"] = item["source"] == "personal" and not item.get("mandatory")
        item["submissions"] = [s for s in self.store.list_submissions(actor=actor) if s["name"] == name][:5]
        return item

    def read_file(self, actor: str, name: str, path: str) -> dict:
        path = bundle.clean_path(path)
        item = self._resolve_for_view(actor, name)
        return self._read_file_content(item, self._files_of(actor, item), path)

    def read_enterprise_file(self, actor: str, name: str, path: str, version: int | None = None) -> dict:
        path = bundle.clean_path(path)
        item = self.enterprise(actor, name, version)
        return self._read_file_content(item, self._files_of(actor, item), path)

    @staticmethod
    def _read_file_content(item: dict, files: dict[str, bytes], path: str) -> dict:
        if path == bundle.SKILL_FILE:
            return {"path": path, "text": True, "content": item.get("body") or "", "size": len((item.get("body") or "").encode())}
        data = files.get(path)
        if data is None:
            raise Missing("技能里没有这个文件")
        if bundle.is_text(path, data):
            return {"path": path, "text": True, "content": data.decode("utf-8"), "size": len(data)}
        return {"path": path, "text": False, "content": "", "size": len(data)}

    def put_file(self, actor: str, name: str, path: str, content: str) -> dict:
        path = bundle.clean_path(path)
        record = self._ensure_personal(actor, name)
        if path == bundle.SKILL_FILE:
            return self.save_personal(actor, name=name, body=content, title=record.get("title") or "", description="")
        data = (content or "").encode("utf-8")
        if bundle.is_script(path, data):
            raise ValueError("技能只收说明和资料，不能放可执行脚本")
        if len(data) > bundle.MAX_FILE_BYTES:
            raise ValueError("单个文件太大")
        existing = self.store.files("account", actor, name)
        existing[path] = data
        self._clean_files(existing)  # enforce count / total limits
        self.store.put_file("account", actor, name, path, data)
        self.store.put_account(actor, self.store.get_account(actor, name))
        return self.detail(actor, name)

    def delete_file(self, actor: str, name: str, path: str) -> dict:
        path = bundle.clean_path(path)
        if path == bundle.SKILL_FILE:
            raise ValueError("SKILL.md 不能删除")
        self._ensure_personal(actor, name)
        self.store.delete_file("account", actor, name, path)
        return self.detail(actor, name)

    def _ensure_personal(self, actor: str, name: str) -> dict:
        if self._is_mandatory_enterprise(name):
            raise Conflict("这是企业强制推送的基础技能，不能直接修改")
        record = self.store.get_account(actor, name)
        if record["source"] == "personal":
            return record
        resolved = self._resolve(actor, record)
        if resolved.get("unavailable"):
            raise Conflict(resolved.get("reason") or "企业技能不可用")
        self.save_personal(actor, name=name, body=resolved["body"], title=resolved.get("title") or "", description=resolved.get("description") or "")
        return self.store.get_account(actor, name)

    # ---- fork enterprise -> personal ----

    def fork(self, actor: str, name: str, *, version: int | None = None, new_name: str = "", overwrite: bool = False) -> dict:
        meta = self.store.enterprise_meta(name)
        if meta["status"] != "published" and not self.access.can_manage_skills(actor):
            raise Missing("没有这个企业技能")
        ver = version or meta["current_version"]
        if not ver:
            raise Missing("这个企业技能还没有版本")
        published = self.store.enterprise_version(name, ver)
        target = require_name(new_name or name, label="技能名")
        if self._is_mandatory_enterprise(target):
            raise Conflict("这是企业强制推送的基础技能，不能同名覆盖；请另起一个个人技能名称")
        try:
            current = self.store.get_account(actor, target)
        except Missing:
            current = None
        if current is not None and current["source"] == "personal" and not overwrite:
            raise Conflict(f"你已经有一份叫 {target} 的个人技能，请换个名字或确认覆盖")
        body = _rename_front(published["body"], target)
        files = self.store.files("enterprise", "", name, ver)
        self.store.replace_files("account", actor, target, files)
        self.store.put_account(
            actor,
            {
                "name": target,
                "source": "personal",
                "follow_latest": False,
                "pin_version": None,
                "body": body,
                "title": published["title"],
                "description": published["description"],
                "enabled": True if current is None else current["enabled"],
                "forked_from": f"{name}/{ver}",
            },
        )
        return self.detail(actor, target)

    def fork_to_workspace(self, actor: str, name: str, workspace) -> dict:
        """Copy an effective skill into the session's skills/<name>/ draft so it overrides only this session."""
        item = None
        try:
            item = self._resolve(actor, self.store.get_account(actor, name))
        except Missing:
            meta = self.store.enterprise_meta(name)
            if meta["status"] != "published" or not meta["current_version"]:
                raise
            published = self.store.enterprise_version(name, meta["current_version"])
            item = {**published, "source": "enterprise", "pin_version": published["version"], "follow_latest": False}
        if item.get("unavailable"):
            raise Conflict(item.get("reason") or "技能不可用")
        root = Path(workspace.root) / "skills" / name
        if (root / bundle.SKILL_FILE).exists():
            raise Conflict("这场会话里已经有这个技能的草稿")
        root.mkdir(parents=True, exist_ok=True)
        (root / bundle.SKILL_FILE).write_text(item["body"], encoding="utf-8")
        for path, data in self._files_of(actor, item).items():
            dest = root / bundle.clean_path(path)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        return {"ok": True, "name": name, "path": f"skills/{name}/SKILL.md"}

    # ---- ZIP / Git import and export ----

    def import_files(self, actor: str, raw: dict, *, name: str = "", fallback_name: str = "", overwrite: bool = False, origin: str = "") -> dict:
        body, helpers, skipped = bundle.normalize_files(raw)
        parsed = parse_skill(body)
        target = require_name(bundle.slug(name or parsed["name"] or fallback_name), label="技能名")
        try:
            current = self.store.get_account(actor, target)
        except Missing:
            current = None
        if current is not None and not overwrite:
            raise Conflict(f"已经有叫 {target} 的技能，请换个名字或勾选覆盖")
        if current is not None and current["source"] == "enterprise":
            self.store.delete_account(actor, target)
        saved = self.save_personal(actor, name=target, body=_rename_front(body, target) if parsed["name"] else body, files=helpers)
        result = self.detail(actor, saved["name"])
        result["skipped"] = skipped
        result["origin"] = origin
        return result

    def import_zip(self, actor: str, data: bytes, *, name: str = "", filename: str = "", overwrite: bool = False) -> dict:
        raw = bundle.read_zip(data)
        stem = Path(filename or "").stem
        return self.import_files(actor, raw, name=name, fallback_name=stem, overwrite=overwrite, origin="zip")

    def import_git(self, actor: str, url: str, *, ref: str = "", subdir: str = "", name: str = "", overwrite: bool = False, runner=None) -> dict:
        raw = bundle.clone_skill(url, ref=ref, subdir=subdir, runner=runner)
        tail = (subdir or "").strip("/").split("/")[-1] if subdir else url.rstrip("/").split("/")[-1].removesuffix(".git")
        return self.import_files(actor, raw, name=name, fallback_name=tail, overwrite=overwrite, origin="git")

    def export_zip(self, actor: str, name: str) -> tuple[bytes, str]:
        item = self._resolve_for_view(actor, name)
        if item.get("unavailable"):
            raise Conflict(item.get("reason") or "技能不可用")
        return bundle.write_zip(name, item["body"], self._files_of(actor, item)), f"{name}.zip"

    def export_enterprise_zip(self, actor: str, name: str, version: int | None = None) -> tuple[bytes, str]:
        item = self.enterprise(actor, name, version)
        files = self.store.files("enterprise", "", name, item["version"])
        return bundle.write_zip(name, item["body"], files), f"{name}-v{item['version']}.zip"

    # ---- submit a personal revision back to the enterprise pool ----

    def submit(self, actor: str, name: str, *, note: str = "", target_name: str = "") -> dict:
        record = self.store.get_account(actor, name)
        if record["source"] != "personal":
            raise Conflict("只能提交个人改版；企业版请先 Fork 再修改")
        base_name, base_version = name, None
        forked = record.get("forked_from") or ""
        if "/" in forked:
            base_name, _, ver = forked.partition("/")
            base_version = int(ver) if ver.isdigit() else None
        target = require_name(target_name or base_name, label="技能名")
        if any(s["name"] == name and s["status"] == "pending" for s in self.store.list_submissions(actor=actor)):
            raise Conflict("这个技能已经有一条待审核的提交")
        sid = uuid4().hex
        item = self.store.add_submission(
            {
                "id": sid,
                "actor": actor,
                "name": name,
                "target_name": target,
                "base_version": base_version,
                "title": record.get("title") or "",
                "description": record.get("description") or "",
                "body": record.get("body") or "",
                "note": (note or "").strip()[:500],
            }
        )
        self.store.replace_files("submission", sid, name, self.store.files("account", actor, name))
        return item

    def my_submissions(self, actor: str) -> list[dict]:
        return self.store.list_submissions(actor=actor)

    def review_queue(self, actor: str, status: str | None = None) -> list[dict]:
        self.require_designer(actor)
        items = self.store.list_submissions(status=status or None)
        for item in items:
            try:
                meta = self.store.enterprise_meta(item["target_name"])
                item["current_version"] = meta["current_version"]
            except Missing:
                item["current_version"] = None
            item["stale"] = bool(item["base_version"] and item["current_version"] and item["current_version"] > item["base_version"])
        return items

    def submission_detail(self, actor: str, submission_id: str) -> dict:
        item = self.store.submission(submission_id)
        if item["actor"] != actor:
            self.require_designer(actor)
        item["files"] = self.store.file_index("submission", submission_id, item["name"])
        return item

    def approve(self, actor: str, submission_id: str, *, note: str = "", expected_version=None) -> dict:
        self.require_designer(actor)
        item = self.store.submission(submission_id)
        if item["status"] != "pending":
            raise Conflict("这条提交已经处理过")
        files = self.store.files("submission", submission_id, item["name"])
        self.publish(
            actor,
            name=item["target_name"],
            body=_rename_front(item["body"], item["target_name"]),
            title=item["title"],
            description=item["description"],
            files=files, submission_id=submission_id, review_note=note, expected_version=expected_version,
        )
        return self.store.submission(submission_id)

    def reject(self, actor: str, submission_id: str, *, note: str = "") -> dict:
        self.require_designer(actor)
        return self.store.review_submission(submission_id, status="rejected", reviewer=actor, note=note)

    def withdraw(self, actor: str, submission_id: str) -> dict:
        item = self.store.submission(submission_id)
        if item["actor"] != actor:
            raise Forbidden("只能撤回自己的提交")
        return self.store.review_submission(submission_id, status="withdrawn", reviewer=actor)

    # ---- file helpers ----

    def _clean_files(self, files: dict | None) -> dict[str, bytes]:
        out: dict[str, bytes] = {}
        total = 0
        for path, data in (files or {}).items():
            safe = bundle.clean_path(path)
            if safe == bundle.SKILL_FILE:
                continue
            blob = data.encode("utf-8") if isinstance(data, str) else bytes(data)
            if bundle.is_script(safe, blob):
                raise ValueError(f"技能只收说明和资料，不能放可执行脚本：{safe}")
            if len(blob) > bundle.MAX_FILE_BYTES:
                raise ValueError(f"单个文件太大：{safe}")
            total += len(blob)
            out[safe] = blob
        if len(out) > bundle.MAX_FILES:
            raise ValueError(f"辅助文件超过 {bundle.MAX_FILES} 个")
        if total > bundle.MAX_TOTAL_BYTES:
            raise ValueError("技能文件总大小超限")
        return out

    def _files_of(self, actor: str, item: dict) -> dict[str, bytes]:
        if item.get("source") == "personal":
            return self.store.files("account", actor, item["name"])
        if item.get("version"):
            return self.store.files("enterprise", "", item["name"], item["version"])
        return {}

    def _file_index(self, actor: str, item: dict) -> list[dict]:
        if item.get("source") == "personal":
            return self.store.file_index("account", actor, item["name"])
        if item.get("version"):
            return self.store.file_index("enterprise", "", item["name"], item["version"])
        return []

    def resolve_all(self, actor: str, *, workspace=None, include_builtins: bool = True) -> list[dict]:
        """Effective skills for a session: enabled account skills, workspace drafts,
        and read-only platform built-in skills (lowest precedence)."""
        from pulla.skills.builtins import load_builtin_skills

        drafts = {}
        if workspace is not None:
            drafts = workspace.draft_skills()
        items = []
        seen = set()
        for mandatory in self._mandatory_items():
            items.append(mandatory)
            seen.add(mandatory["name"])
        for record in self.store.list_account(actor):
            if record["name"] in seen or not record["enabled"]:
                continue
            resolved = self._resolve(actor, record)
            if resolved.get("unavailable"):
                continue
            name = resolved["name"]
            if name in drafts:
                parsed = parse_skill(drafts[name])
                resolved = {
                    **resolved,
                    "body": drafts[name],
                    "title": parsed["title"] or resolved.get("title") or name,
                    "description": parsed["description"] or resolved.get("description") or "",
                    "override": "workspace",
                }
            items.append(resolved)
            seen.add(name)
        for name, body in drafts.items():
            if name in seen:
                continue
            parsed = parse_skill(body)
            items.append(
                {
                    "name": name,
                    "title": parsed["title"] or name,
                    "description": parsed["description"],
                    "body": body,
                    "source": "workspace",
                    "override": "workspace",
                    "enabled": True,
                    "version": None,
                }
            )
            seen.add(name)
        if include_builtins:
            for item in load_builtin_skills():
                if item["name"] not in seen:
                    items.append(dict(item))
                    seen.add(item["name"])
        return items

    def work_skills(self, actor, view, *, workspace=None):
        from pulla.skills.parse import parse_skill
        available = {s["name"]: s for s in self.resolve_all(actor, workspace=workspace)}
        inline = view.get("starter_skill_draft") or {}
        if inline.get("name") and inline.get("body"):
            available.setdefault(inline["name"], dict(inline, source="template", title=inline["name"], version=view.get("template_version")))
        names = list(view.get("starter_skills") or []) + self.store.ranked_for(view["kind"])
        for meta in self.store.list_enterprise(include_disabled=False):
            item = self.store.enterprise_version(meta["name"], meta["current_version"])
            if view["kind"] in parse_skill(item["body"])["work_kinds"]:
                names.append(meta["name"])
            if meta["name"] in names:
                available.setdefault(meta["name"], {**item, "source": "enterprise"})
        return [available[name] for name in dict.fromkeys(names) if name in available]

    def materialize(self, actor: str, workspace) -> list[dict]:
        """Copy resolved account skills into a read-only session folder. Drafts are left in place."""
        effective = self.resolve_all(actor, workspace=workspace)
        root = workspace.root / ".pulla" / "skills"
        if root.exists():
            for child in root.iterdir():
                if child.is_dir():
                    skill = child / "SKILL.md"
                    if skill.exists():
                        try:
                            os.chmod(skill, 0o644)
                        except OSError:
                            pass
                    # drop stale copies that are no longer in the account list
        import shutil

        if root.exists():
            shutil.rmtree(root)
        root.mkdir(parents=True, exist_ok=True)
        snapshot = []
        for item in effective:
            if item.get("override") == "workspace":
                snapshot.append({k: item[k] for k in item if k != "body"} | {"body_available": True, "path": f"skills/{item['name']}/SKILL.md"})
                continue
            dest = root / item["name"] / "SKILL.md"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(item["body"], encoding="utf-8")
            try:
                os.chmod(dest, 0o444)
            except OSError:
                pass
            helper_paths = []
            for rel, data in self._files_of(actor, item).items():
                target = dest.parent / bundle.clean_path(rel)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                try:
                    os.chmod(target, 0o444)
                except OSError:
                    pass
                helper_paths.append(rel)
            if helper_paths:
                item = {**item, "files": helper_paths}
            snapshot.append(
                {
                    **{k: item[k] for k in item if k != "body"},
                    "body_available": True,
                    "path": f".pulla/skills/{item['name']}/SKILL.md",
                }
            )
        return snapshot

    def read_body(self, actor: str, name: str, *, workspace=None) -> dict:
        for item in self.resolve_all(actor, workspace=workspace):
            if item["name"] == name:
                return item
        raise Missing("这场会话里没有这个技能")

    def _resolve(self, actor: str, record: dict) -> dict:
        item = dict(record)
        if item["source"] == "personal":
            parsed = parse_skill(item.get("body") or "")
            item["version"] = None
            item["title"] = item.get("title") or parsed["title"] or item["name"]
            item["description"] = item.get("description") or parsed["description"]
            item["unavailable"] = False
            return item
        try:
            meta = self.store.enterprise_meta(item["name"])
        except Missing:
            item["unavailable"] = True
            item["reason"] = "企业技能已经不在池里"
            return item
        if meta["status"] != "published" and not item.get("pin_version"):
            item["unavailable"] = True
            item["reason"] = "企业技能已停用"
            return item
        version = item.get("pin_version") if not item.get("follow_latest") else meta["current_version"]
        if item.get("follow_latest"):
            version = meta["current_version"]
        if not version:
            item["unavailable"] = True
            item["reason"] = "还没有可跟随的企业版本"
            return item
        try:
            published = self.store.enterprise_version(item["name"], version)
        except Missing:
            item["unavailable"] = True
            item["reason"] = f"钉住的版本 {version} 不存在"
            return item
        item["body"] = published["body"]
        item["version"] = published["version"]
        item["title"] = published["title"]
        item["description"] = published["description"]
        item["unavailable"] = False
        return item

    def _reject_scripts(self, body: str):
        # First version is documentation only. A skill body that clearly embeds a
        # runnable script file is refused; ordinary fenced examples in markdown are ok.
        lower = body.lower()
        for suffix in SCRIPT_SUFFIXES:
            token = f"skill{suffix}"
            if f"```{suffix.lstrip('.')}\n# executable" in lower or f"run:{token}" in lower:
                raise ValueError("第一版技能只支持说明文档，不能带可执行脚本")
        # explicit filenames often used to smuggle a script into a folder upload
        if "#!/usr/bin/env" in body or body.lstrip().startswith("#!/"):
            raise ValueError("第一版技能只支持说明文档，不能带可执行脚本")

    def _write_enterprise_file(self, name: str, version: int, body: str, files: dict | None = None):
        if not self.files_root:
            return
        path = self.files_root / "enterprise" / name / f"v{version}" / "SKILL.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        for rel, data in (files or {}).items():
            dest = path.parent / bundle.clean_path(rel)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)


_FRONT_NAME = re.compile(r"^(name:\s*).*$", re.MULTILINE)


def _rename_front(body: str, name: str) -> str:
    """Point the frontmatter name at the new skill name; leave the body alone."""
    text = body or ""
    if not text.startswith("---"):
        return text
    end = text.find("\n---", 3)
    if end < 0:
        return text
    head = text[:end]
    if _FRONT_NAME.search(head):
        head = _FRONT_NAME.sub(lambda m: m.group(1) + name, head, count=1)
    else:
        head = head.rstrip("\n") + f"\nname: {name}"
    return head + text[end:]


def refuse_to_close_slot():
    cannot_close_slot()
