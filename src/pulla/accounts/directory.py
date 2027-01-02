"""Enterprise directory and live template assignments. Groups have no role inside an order."""

import json
from uuid import uuid4

from pulla.persist import dump, now
from pulla.work.errors import Conflict, Missing

ROLES = ("super_admin", "template_admin", "connector_admin", "skill_admin", "mcp_admin")


def strings(values, label):
    if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
        raise ValueError(label + "应为字符串列表")
    return list(dict.fromkeys(v.strip() for v in values if v.strip()))


def tags(values):
    result = strings(values, "标签")
    if len(result) > 8 or any(len(v) > 32 for v in result):
        raise ValueError("最多 8 个标签，每个标签最多 32 字")
    return result


class Directory:
    @staticmethod
    def initialize_directory(db, cols):
        if "roles" not in cols:
            db.execute("ALTER TABLE account ADD COLUMN roles TEXT NOT NULL DEFAULT '[]'")
            db.execute("""UPDATE account SET roles=CASE WHEN is_admin=1 THEN '["super_admin"]'
                        WHEN designer=1 THEN '["template_admin"]' ELSE '[]' END""")
        if "roles_managed" not in cols:
            db.execute("ALTER TABLE account ADD COLUMN roles_managed INTEGER NOT NULL DEFAULT 0")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS account_group(id TEXT PRIMARY KEY,name TEXT UNIQUE NOT NULL,
                description TEXT DEFAULT '',created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS account_group_member(group_id TEXT NOT NULL REFERENCES account_group(id) ON DELETE CASCADE,
                account_name TEXT NOT NULL REFERENCES account(name),created_at TEXT NOT NULL,PRIMARY KEY(group_id,account_name));
            CREATE TABLE IF NOT EXISTS template_access(kind TEXT PRIMARY KEY,access_mode TEXT NOT NULL DEFAULT 'all',
                allowed_groups TEXT NOT NULL DEFAULT '[]',allowed_actors TEXT NOT NULL DEFAULT '[]',tags TEXT NOT NULL DEFAULT '[]',
                updated_at TEXT NOT NULL);
        """)

    def effective_roles(self, row, name):
        result = set(json.loads(row["roles"])) if row else set()
        if not row or not row["roles_managed"]:
            if name in self.initial_admins or (row and row["is_admin"]):
                result.add("super_admin")
            designer = row["designer"] if row else None
            if designer or (designer is None and name in self.initial_designers):
                result.add("template_admin")
        return sorted(result)

    initial_admins = initial_designers = frozenset()

    def roles_for(self, name):
        with self.tx(False) as db:
            return self.effective_roles(
                db.execute("SELECT * FROM account WHERE name=?", (name,)).fetchone(), name
            )

    @staticmethod
    def validate_names(db, table, column, values):
        known = {r[0] for r in db.execute(f"SELECT {column} FROM {table}")}
        if set(values) - known:
            raise ValueError("未知成员或分组：" + "、".join(sorted(set(values) - known)))

    def update_member(self, name, body):
        with self.tx() as db:
            self.validate_names(db, "account", "name", [name])
            if "roles" in body:
                roles = strings(body["roles"], "角色")
                if set(roles) - set(ROLES):
                    raise ValueError("未知模块角色")
                rows = list(db.execute("SELECT * FROM account"))
                if "super_admin" in self.effective_roles(next(r for r in rows if r["name"] == name), name):
                    if "super_admin" not in roles and not any(
                        r["name"] != name and "super_admin" in self.effective_roles(r, r["name"]) for r in rows
                    ):
                        raise Conflict("必须至少保留一位总管理员")
                db.execute(
                    "UPDATE account SET roles=?, roles_managed=1,is_admin=?,designer=? WHERE name=?",
                    (dump(roles), int("super_admin" in roles), int("template_admin" in roles), name),
                )
            if "groups" in body:
                groups = strings(body["groups"], "分组")
                self.validate_names(db, "account_group", "id", groups)
                db.execute("DELETE FROM account_group_member WHERE account_name=?", (name,))
                db.executemany(
                    "INSERT INTO account_group_member VALUES(?,?,?)", [(g, name, now()) for g in groups]
                )
            if "direct_templates" in body:
                selected = set(strings(body["direct_templates"], "模板"))
                for row in db.execute("SELECT * FROM template_access WHERE access_mode='scoped'").fetchall():
                    actors = set(json.loads(row["allowed_actors"]))
                    if (name in actors) != (row["kind"] in selected):
                        actors.symmetric_difference_update({name})
                        db.execute(
                            "UPDATE template_access SET allowed_actors=?,updated_at=? WHERE kind=?",
                            (dump(sorted(actors)), now(), row["kind"]),
                        )

    def member_page(self, query, role, offset, limit, *, basic=False):
        with self.tx(False) as db:
            found = []
            for row in db.execute(
                "SELECT name,roles,roles_managed,is_admin,designer FROM account ORDER BY name"
            ):
                name = row["name"]
                roles = self.effective_roles(row, name)
                if query.casefold() not in name.casefold() or (
                    role and role not in roles and not (role == "member" and not roles)
                ):
                    continue
                found.append(
                    {"name": name}
                    if basic
                    else {
                        "name": name,
                        "roles": roles,
                        "is_admin": "super_admin" in roles,
                        "can_design_templates": bool({"super_admin", "template_admin"}.intersection(roles)),
                    }
                )
            page = found[offset : offset + limit]
            if not basic:
                direct = [
                    (r[0], set(json.loads(r[1])))
                    for r in db.execute(
                        "SELECT kind,allowed_actors FROM template_access WHERE access_mode='scoped'"
                    )
                ]
                for item in page:
                    item["groups"] = [
                        r[0]
                        for r in db.execute(
                            "SELECT group_id FROM account_group_member WHERE account_name=?", (item["name"],)
                        )
                    ]
                    item["direct_templates"] = [kind for kind, actors in direct if item["name"] in actors]
            return {"accounts": page, "total": len(found), "more": offset + limit < len(found)}

    def groups(self):
        with self.tx(False) as db:
            return [
                {
                    **dict(r),
                    "members": [
                        m[0]
                        for m in db.execute(
                            "SELECT account_name FROM account_group_member WHERE group_id=? ORDER BY account_name",
                            (r["id"],),
                        )
                    ],
                }
                for r in db.execute("SELECT * FROM account_group ORDER BY name")
            ]

    def change_group(self, gid, method, body, *, membership=False):
        with self.tx() as db:
            if gid and not db.execute("SELECT id FROM account_group WHERE id=?", (gid,)).fetchone():
                raise Missing("找不到分组")
            if method == "DELETE":
                db.execute("DELETE FROM account_group WHERE id=?", (gid,))
                for kind, raw in db.execute("SELECT kind,allowed_groups FROM template_access").fetchall():
                    groups = json.loads(raw)
                    if gid in groups:
                        groups.remove(gid)
                        db.execute(
                            "UPDATE template_access SET allowed_groups=?,updated_at=? WHERE kind=?",
                            (dump(groups), now(), kind),
                        )
            elif membership:
                members = strings(body.get("members"), "成员")
                self.validate_names(db, "account", "name", members)
                db.execute("DELETE FROM account_group_member WHERE group_id=?", (gid,))
                db.executemany(
                    "INSERT INTO account_group_member VALUES(?,?,?)", [(gid, m, now()) for m in members]
                )
            else:
                name, desc = str(body.get("name") or "").strip(), str(body.get("description") or "").strip()
                if not name:
                    raise ValueError("请填写分组名称")
                if db.execute(
                    "SELECT id FROM account_group WHERE name=? AND id<>?", (name, gid or "")
                ).fetchone():
                    raise Conflict("分组名称已存在")
                if gid:
                    db.execute(
                        "UPDATE account_group SET name=?,description=?,updated_at=? WHERE id=?",
                        (name, desc, now(), gid),
                    )
                else:
                    gid = str(uuid4())
                    db.execute("INSERT INTO account_group VALUES(?,?,?,?,?)", (gid, name, desc, now(), now()))
                if "members" in body:
                    members = strings(body["members"], "成员")
                    self.validate_names(db, "account", "name", members)
                    db.execute("DELETE FROM account_group_member WHERE group_id=?", (gid,))
                    db.executemany(
                        "INSERT INTO account_group_member VALUES(?,?,?)", [(gid, m, now()) for m in members]
                    )
        return {"id": gid}

    def template_rules(self, actor, kinds):
        """One request-local directory snapshot. No member lists leave the directory."""
        keys = list(dict.fromkeys(kinds))
        result = {}
        with self.tx(False) as db:
            groups = {r[0] for r in db.execute(
                "SELECT group_id FROM account_group_member WHERE account_name=?", (actor,)
            )}
            for start in range(0, len(keys), 500):
                batch = keys[start:start + 500]
                marks = ','.join('?' for _ in batch)
                rows = db.execute(
                    f"SELECT kind,access_mode,allowed_groups,allowed_actors,tags FROM template_access WHERE kind IN ({marks})",
                    batch,
                )
                for kind, mode, allowed_groups, actors, labels in rows:
                    included = mode == "all" or actor in json.loads(actors) or not groups.isdisjoint(json.loads(allowed_groups))
                    result[kind] = {"access_mode": mode, "included": included, "tags": json.loads(labels)}
        return result

    def template_policy(self, kind):
        with self.tx(False) as db:
            row = db.execute("SELECT * FROM template_access WHERE kind=?", (kind,)).fetchone()
        return {
            "kind": kind,
            "updated_at": row["updated_at"] if row else None,
            "access_mode": row["access_mode"] if row else "all",
            **{k: json.loads(row[k]) if row else [] for k in ("allowed_groups", "allowed_actors", "tags")},
        }

    def save_policy(self, kind, body):
        with self.tx() as db:
            row = db.execute("SELECT * FROM template_access WHERE kind=?", (kind,)).fetchone()
            mode = body.get("access_mode", row["access_mode"] if row else "all")
            if mode not in ("all", "scoped"):
                raise ValueError("无效的可见范围")
            groups, actors, labels = [
                body.get(k, json.loads(row[k]) if row else [])
                for k in ("allowed_groups", "allowed_actors", "tags")
            ]
            groups, actors = strings(groups, "分组"), strings(actors, "成员")
            labels = list(dict.fromkeys(strings(labels, "标签")))[:8]
            self.validate_names(db, "account_group", "id", groups)
            self.validate_names(db, "account", "name", actors)
            db.execute(
                """INSERT INTO template_access(kind,access_mode,allowed_groups,allowed_actors,tags,updated_at) VALUES(?,?,?,?,?,?)
                ON CONFLICT(kind) DO UPDATE SET access_mode=excluded.access_mode,allowed_groups=excluded.allowed_groups,
                allowed_actors=excluded.allowed_actors,tags=excluded.tags,updated_at=excluded.updated_at""",
                (kind, mode, dump(groups), dump(actors), dump(tags(labels)), now()),
            )
        return self.template_policy(kind)

    def includes(self, actor, kind):
        with self.tx(False) as db:
            row = db.execute(
                "SELECT access_mode,allowed_groups,allowed_actors FROM template_access WHERE kind=?", (kind,)
            ).fetchone()
            if not row or row[0] == "all" or actor in json.loads(row[2]):
                return True
            groups = set(json.loads(row[1]))
            return any(
                r[0] in groups
                for r in db.execute("SELECT group_id FROM account_group_member WHERE account_name=?", (actor,))
            )
