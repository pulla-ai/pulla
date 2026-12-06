"""Named, already-registered processors that a declaration may bind by name.

A declaration never contains executable code. Capture and action slots only
store a handler name; this registry is how those names are resolved at load
time. The work-order engine then executes the bound objects; the harness
never receives them as tools.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from pulla.work.errors import Missing
from pulla.work.pack import ActionHandler, CaptureHandler


HandlerKind = Literal["capture", "action"]


@dataclass(frozen=True)
class HandlerSpec:
    name: str
    kind: HandlerKind
    description: str
    handler: object


@dataclass
class HandlerRegistry:
    """In-process catalogue of processors that may be sealed into a work order."""

    _specs: dict[str, HandlerSpec] = field(default_factory=dict)
    _hooks: dict[str, object] = field(default_factory=dict)
    _hook_descriptions: dict[str, str] = field(default_factory=dict)

    def register_capture(self, name: str, handler: CaptureHandler, *, description: str = ""):
        return self._add(name, "capture", handler, description)

    def register_action(self, name: str, handler: ActionHandler, *, description: str = ""):
        return self._add(name, "action", handler, description)

    def register_hook(self, name: str, hook, *, description: str = ""):
        if name in self._hooks:
            raise ValueError(f"hook already registered: {name}")
        self._hooks[name] = hook
        if description:
            self._hook_descriptions[name] = description
        return self

    def _add(self, name: str, kind: HandlerKind, handler, description: str):
        if name in self._specs:
            raise ValueError(f"handler already registered: {name}")
        self._specs[name] = HandlerSpec(name, kind, description, handler)
        return self

    def get(self, name: str) -> HandlerSpec:
        try:
            return self._specs[name]
        except KeyError as exc:
            raise Missing(f"没有名为「{name}」的已注册处理器") from exc

    def capture(self, name: str) -> CaptureHandler:
        spec = self.get(name)
        if spec.kind != "capture":
            raise Missing(f"「{name}」不是读回类处理器")
        return spec.handler  # type: ignore[return-value]

    def action(self, name: str) -> ActionHandler:
        spec = self.get(name)
        if spec.kind != "action":
            raise Missing(f"「{name}」不是动作类处理器")
        return spec.handler  # type: ignore[return-value]

    def hook(self, name: str):
        try:
            return self._hooks[name]
        except KeyError as exc:
            raise Missing(f"没有名为「{name}」的已注册钩子") from exc

    def __contains__(self, name: str) -> bool:
        return name in self._specs

    def names(self) -> list[str]:
        return list(self._specs)

    def catalogue(self) -> list[dict]:
        """Public directory for the template assistant. No callable objects."""
        return [
            {"name": spec.name, "kind": spec.kind, "description": spec.description}
            for spec in self._specs.values()
        ]
