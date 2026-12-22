"""Business pack contract.

A pack declares what must exist (slots, routes, confirmations and core actions).
It does not orchestrate an Agent, and the engine does not import any Agent SDK.

Slot kinds:
    delivery  the Agent or a person hands in content or files (PutWorkSlot)
    capture   the work order itself reads an external system and records the fact
    action    the work order itself performs a core advancement (write, publish, …)
              and may freeze the order until a receipt arrives

The Agent prepares and delivers. It never executes a capture or an action.
Capture and action are capabilities sealed into this kind of work order.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Literal, Protocol

from pulla.work.errors import Conflict

SlotKind = Literal["delivery", "capture", "action", "sub_order"]


@dataclass(frozen=True)
class BoundCapability:
    name: str
    kind: Literal["capture", "action"]
    connector_tool: str = ""
    credential_slot: str = ""
    compare_step: str = ""
    title: str = ""


@dataclass(frozen=True)
class SlotSpec:
    id: str
    label: str
    description: str
    kind: SlotKind = "delivery"
    tool: str = "PutWorkSlot"
    # Registered processor name for capture/action slots. Never executable code.
    handler: str = ""
    optional: bool = False
    stoppable: bool = False
    expected_files: tuple[str, ...] = ()
    # Optional per-lamp skill name and preset prompt attached just-in-time when this lamp is active.
    skill: str = ""
    prompt: str = ""
    compare_step: str = ""
    connector_tool: str = ""
    credential_slot: str = ""
    capabilities: tuple[BoundCapability, ...] = ()
    sub_kind: str = ""
    sub_route: str = ""
    sub_scope_map: tuple[tuple[str, str], ...] = ()

    def bound_capabilities(self) -> tuple[BoundCapability, ...]:
        if self.capabilities:
            return self.capabilities
        if self.handler and self.kind in {"capture", "action"}:
            return (
                BoundCapability(
                    name=self.handler,
                    kind=self.kind,
                    connector_tool=self.connector_tool,
                    credential_slot=self.credential_slot,
                    compare_step=self.compare_step,
                ),
            )
        return ()


@dataclass(frozen=True)
class Route:
    id: str
    label: str
    steps: tuple[str, ...]
    confirm: frozenset[str] = field(default_factory=frozenset)


@dataclass(frozen=True)
class ActionResult:
    """Outcome of a pack-owned capture or action.

    status:
        done     the result is the step content
        pending  the action was sent; the order stays frozen until reconcile
        failed   a definite failure; the step returns to todo, the attempt is kept
        absent   reconcile found nothing yet; the order stays frozen, nothing changes
    """

    status: Literal["done", "pending", "failed", "absent"]
    request: str
    data: dict[str, Any] = field(default_factory=dict)


class ActionHandler(Protocol):
    def prepare(self, doc: dict, proposal: dict) -> dict: ...

    def execute(self, doc: dict, prepared: dict, request: str) -> ActionResult: ...

    def reconcile(self, doc: dict, request: str) -> ActionResult: ...


class CaptureHandler(Protocol):
    def capture(self, doc: dict) -> dict: ...


@dataclass(frozen=True)
class BusinessPack:
    """A hot-pluggable declaration of what must exist for one kind of work."""

    kind: str
    title: str
    slots: tuple[SlotSpec, ...]
    routes: tuple[Route, ...]
    goals: dict[str, str]
    # Optional human-facing choices shown on the opening card, keyed by route id.
    route_labels: dict[str, str] = field(default_factory=dict)
    normalize: Callable[..., dict] | None = None
    captures: dict[str, CaptureHandler] = field(default_factory=dict)
    actions: dict[str, ActionHandler] = field(default_factory=dict)
    step_captures: dict[str, dict[str, CaptureHandler]] = field(default_factory=dict)
    step_actions: dict[str, dict[str, ActionHandler]] = field(default_factory=dict)
    # Optional: narrow the catalogue for a given opening scope (e.g. no ticket key).
    available: Callable[[dict], tuple[Route, ...]] | None = None
    # Optional: choose a route id from the opening scope.
    select_route: Callable[[dict], str] | None = None
    # Published template version. Unversioned handwritten packs leave this empty.
    version: int | None = None

    domain: str = "general"
    trigger_hint: str = ""
    opening_fields: tuple[dict, ...] = ()
    readonly_tools: tuple[str, ...] = ()
    starter_skills: tuple[str, ...] = ()
    starter_skill_draft: dict = field(default_factory=dict)
    visibility: Literal["enterprise_archive", "private"] = "enterprise_archive"

    tags: tuple[str, ...] = ()
    connector_names: dict[str, str] = field(default_factory=dict)
    capability_titles: dict[str, str] = field(default_factory=dict)

    def __post_init__(self):
        sub_orders = {s.id for s in self.slots if s.kind == "sub_order"}
        for route in self.routes:
            if extra := sub_orders.intersection(route.confirm):
                raise ValueError("子工单节点不支持额外人工确认，请在子模板内部设置确认边界：" + "、".join(sorted(extra)))

    def metadata(self):
        return {"tags": list(self.tags), "domain": self.domain, "trigger_hint": self.trigger_hint,
                "opening_fields": list(self.opening_fields), "readonly_tools": list(self.readonly_tools),
                "starter_skills": list(self.starter_skills), "visibility": self.visibility}

    def slot(self, step: str) -> SlotSpec:
        for item in self.slots:
            if item.id == step:
                return item
        raise Conflict(f"本业务包没有步骤「{step}」")

    def labels(self) -> dict[str, str]:
        return {item.id: item.label for item in self.slots}

    def descriptions(self) -> dict[str, str]:
        return {item.id: item.description for item in self.slots}

    def tools(self) -> dict[str, str]:
        return {item.id: item.tool for item in self.slots}

    def action_ids(self) -> frozenset[str]:
        return frozenset(item.id for item in self.slots if item.kind == "action")

    def capture_handlers(self, step: str) -> dict[str, CaptureHandler]:
        found = dict(self.step_captures.get(step) or {})
        if not found and step in self.captures:
            spec = self.slot(step)
            found[spec.handler or step] = self.captures[step]
        return found

    def action_handlers(self, step: str) -> dict[str, ActionHandler]:
        found = dict(self.step_actions.get(step) or {})
        if not found and step in self.actions:
            spec = self.slot(step)
            found[spec.handler or step] = self.actions[step]
        return found

    def _match_handler(self, step: str, handlers_map: dict[str, Any], requested: str | None, kind_label: str):
        if not handlers_map:
            return None, None
        req = str(requested or "").strip()
        if not req:
            if len(handlers_map) == 1:
                name, handler = next(iter(handlers_map.items()))
                return name, handler
            spec = self.slot(step)
            if spec.handler and spec.handler in handlers_map:
                return spec.handler, handlers_map[spec.handler]
            names = ", ".join(handlers_map.keys())
            raise Conflict(f"此步骤绑定了多个{kind_label}能力，请传 handler 指定要执行的能力（可选：{names}）")
        if req in handlers_map:
            return req, handlers_map[req]
        # Match by connector_tool ref or short capability suffix for ergonomic calling.
        matches: list[tuple[str, Any]] = []
        caps = {c.name: c for c in self.slot(step).bound_capabilities()}
        for name, handler in handlers_map.items():
            cap = caps.get(name)
            ref = (getattr(handler, "spec", {}) or {}).get("connector_tool") or (cap.connector_tool if cap else "")
            short_ref = ref.split(".", 1)[1] if "." in ref else ref
            short_name = name.rsplit(".", 1)[-1] if "." in name else name
            if req in {ref, short_ref, short_name}:
                matches.append((name, handler))
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            names = ", ".join(n for n, _ in matches)
            raise Conflict(f"能力名「{req}」匹配到多个绑定，请传完整 handler 名（可选：{names}）")
        names = ", ".join(handlers_map.keys())
        raise Conflict(f"此步骤未绑定名为「{req}」的{kind_label}能力（可选：{names}）")

    def resolve_capture(self, step: str, handler_name: str | None = None) -> tuple[str | None, CaptureHandler | None]:
        return self._match_handler(step, self.capture_handlers(step), handler_name, "读取")

    def resolve_action(self, step: str, handler_name: str | None = None) -> tuple[str | None, ActionHandler | None]:
        return self._match_handler(step, self.action_handlers(step), handler_name, "执行")

    def capability_title(self, step: str, handler_name: str, handler: Any = None) -> str:
        cap = next((c for c in self.slot(step).bound_capabilities() if c.name == handler_name), None)
        ref = (getattr(handler, "spec", {}) or {}).get("connector_tool") or (cap.connector_tool if cap else "")
        if cap and cap.title:
            return cap.title
        if ref and self.capability_titles.get(ref):
            return self.capability_titles[ref]
        if ref:
            return ref
        return handler_name

    def route(self, route_id: str) -> Route:
        for item in self.routes:
            if item.id == route_id:
                return item
        raise Conflict("所选办理类型不适用于本次委托")

    def routes_for(self, scope: dict) -> tuple[Route, ...]:
        return self.available(scope) if self.available else self.routes

    def variant(self, scope: dict) -> str:
        """Choose a route id: pack hook, explicit scope.route, a boolean flag, or the only route."""
        if scope.get("route"):
            return scope["route"]
        if self.select_route:
            return self.select_route(scope)
        available = self.routes_for(scope)
        ids = [item.id for item in available]
        for item in available:
            if scope.get(item.id):
                return item.id
        if len(ids) == 1:
            return ids[0]
        if available:
            return available[0].id
        raise Conflict("请选择办理类型")

    def _chosen(self, scope: dict) -> Route:
        wanted = self.variant(scope)
        for item in self.routes_for(scope):
            if item.id == wanted:
                return item
        raise Conflict("所选路线不适用于本次开单条件")

    def full_route(self, scope: dict) -> list[str]:
        return list(self._chosen(scope).steps)

    def path(self, scope: dict) -> tuple[list[str], set[str], set[str]]:
        """The steps this opening walks, the confirm set, and the action set.

        `scope.goal` is either a step on the chosen route (the line is cut there)
        or the route id itself (the whole line is used).
        """
        goal = scope.get("goal")
        chosen = self._chosen(scope)
        stoppable = [s.id for s in self.slots if s.stoppable]
        valid_goals = list(dict.fromkeys([chosen.id, *[sid for sid in chosen.steps if not stoppable or sid in stoppable]]))
        if not goal:
            raise Conflict(f"缺少终点 goal（请填路线或步骤 ID，留空默认完整路线；可选值：{', '.join(valid_goals)}）")
        if goal == chosen.id:
            steps = list(chosen.steps)
        elif goal in chosen.steps and (not stoppable or self.slot(goal).stoppable):
            steps = list(chosen.steps[: chosen.steps.index(goal) + 1])
        else:
            raise Conflict(f"所选终点 goal=「{goal}」无效（请填路线或步骤 ID，留空默认完整路线；可选值：{', '.join(valid_goals)}）")
        confirm = set(chosen.confirm).intersection(steps)
        actions = self.action_ids().intersection(steps)
        return steps, confirm, set(actions)

    def template(self) -> dict:
        data = {
            "kind": self.kind,
            "title": self.title,
            **self.metadata(),
            "goals": dict(self.goals),
            "labels": self.labels(),
            "descriptions": self.descriptions(),
            "routes": {item.id: list(item.steps) for item in self.routes},
            "route_labels": dict(self.route_labels) or {item.id: item.label for item in self.routes},
            "slots": [
                {
                    "id": item.id,
                    "label": item.label,
                    "description": item.description,
                    "kind": item.kind,
                    "tool": item.tool,
                    "optional": item.optional, "stoppable": item.stoppable,
                    "expected_files": list(item.expected_files),
                    **({"handler": item.handler} if item.handler else {}),
                    **({"capabilities": [
                        {
                            "handler": c.name,
                            "kind": c.kind,
                            **({"connector_tool": c.connector_tool} if c.connector_tool else {}),
                            **({"title": c.title} if c.title else {}),
                        }
                        for c in item.capabilities
                    ]} if item.capabilities else {}),
                    **({"skill": item.skill} if item.skill else {}),
                    **({"prompt": item.prompt} if item.prompt else {}),
                    **({"sub_kind": item.sub_kind, "sub_route": item.sub_route,
                        "sub_scope_map": dict(item.sub_scope_map)} if item.kind == "sub_order" else {}),
                }
                for item in self.slots
            ],
        }
        if self.version is not None:
            data["version"] = self.version
        return data


def content(doc: dict, step: str):
    return (doc["slots"].get(step) or {}).get("data")
