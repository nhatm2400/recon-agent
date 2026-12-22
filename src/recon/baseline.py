"""Phần không dùng mô hình: luật phân loại case, và luật so tên để làm đối thủ của agent."""

import re
from collections import Counter
from dataclasses import dataclass
from datetime import date

from .match import Case, Result, makes_sense, wrong_fees
from .models import (
    AMOUNT_MISMATCH,
    BATCH_MISMATCH,
    DUPLICATE,
    FEE_MISMATCH,
    MISSING_RECORD,
    REFUND_MISSING,
    REFUND_UNRECORDED,
    TIMING,
    UNKNOWN,
    WRONG_REF,
    bank_name,
    label_of,
)

# Có những chữ này thì tên trong nội dung có thể là của người chuyển hộ.
FOR_SOMEONE = re.compile(r"\b(HO|GIUP|DUM|THAY|CHO|NHO|NHA|VO|CHONG|ME|BO)\b")
SURNAMES = set("NGUYEN TRAN LE PHAM HOANG HUYNH PHAN VU VO DANG BUI DO HO NGO DUONG LY".split())


@dataclass(frozen=True)
class Prediction:
    ref: str
    label: str
    bank_id: str = ""  # với wrong_ref: dòng sao kê được cho là của đơn này


def split_memo(memo: str) -> tuple[str, str]:
    """Tách phần người gửi tự viết và tên chủ tài khoản do ngân hàng tự thêm (rỗng nếu không có)."""
    memo = re.sub(r" - Ma GD ACSP/ \d+$", "", memo)
    if found := re.match(r"(?:MBVCB\.\d+\.\d+\.)?(.*)\.CT tu \d+ (.+?) toi ", memo):
        return found[1], found[2]
    return memo, ""


def signed_by(customer: str, memo: str) -> bool:
    """Người gửi ghi đủ họ tên khách và không có dấu hiệu trả hộ."""
    name, text = bank_name(customer), bank_name(split_memo(memo)[0])
    return bool(name) and name in text and not FOR_SOMEONE.search(text.replace(name, ""))


def absent(case: Case, cutoff: date) -> str:
    """Kết luận khi không khoản nào là của case này: thiếu tiền, hay sau ngày chốt mới đến hạn."""
    last = case.settlement[0].payout if case.is_batch else case.order.pay_days[-1]
    return TIMING if last > cutoff else MISSING_RECORD


def money_kinds(case: Case) -> set[str]:
    """Các lỗi thấy được từ số tiền của một đơn mà khách đã trả ít nhất một lần."""
    order, kept, returned = case.order, case.paid, case.refunded
    for amount in case.refunded:
        if len(kept) > 1 and amount in kept:  # khoản trả thừa đã hoàn thì coi như xong
            kept.remove(amount)
            returned.remove(amount)
    kinds = {FEE_MISMATCH} if wrong_fees(case) else set()
    if len(kept) > 1 and sum(kept) > order.amount:
        kinds.add(DUPLICATE)
    elif sum(kept) != order.amount:
        kinds.add(AMOUNT_MISMATCH)
    if order.status == "paid" and returned:
        kinds.add(REFUND_UNRECORDED)
    if order.status == "refunded" and sum(returned) < sum(kept):
        kinds.add(REFUND_MISSING)
    return kinds


def find_payment(case: Case, result: Result) -> Prediction:
    """Khách ghi hỏng mã đơn: chỉ nhận khi mã gần đúng, hoặc nội dung ghi đủ họ tên khách."""
    order, lines = case.order, result.near(case)
    similar = result.misspelt.get(case.ref, ())
    found = [b for b in similar if b.booked in order.pay_days and b.amount > 0]
    found = found or [b for b in lines if signed_by(order.customer, b.memo)]
    if len(found) == 1:
        kinds = {WRONG_REF} if found[0].amount == order.amount else {WRONG_REF, AMOUNT_MISMATCH}
        return Prediction(case.ref, label_of(kinds), found[0].line_id)
    # Có tiền đúng số, đúng ngày nhưng không rõ của ai: luật không được đoán.
    return Prediction(case.ref, UNKNOWN if lines or found else absent(case, result.cutoff))


def classify(case: Case, result: Result) -> Prediction:
    if not makes_sense(case):
        return Prediction(case.ref, UNKNOWN)
    if case.unpaid:
        return find_payment(case, result)
    if case.is_batch and case.bank:
        return Prediction(case.ref, BATCH_MISMATCH)
    if case.is_batch:  # nội dung không ghi mã lô thì chỉ nhận khoản đúng ngày, đúng từng đồng
        lines = result.near(case)
        if len(lines) == 1:
            return Prediction(case.ref, WRONG_REF, lines[0].line_id)
        return Prediction(case.ref, UNKNOWN if lines else absent(case, result.cutoff))
    if case.order is None or not case.paid:
        return Prediction(case.ref, MISSING_RECORD)
    return Prediction(case.ref, label_of(money_kinds(case)) or UNKNOWN)


def by_rules(result: Result) -> list[Prediction]:
    found = [classify(case, result) for case in result.cases]
    claims = Counter(p.bank_id for p in found if p.bank_id)
    for i, (case, p) in enumerate(zip(result.cases, found, strict=True)):
        if claims[p.bank_id] > 1:  # hai đơn cùng nhận một dòng tiền thì không đơn nào được nhận
            found[i] = Prediction(p.ref, UNKNOWN)
        elif p.label == UNKNOWN and case.unpaid:
            if all(claims[b.line_id] == 1 for b in result.near(case)):  # khoản nào cũng đã có chủ
                found[i] = Prediction(p.ref, absent(case, result.cutoff))
    return found


def by_names(result: Result) -> list[Prediction]:
    """Đối thủ của agent: chạy luật, rồi tìm tên gọi trong nội dung và bỏ dòng có họ khác."""
    found = {p.ref: p for p in by_rules(result)}
    taken = {p.bank_id for p in found.values()}
    for case in result.cases:
        name = bank_name(case.order.customer) if case.unpaid else ""
        if found[case.ref].label != UNKNOWN or not name.strip():
            continue
        ho, given = name.split()[0], name.split()[-1]
        ours = []
        for line in result.near(case):
            text, holder = split_memo(line.memo)
            text = re.sub(r"\b(CK|CHUYEN) HO\b", "", bank_name(text))  # chuyển hộ, không phải họ Hồ
            words = set(re.findall(r"[A-Z]+", text))
            named = given in words and not words & SURNAMES - {ho}
            if line.line_id not in taken and (named or bank_name(holder) == name):
                ours.append(line.line_id)
        nobody = absent(case, result.cutoff)
        label = WRONG_REF if len(ours) == 1 else UNKNOWN if ours else nobody
        found[case.ref] = Prediction(case.ref, label, ours[0] if len(ours) == 1 else "")
    return list(found.values())
