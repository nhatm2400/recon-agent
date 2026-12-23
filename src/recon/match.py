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

from .models import TRANSFER, BankLine, Carried, Order, PastOrder, Settlement, bank_name

RUN = re.compile(r"[\w/-]+")  # mã có thể có gạch nối, như "DH-001" hay "HD/11/001"
LONG = 8  # mã ngắn hơn thì sai một ký tự là thành mã khác, không được đoán
SPACED = 5  # mã có dấu, ngắn hơn thì phải viết liền: "A-1" không phải "A 1" trong "size A 1 cai"
LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"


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
    def past(self) -> bool:
        """Đơn đã xét ở kỳ trước."""
        return isinstance(self.order, PastOrder)

    @property
    def received(self) -> int:
        """Tiền đã thu ở các kỳ trước."""
        return self.order.received if self.past else 0

    @property
    def paid_now(self) -> list[int]:
        """Các lần khách trả tiền trong kỳ này, theo cổng hoặc theo ngân hàng."""
        if self.by_transfer:
            return [b.amount for b in self.bank if b.amount > 0]
        return [s.gross for s in self.settlement if s.type == "payment"]

    @property
    def paid(self) -> list[int]:
        """Mọi lần khách trả tiền, các kỳ trước tính là một lần."""
        return [self.received, *self.paid_now] if self.received else self.paid_now

    @property
    def refunded(self) -> list[int]:
        if self.by_transfer:
            return [-b.amount for b in self.bank if b.amount < 0]
        return [-s.gross for s in self.settlement if s.type == "refund"]

    @property
    def unpaid(self) -> bool:
        """Đơn ghi khách đã chuyển khoản mà không dòng sao kê nào mang mã đơn."""
        return self.by_transfer and self.untouched

    @property
    def unsettled(self) -> bool:
        """Đơn ghi khách đã trả qua cổng mà file quyết toán không có giao dịch nào của đơn."""
        return not self.by_transfer and self.untouched

    @property
    def untouched(self) -> bool:
        paid = self.order is not None and self.order.status == "paid" and not self.past
        return paid and not (self.bank or self.settlement or self.shared)


@dataclass
class Result:
    matched: list[Case]
    cases: list[Case]  # cần xem xét
    unlinked: list[BankLine]  # dòng sao kê không ghi mã đơn hay mã lô nào
    bank: list[BankLine]  # cả sao kê
    cutoff: date  # sao kê có đến hết ngày này
    carried: Carried
    known: dict[str, Case]  # mọi đơn và lô tiền, theo mã đã viết liền

    @cached_property
    def total(self) -> int:
        return sum(line.amount for line in self.bank)

    @cached_property
    def paid_until(self) -> dict[str, date]:
        """Ngày của giao dịch cuối cùng mà file quyết toán của từng cổng có."""
        rows = (s for case in self.known.values() if case.is_batch for s in case.settlement)
        last: dict[str, date] = {}
        for row in rows:
            if row.type == "payment":
                last[row.channel] = max(row.paid, last.get(row.channel, row.paid))
        return last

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
        """Các khoản chưa rõ của ai, đúng số tiền và về đúng những ngày mà case này chờ tiền."""
        if case.unpaid:
            keys = [(day, case.order.amount) for day in case.order.pay_days]
        elif case.is_batch and not case.bank:
            keys = [(case.settlement[0].payout, sum(s.net for s in case.settlement))]
        else:
            return []
        return [line for key in keys for line in self.by_money.get(key, ())]

    def similar(self, case: Case) -> list[BankLine]:
        """Các khoản về đúng những ngày đó và ghi mã gần giống mã đơn, số tiền có thể khác."""
        found = self.misspelt.get(case.ref, ())
        return [b for b in found if b.booked in case.order.pay_days and b.amount > 0]

    def possible(self, case: Case) -> list[BankLine]:
        return list(dict.fromkeys([*self.near(case), *self.similar(case)]))

    @cached_property
    def misspelt(self) -> dict[str, list[BankLine]]:
        """Đơn đang chờ tiền, và các dòng ghi mã của nó nhưng chèn dấu hoặc sai một ký tự."""
        waiting = {squeeze(case.ref): case.ref for case in self.cases if case.unpaid}
        waiting = {code: ref for code, ref in waiting.items() if len(code) >= LONG}
        forms = {form for code in waiting for form in one_off(code)}
        shapes = {(len(code), code[0], code[1]) for code in waiting}
        found = defaultdict(list)
        for line in self.unlinked:
            text = split_memo(line.memo)[0]
            likely = (c for c in codes(text, shapes) if not forms.isdisjoint(one_off(c)))
            for code in {self.closest(c) for c in likely} & waiting.keys():
                found[waiting[code]].append(line)
        return found

    def closest(self, code: str) -> str:
        """Mã duy nhất chỉ khác mã này tối đa một ký tự; rỗng nếu có nhiều mã như vậy.

        Mã đánh số liên tiếp thì sai một ký tự là trùng với đơn khác, nên không đoán được.
        """
        if code in self.known:
            return code
        forms = (code[:i] + letter + code[i + 1 :] for i in range(len(code)) for letter in LETTERS)
        found = {form for form in forms if form in self.known}
        return found.pop() if len(found) == 1 else ""


def split_memo(memo: str) -> tuple[str, str]:
    """Tách phần người gửi tự viết và tên chủ tài khoản do ngân hàng tự thêm (rỗng nếu không có)."""
    memo = re.sub(r" - Ma GD ACSP/ \d+$", "", memo)
    if found := re.match(r"(?:MBVCB\.\d+\.\d+\.)?(.*)\.CT tu \d+ (.+?) toi ", memo):
        return found[1], found[2]
    return memo, ""


def one_off(code: str) -> list[str]:
    """Hai mã khác nhau tối đa một ký tự thì có chung ít nhất một chuỗi trong danh sách này."""
    return [f"{code[:i]}?{code[i + 1 :]}" for i in range(len(code))]


def codes(memo: str, shapes: set[tuple[int, str, str]]) -> Iterator[str]:
    """Các đoạn có thể là mã đơn sau khi viết liền. Mỗi dạng mã gồm độ dài và hai chữ đầu."""
    text = squeeze(memo)
    for size, first, second in shapes:
        for i in range(len(text) - size + 1):
            if text[i] == first or text[i + 1] == second:
                yield text[i : i + size]


def squeeze(text: str) -> str:
    """Mã viết liền: "dh-001", "DH 001" và "DH001" là một."""
    if text.isascii() and text.isalnum() and text.isupper():
        return text
    return re.sub(r"[^A-Z0-9]", "", bank_name(text))


def mentions(memo: str, known: dict[str, Case], sizes: set[int], pieces: int) -> list[Case]:
    """Các đơn và lô tiền có ghi mã trong nội dung. Mã có dấu gồm nhiều nhất `pieces` khúc."""
    found = []
    for run in RUN.findall(memo):
        words = [run]
        if not run.isalnum():
            words = re.split("[/_-]", run)
            found.append(squeeze(run))
        found += [squeeze(word) for word in words if len(word) in sizes]
    if pieces > 1:  # "DH-2041" qua ngân hàng có thể thành "DH 2041"
        words = re.findall("[A-Z0-9]+", bank_name(memo))
        for i in range(len(words)):
            for size in range(2, pieces + 1):
                code = "".join(words[i : i + size])
                if len(code) >= SPACED and code in known and not known[code].ref.isalnum():
                    found.append(code)
    return [known[code] for code in dict.fromkeys(found) if code in known]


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
    return [s for s in rows if s.fee != s.agreed]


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
    orders, carried = carried.refresh(orders)
    known: dict[str, Case] = {}

    def case_of(ref: str, is_batch: bool) -> Case:
        if (code := squeeze(ref)) not in known:
            known[code] = Case(ref, is_batch=is_batch)
        if known[code].is_batch != is_batch:
            raise ValueError(f"{ref} vừa là mã đơn vừa là mã lô tiền")
        return known[code]

    for order in (*orders, *carried.orders, *carried.past):
        case = case_of(order.ref, False)
        if case.order:
            raise ValueError(f"có hai đơn cùng mã {order.ref}")
        case.order = order
    for order in carried.orders:
        case_of(order.ref, False).carried = True
    for row in settlement:
        if row.type != "fee":
            case_of(row.ref, False).settlement.append(row)
        case_of(row.batch_id, True).settlement.append(row)
    for row in carried.settlement:  # đã so với đơn ở kỳ trước, nay chỉ còn chờ tiền của cả lô
        case = case_of(row.batch_id, True)
        case.carried = True
        case.settlement.append(row)

    unlinked, sizes = [], set(map(len, known))
    dashed = (case.ref for case in known.values() if not case.ref.isalnum())
    pieces = max((len(re.findall(r"[^\W_]+", ref)) for ref in dashed), default=1)
    for line in bank:
        # Số tài khoản và số giao dịch ngân hàng thêm vào có thể trùng với một mã đơn toàn chữ số.
        named = mentions(split_memo(line.memo)[0], known, sizes, pieces)
        parts = shares(line, named)
        for case, part in zip(named, parts or [line] * len(named), strict=True):
            (case.bank if parts else case.shared).append(part)
        if not named:
            unlinked.append(line)

    split = defaultdict(list)
    for case in known.values():
        # Đơn cũ chỉ hiện lại khi kỳ này có tiền vào ra, hoặc khi còn nợ khách.
        if not case.past or case.settlement or case.bank or case.shared or case.order.owed:
            split[is_clean(case)].append(case)
    return Result(split[True], split[False], unlinked, bank, cutoff, carried, known)
