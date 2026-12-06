"""In-process registry of business packs. Packs are hot-pluggable; the engine is not.

A pack may be unversioned (the original handwritten style) or carry an integer
version. Several versions of the same kind can coexist so that already-opened
orders keep the pack they were opened with. `get(kind)` returns the current
pack used to open new orders.
"""

from pulla.work.errors import Missing
from pulla.work.pack import BusinessPack


class Registry:
    def __init__(self, packs=()):
        self._packs: dict[str, BusinessPack] = {}
        self._versions: dict[tuple[str, int], BusinessPack] = {}
        for pack in packs:
            self.register(pack)

    def register(self, pack: BusinessPack, *, as_current: bool = True):
        self._validate(pack)
        if pack.version is not None:
            key = (pack.kind, pack.version)
            if key in self._versions:
                raise ValueError(f"business pack already registered: {pack.kind}/{pack.version}")
            if pack.kind in self._packs and self._packs[pack.kind].version is None:
                raise ValueError(f"business pack already registered: {pack.kind}")
            self._versions[key] = pack
            if as_current:
                self._packs[pack.kind] = pack
            return self
        if pack.kind in self._packs:
            raise ValueError(f"business pack already registered: {pack.kind}")
        self._packs[pack.kind] = pack
        return self

    def drop_current(self, kind: str):
        """Stop opening new orders of this kind. Versioned packs remain for existing orders."""
        self._packs.pop(kind, None)

    def set_current(self, kind: str, version: int) -> BusinessPack:
        """Promote an already-registered versioned pack back to current."""
        pack = self.get(kind, version=version)
        self._packs[kind] = pack
        return pack

    def unregister(self, kind: str):
        """Completely remove a kind and all its registered versions (only when unused)."""
        self._packs.pop(kind, None)
        for key in [k for k in self._versions if k[0] == kind]:
            self._versions.pop(key, None)

    def _validate(self, pack: BusinessPack):
        ids = [item.id for item in pack.slots]
        if len(ids) != len(set(ids)):
            raise ValueError(f"duplicate slot id in pack {pack.kind}")
        known = set(ids)
        for route in pack.routes:
            unknown = [step for step in route.steps if step not in known]
            if unknown:
                raise ValueError(f"pack {pack.kind} route {route.id} refers to unknown slots {unknown}")
            if len(route.steps) != len(set(route.steps)):
                raise ValueError(f"pack {pack.kind} route {route.id} repeats a step")

    def get(self, kind: str, version: int | None = None) -> BusinessPack:
        if version is not None:
            try:
                return self._versions[(kind, version)]
            except KeyError as exc:
                raise Missing("没有这个工单模块版本") from exc
        try:
            return self._packs[kind]
        except KeyError as exc:
            raise Missing("没有这个工单模块") from exc

    def kinds(self) -> list[str]:
        return list(self._packs)

    def archived_kinds(self):
        return sorted(set(self._packs) | {kind for kind, _ in self._versions})

    def versions(self, kind: str) -> list[int]:
        return sorted(ver for registered, ver in self._versions if registered == kind)

    def __contains__(self, kind: str) -> bool:
        return kind in self._packs

    def __iter__(self):
        return iter(self._packs.values())
