"""Khớp bằng luật cố định. Chỉ khớp khi mọi con số đều đúng; nghi ngờ thì để lại thành case."""

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from functools import cached_property

from .models import CUTOFF, BankLine, Order, Settlement, contract_fee

REF = re.compile(r"\bDH[A-Z0-9]{8}\b")


@dataclass
class Case:
    """Mọi bản ghi mang cùng một mã đơn."""

    ref: str
    order: Order | None = None
    settlement: list[Settlement] = field(default_factory=list)
    bank: list[BankLine] = field(default_factory=list)

    def rows(self, type_: str) -> list[Settlement]:
        return [s for s in self.settlement if s.type == type_]

    @property
    def due(self) -> tuple[date, int] | None:
        """Ngày và số tiền cổng báo đã chuyển mà sao kê chưa thấy; None nếu không phải kiểu này."""
        payments = self.rows("payment")
        if self.order is None or len(payments) != 1 or self.bank or payments[0].payout > CUTOFF:
            return None
        return payments[0].payout, payments[0].net


@dataclass
class Result:
    matched: list[Case]
    cases: list[Case]  # cần xem xét
    unlinked: list[BankLine]  # dòng sao kê không gắn được với đơn nào

    @cached_property
    def by_money(self) -> dict[tuple[date, int], list[BankLine]]:
        found = defaultdict(list)
        for line in self.unlinked:
            found[line.booked, line.amount].append(line)
        return found


def is_clean(case: Case) -> bool:
    order, payments, refunds = case.order, case.rows("payment"), case.rows("refund")
    if order is None or len(payments) != 1:
        return False
    pay = payments[0]
    if (pay.gross, pay.fee, pay.net) != (
        order.amount,
        contract_fee(order.amount),
        order.amount - contract_fee(order.amount),
    ):
        return False
    expected = [(pay.payout, pay.net)]
    if order.status == "refunded":
        if len(refunds) != 1:
            return False
        back = refunds[0]
        if (back.gross, back.fee, back.net) != (-order.amount, 0, -order.amount):
            return False
        expected.append((back.payout, back.net))
    elif refunds:
        return False
    return sorted(expected) == sorted((b.booked, b.amount) for b in case.bank)


def reconcile(orders: list[Order], settlement: list[Settlement], bank: list[BankLine]) -> Result:
    groups: dict[str, Case] = {}
    for order in orders:
        groups[order.ref] = Case(order.ref, order)
    for row in settlement:
        groups.setdefault(row.ref, Case(row.ref)).settlement.append(row)

    unlinked = []
    for line in bank:
        refs = set(REF.findall(line.memo)) & groups.keys()
        if len(refs) == 1:
            groups[refs.pop()].bank.append(line)
        else:
            unlinked.append(line)

    split = defaultdict(list)
    for case in groups.values():
        split[is_clean(case)].append(case)
    return Result(split[True], split[False], unlinked)
