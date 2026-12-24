# MIT-licensed project file (not derived from DeepTutor sources).
"""Transitional accounting and server-budget adapters, until one access entry owns billing."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import math
from pathlib import Path
import time
from typing import Protocol

from deeptutor.services.ocr_incremental.spend import SpendLedger

from .interface import BillingReceipt, OcrError, OcrFailure


class BudgetCheck(Protocol):
    def check(self, billing_context: str) -> None: ...


@dataclass(frozen=True)
class ServerBudget:
    max_usd: float
    max_usd_worst: float

    def check(self, billing_context: str) -> None:
        if not billing_context:
            raise OcrError(OcrFailure("access_denied", "OCR access is unavailable.", False))
        if not all(math.isfinite(v) and v > 0 for v in (self.max_usd, self.max_usd_worst)):
            raise OcrError(OcrFailure("quota_exceeded", "OCR server budget exceeded.", True))


class Accounting(Protocol):
    ledger: SpendLedger

    def begin(self, entry_id: str, pages: int) -> None: ...

    def finish(
        self, entry_id: str, *, status: str, amount: float | None, job_id: str | None
    ) -> BillingReceipt: ...


class LedgerAccounting:
    def __init__(self, path: Path) -> None:
        class Clock:
            now = staticmethod(time.time)

        self.ledger = SpendLedger(path, clock=Clock())

    def begin(self, entry_id: str, pages: int) -> None:
        # Upsert preserves a single accounting intent through retries and process recovery.
        self.ledger.upsert(entry_id, {"pages": pages, "status": "pending"})

    def finish(
        self, entry_id: str, *, status: str, amount: float | None, job_id: str | None
    ) -> BillingReceipt:
        settled = amount is not None and math.isfinite(amount) and amount >= 0
        self.ledger.upsert(
            entry_id,
            {
                "status": status,
                "actual_usd": amount if settled else None,
                "job_id": job_id,
                "needs_reconcile": not settled,
            },
        )
        return BillingReceipt(
            "settled" if settled else "pending",
            (entry_id,),
            Decimal(str(amount)) if settled else None,
            "USD" if settled else None,
        )
