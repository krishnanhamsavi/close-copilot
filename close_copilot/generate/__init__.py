"""Synthetic data generators. One module per dataset, each with build() and export()."""
from __future__ import annotations

from importlib import import_module

from close_copilot.config import settings


def run(dataset: str, difficulty: str = "standard") -> dict:
    mod = import_module(f"close_copilot.generate.{dataset}")
    seed = settings()["generate"]["seeds"][dataset]
    book = mod.build(seed, difficulty)
    mod.export(book)
    planted = sum(1 for i in book.issues if i["expected_outcome"] == "exception")
    return dict(dataset=dataset, difficulty=difficulty, bank_lines=len(book.bank), subledger_lines=len(book.ledger),
                gl_lines=len(book.gl), issues=len(book.issues), planted_exceptions=planted,
                planted_rate=round(planted / max(1, len(book.bank)), 4))
