"""Built-in minimal 1-lamp general delivery pack for ad-hoc enterprise archiving."""

from __future__ import annotations

from pathlib import Path

from pulla.work.declaration import load_pack_file
from pulla.work.pack import BusinessPack

DECLARATION_PATH = Path(__file__).with_name("general_delivery.pack.json")


def general_delivery_pack() -> BusinessPack:
    return load_pack_file(DECLARATION_PATH)
