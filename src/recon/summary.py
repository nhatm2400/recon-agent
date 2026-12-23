"""Bảng giải trình: đi từ tổng đơn hàng, qua từng loại lệch, phải ra đúng tổng sao kê."""

from collections import Counter
from collections.abc import Mapping

from .ledger import Decision
from .match import Case
from .models import (
    FEE_MISMATCH,
    KINDS,
    OK,
    REFUND_UNRECORDED,
    UNKNOWN,
    WRONG_REF,
    BankLine,
    contract_fee,
)
from .proposals import Book


def agreed_fees(case: Case) -> int:
    rows = (s for s in case.settlement if s.type == "payment")
    return sum(contract_fee(s.gross, s.channel) for s in rows)


def gaps(case: Case, label: str, linked: int = 0) -> dict[str, int]:
    """Tiền về nhiều hơn (dương) hay ít hơn (âm) số phải có, tách theo từng lỗi của case.

    `linked` là khoản tiền người duyệt đã gắn thêm cho đơn này.
    """
    came = sum(b.amount for b in case.bank) + linked
    if case.is_batch:
        return {label: came - sum(s.net for s in case.settlement)}
    net, fees = sum(s.net for s in case.settlement), agreed_fees(case)
    due = case.order.amount if case.order and case.order.status == "paid" else 0
    known = {
        FEE_MISMATCH: fees - sum(s.fee for s in case.settlement),
        REFUND_UNRECORDED: -sum(case.refunded),
        WRONG_REF: 0,
    }
    kinds = label.split("+")
    found = {kind: known[kind] for kind in kinds if kind in known}
    # Phần còn lại thuộc về lỗi không tính riêng được; nhờ vậy tổng luôn đúng dù tách thế nào.
    rest = next((kind for kind in kinds if kind not in known), kinds[-1])
    found[rest] = found.get(rest, 0) + came + net + fees - due - sum(found.values())
    return found


class Summary:
    def __init__(self, book: Book):
        self.book = book
        cases = (*book.result.matched, *book.result.cases)
        orders = (c.order for c in cases if c.order and not c.carried)
        paid = [order.amount for order in orders if order.status == "paid"]
        self.orders, self.due = len(paid), sum(paid)
        self.fees = sum(agreed_fees(c) for c in cases if not c.is_batch)
        self.proposed = {p.ref: p for p in book.proposals()}
        # Dòng sao kê không gắn được với riêng đơn nào hay lô nào.
        shared = {b.line_id: b for c in book.result.cases for b in c.shared}
        self.loose = book.result.by_id | shared

    def unclaimed(self, decisions: Mapping[str, Decision]) -> list[BankLine]:
        """Tiền vào mà chưa đơn nào nhận, kể cả trong đề xuất đang chờ duyệt."""
        waiting = (p for ref, p in self.proposed.items() if ref not in decisions)
        taken = {choice.bank_id for choice in (*decisions.values(), *waiting)}
        found = [b for i, b in self.loose.items() if b.amount > 0 and i not in taken]
        return sorted(found, key=lambda b: (-b.amount, b.line_id))

    def report(self, decisions: Mapping[str, Decision]) -> dict:
        """Mỗi dòng gồm tên, số mục, số tiền có dấu. Đề xuất chưa duyệt thì chưa tính là đã gắn."""
        count, amount = Counter(), Counter()
        for ref, case in self.book.cases.items():
            done = decisions.get(ref)
            linked = self.loose[done.bank_id].amount if done and done.bank_id else 0
            for kind, gap in gaps(case, (done or self.proposed[ref]).label, linked).items():
                count[kind] += 1
                amount[kind] += gap
        taken = {d.bank_id for d in decisions.values()}
        loose = [b.amount for i, b in self.loose.items() if i not in taken]
        came, went = [a for a in loose if a > 0], [a for a in loose if a < 0]
        old = self.book.result.carried
        carried = len(old.orders) + len(old.batches)
        rows = [
            ("orders", self.orders, self.due),
            *([("carried", carried, old.amount)] if carried else []),
            ("fees", 0, -self.fees),
            *((kind, count[kind], amount[kind]) for kind in (*KINDS, UNKNOWN, OK) if count[kind]),
            ("came", len(came), sum(came)),
            ("went", len(went), sum(went)),
        ]
        total = sum(row[2] for row in rows)
        return {"rows": rows, "total": total, "statement": self.book.result.total}
