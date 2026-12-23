"""Khớp bằng luật cố định. Chỉ khớp khi mọi con số đều đúng; nghi ngờ thì để lại thành case.

Có ba phép so: đơn trả qua cổng với file quyết toán, lô tiền cổng chuyển về với sao kê, và đơn
khách chuyển khoản thẳng với sao kê. Một đơn có thể được trả nhiều lần, một lần chuyển khoản cũng
có thể trả cho nhiều đơn.
"""

import re
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import date
from functools import cached_property

from .models import TRANSFER, BankLine, Carried, Order, Settlement, contract_fee

REF = re.compile(r"\b(?:DH|LO)[A-Z0-9]{8}\b")  # mã đơn hoặc mã lô


@dataclass(slots=True)
class Case:
    """Mọi bản ghi của một đơn, hoặc của một lô tiền cổng chuyển về."""

    ref: str
    order: Order | None = None
    settlement: list[Settlement] = field(default_factory=list)
    bank: list[BankLine] = field(default_factory=list)
    is_batch: bool = False
    shared: list[BankLine] = field(default_factory=list)  # ghi nhiều mã đơn mà tổng không khớp
    carried: bool = False  # còn chờ tiền từ kỳ trước

    @property
    def by_transfer(self) -> bool:
        return self.order is not None and self.order.channel == TRANSFER

    @property
    def paid(self) -> list[int]:
        """Các lần khách trả tiền, theo cổng hoặc theo ngân hàng."""
        if self.by_transfer:
            return [b.amount for b in self.bank if b.amount > 0]
        return [s.gross for s in self.settlement if s.type == "payment"]

    @property
    def refunded(self) -> list[int]:
        if self.by_transfer:
            return [-b.amount for b in self.bank if b.amount < 0]
        return [-s.gross for s in self.settlement if s.type == "refund"]

    @property
    def unpaid(self) -> bool:
        """Đơn ghi khách đã chuyển khoản mà không dòng sao kê nào mang mã đơn."""
        waiting = self.by_transfer and self.order.status == "paid"
        return waiting and not (self.bank or self.settlement or self.shared)


@dataclass
class Result:
    matched: list[Case]
    cases: list[Case]  # cần xem xét
    unlinked: list[BankLine]  # dòng sao kê không ghi mã đơn hay mã lô nào
    total: int  # tổng mọi dòng sao kê
    cutoff: date  # sao kê có đến hết ngày này
    carried: Carried

    @cached_property
    def by_id(self) -> dict[str, BankLine]:
        return {line.line_id: line for line in self.unlinked}

    @cached_property
    def by_money(self) -> dict[tuple[date, int], list[BankLine]]:
        found = defaultdict(list)
        for line in self.unlinked:
            found[line.booked, line.amount].append(line)
        return found

    def near(self, case: Case) -> list[BankLine]:
        """Các khoản chưa rõ của ai, đúng số tiền và về đúng những ngày khách này có thể trả."""
        if not case.unpaid:
            return []
        keys = ((day, case.order.amount) for day in case.order.pay_days)
        return [line for key in keys for line in self.by_money.get(key, ())]

    @cached_property
    def misspelt(self) -> dict[str, list[BankLine]]:
        """Đơn đang chờ tiền, và các dòng ghi mã của nó nhưng chèn dấu hoặc sai một ký tự."""
        waiting = defaultdict(set)
        for case in self.cases:
            if case.unpaid:
                for form in one_off(case.ref):
                    waiting[form].add(case.ref)
        found = defaultdict(list)
        for line in self.unlinked:
            forms = {form for code in codes(line.memo) for form in one_off(code)}
            for ref in {ref for form in forms & waiting.keys() for ref in waiting[form]}:
                found[ref].append(line)
        return found


def one_off(code: str) -> list[str]:
    """Hai mã khác nhau tối đa một ký tự thì có chung ít nhất một chuỗi trong danh sách này."""
    return [f"{code[:i]}?{code[i + 1 :]}" for i in range(len(code))]


def codes(memo: str) -> Iterator[str]:
    """Các đoạn có thể là mã đơn, sau khi bỏ dấu cách và dấu câu."""
    text = re.sub(r"[^A-Z0-9]", "", memo.upper())
    for i in range(len(text) - 9):
        if text[i] == "D" or text[i + 1] == "H":
            yield text[i : i + 10]


def makes_sense(case: Case) -> bool:
    """Các bản ghi có hợp với nhau không. Nếu không thì luật không được kết luận gì."""
    if case.shared:
        return False
    if case.is_batch:
        return len({s.payout for s in case.settlement}) == 1
    if case.by_transfer:
        days = case.order.pay_days
        return not case.settlement and all(b.booked in days for b in case.bank if b.amount > 0)
    return not case.bank and all(
        s.net == s.gross - s.fee and (s.gross > 0 if s.type == "payment" else s.gross < 0 == s.fee)
        for s in case.settlement
    )


def wrong_fees(case: Case) -> list[Settlement]:
    rows = (s for s in case.settlement if s.type == "payment")
    return [s for s in rows if s.fee != contract_fee(s.gross, s.channel)]


def is_clean(case: Case) -> bool:
    if not makes_sense(case):
        return False
    if case.is_batch:
        due = [(case.settlement[0].payout, sum(s.net for s in case.settlement))]
        return [(b.booked, b.amount) for b in case.bank] == due
    if case.order is None or not case.paid or wrong_fees(case):
        return False
    kept = case.order.amount if case.order.status == "paid" else 0
    return sum(case.paid) - sum(case.refunded) == kept


def shares(line: BankLine, cases: list[Case]) -> list[BankLine]:
    """Phần tiền của từng đơn trong một lần chuyển khoản ghi nhiều mã; rỗng nếu tổng không khớp."""
    if len(cases) == 1:
        return [line]
    if not all(case.by_transfer for case in cases):
        return []
    parts = [replace(line, amount=case.order.amount) for case in cases]
    return parts if sum(part.amount for part in parts) == line.amount else []


def reconcile(
    orders: list[Order],
    settlement: list[Settlement],
    bank: list[BankLine],
    cutoff: date,
    carried: Carried,
) -> Result:
    groups = {order.ref: Case(order.ref, order) for order in orders}
    groups |= {order.ref: Case(order.ref, order, carried=True) for order in carried.orders}
    for row in settlement:
        for ref, is_batch in ((row.ref, False), (row.batch_id, True)):
            if ref not in groups:
                groups[ref] = Case(ref, is_batch=is_batch)
            groups[ref].settlement.append(row)
    for row in carried.settlement:  # đã so với đơn ở kỳ trước, nay chỉ còn chờ tiền của cả lô
        if row.batch_id not in groups:
            groups[row.batch_id] = Case(row.batch_id, is_batch=True)
        groups[row.batch_id].carried = True
        groups[row.batch_id].settlement.append(row)

    unlinked = []
    for line in bank:
        named = [groups[ref] for ref in dict.fromkeys(REF.findall(line.memo)) if ref in groups]
        parts = shares(line, named)
        for case, part in zip(named, parts or [line] * len(named), strict=True):
            (case.bank if parts else case.shared).append(part)
        if not named:
            unlinked.append(line)

    split = defaultdict(list)
    for case in groups.values():
        split[is_clean(case)].append(case)
    total = sum(line.amount for line in bank)
    return Result(split[True], split[False], unlinked, total, cutoff, carried)
