"""Mốc "chỉ luật": phân loại case bằng if/else. Agent ở bước 2 phải làm tốt hơn mốc này."""

import re
from dataclasses import dataclass
from datetime import date

from .match import Case, Result
from .models import (
    CUTOFF,
    DUPLICATE,
    FEE_MISMATCH,
    MISSING_RECORD,
    REFUND_UNRECORDED,
    TIMING,
    UNKNOWN,
    WRONG_REF,
    BankLine,
    bank_name,
    contract_fee,
)


@dataclass(frozen=True)
class Prediction:
    ref: str
    label: str
    bank_id: str = ""  # với wrong_ref: dòng sao kê được cho là của đơn này


def looks_like(ref: str, memo: str) -> bool:
    """Memo chứa mã đơn nhưng bị chèn dấu cách, dấu chấm hoặc sai tối đa một ký tự."""
    text = re.sub(r"[^A-Z0-9]", "", memo.upper())
    windows = (text[i : i + len(ref)] for i in range(len(text) - len(ref) + 1))
    return any(sum(a != b for a, b in zip(ref, w, strict=True)) <= 1 for w in windows)


def classify(case: Case, unlinked: list[BankLine], cutoff: date = CUTOFF) -> Prediction:
    payments, refunds = case.rows("payment"), case.rows("refund")
    if case.order is None or not payments:
        return Prediction(case.ref, MISSING_RECORD)
    if len(payments) > 1:
        return Prediction(case.ref, DUPLICATE)
    if refunds and case.order.status == "paid":
        return Prediction(case.ref, REFUND_UNRECORDED)
    pay = payments[0]
    if not case.bank:
        if pay.payout > cutoff:
            return Prediction(case.ref, TIMING)
        same_money = [b for b in unlinked if (b.booked, b.amount) == (pay.payout, pay.net)]
        name = bank_name(case.order.customer)
        similar = [b for b in same_money if looks_like(case.ref, b.memo) or name in b.memo.upper()]
        if len(similar) == 1:
            return Prediction(case.ref, WRONG_REF, similar[0].line_id)
        # Có tiền đúng số, đúng ngày nhưng không rõ của ai: luật không được đoán.
        return Prediction(case.ref, UNKNOWN if same_money else MISSING_RECORD)
    if pay.fee != contract_fee(pay.gross):
        return Prediction(case.ref, FEE_MISMATCH)
    return Prediction(case.ref, UNKNOWN)


def by_rules(result: Result) -> list[Prediction]:
    return [classify(case, result.unlinked) for case in result.cases]
