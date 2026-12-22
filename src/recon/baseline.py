"""Phần không dùng mô hình: luật phân loại case, và luật so tên để làm đối thủ của agent."""

import re
from collections import Counter
from dataclasses import dataclass

from .match import Case, Result
from .models import (
    DUPLICATE,
    FEE_MISMATCH,
    MISSING_RECORD,
    REFUND_UNRECORDED,
    TIMING,
    UNKNOWN,
    WRONG_REF,
    bank_name,
    contract_fee,
)

# Có những chữ này thì tên trong nội dung có thể là của người chuyển hộ.
FOR_SOMEONE = re.compile(r"\b(HO|GIUP|DUM|THAY|CHO|NHO|NHA|VO|CHONG|ME|BO)\b")
SURNAMES = set("NGUYEN TRAN LE PHAM HOANG HUYNH PHAN VU VO DANG BUI DO HO NGO DUONG LY".split())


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


def signed_by(customer: str, memo: str) -> bool:
    """Memo ghi đủ họ tên khách và không có dấu hiệu trả hộ."""
    name, text = bank_name(customer), bank_name(memo)
    return name in text and not FOR_SOMEONE.search(text.replace(name, ""))


def classify(case: Case, result: Result) -> Prediction:
    payments = case.rows("payment")
    if case.order is None or not payments:
        return Prediction(case.ref, MISSING_RECORD)
    if len(payments) > 1:
        return Prediction(case.ref, DUPLICATE)
    if case.rows("refund") and case.order.status == "paid":
        return Prediction(case.ref, REFUND_UNRECORDED)
    if case.due:
        lines = result.by_money.get(case.due, [])
        similar = [
            b
            for b in lines
            if looks_like(case.ref, b.memo) or signed_by(case.order.customer, b.memo)
        ]
        if len(similar) == 1:
            return Prediction(case.ref, WRONG_REF, similar[0].line_id)
        # Có tiền đúng số, đúng ngày nhưng không rõ của ai: luật không được đoán.
        return Prediction(case.ref, UNKNOWN if lines else MISSING_RECORD)
    if not case.bank:
        return Prediction(case.ref, TIMING)
    if payments[0].fee != contract_fee(payments[0].gross):
        return Prediction(case.ref, FEE_MISMATCH)
    return Prediction(case.ref, UNKNOWN)


def by_rules(result: Result) -> list[Prediction]:
    found = [classify(case, result) for case in result.cases]
    claims = Counter(p.bank_id for p in found if p.bank_id)
    # Hai đơn cùng nhận một dòng tiền thì không đơn nào được nhận.
    return [Prediction(p.ref, UNKNOWN) if claims[p.bank_id] > 1 else p for p in found]


def by_names(result: Result) -> list[Prediction]:
    """Đối thủ của agent: chạy luật, rồi tìm tên gọi trong nội dung và bỏ dòng có họ khác."""
    found = {p.ref: p for p in by_rules(result)}
    taken = {p.bank_id for p in found.values()}
    for case in result.cases:
        if found[case.ref].label != UNKNOWN or not case.due:
            continue
        ho, *_, given = bank_name(case.order.customer).split()
        ours = []
        for line in result.by_money[case.due]:
            memo = re.sub(
                r"\b(CK|CHUYEN) HO\b", "", bank_name(line.memo)
            )  # chuyển hộ, không phải họ Hồ
            words = set(re.findall(r"[A-Z]+", memo))
            if line.line_id not in taken and given in words and not words & SURNAMES - {ho}:
                ours.append(line.line_id)
        label = WRONG_REF if len(ours) == 1 else UNKNOWN if ours else MISSING_RECORD
        found[case.ref] = Prediction(case.ref, label, ours[0] if len(ours) == 1 else "")
    return list(found.values())
