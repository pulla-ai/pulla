"""Built-in high-value 5-step starter packs (Finance Reconciliation & Contract Review)."""

from __future__ import annotations

import json
from pathlib import Path

from pulla.packs.starters.handlers import StarterLedger, starter_handlers
from pulla.work.declaration import load_pack_file
from pulla.work.handlers import HandlerRegistry
from pulla.work.pack import BusinessPack

FINANCE_DECLARATION_PATH = Path(__file__).with_name("finance_reconciliation.pack.json")
CONTRACT_DECLARATION_PATH = Path(__file__).with_name("contract_review.pack.json")
STARTER_DECLARATION_PATHS = (FINANCE_DECLARATION_PATH, CONTRACT_DECLARATION_PATH)


def finance_reconciliation_pack(handlers: HandlerRegistry | None = None) -> BusinessPack:
    return load_pack_file(FINANCE_DECLARATION_PATH, handlers=handlers or starter_handlers())


def contract_review_pack(handlers: HandlerRegistry | None = None) -> BusinessPack:
    return load_pack_file(CONTRACT_DECLARATION_PATH, handlers=handlers or starter_handlers())


def starter_packs(handlers: HandlerRegistry | None = None) -> list[BusinessPack]:
    reg = handlers or starter_handlers()
    return [finance_reconciliation_pack(reg), contract_review_pack(reg)]


def starter_declarations() -> list[dict]:
    return [json.loads(path.read_text(encoding="utf-8")) for path in STARTER_DECLARATION_PATHS]


__all__ = [
    "CONTRACT_DECLARATION_PATH",
    "FINANCE_DECLARATION_PATH",
    "STARTER_DECLARATION_PATHS",
    "StarterLedger",
    "contract_review_pack",
    "finance_reconciliation_pack",
    "starter_declarations",
    "starter_handlers",
    "starter_packs",
]
