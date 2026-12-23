"""Sinh dữ liệu giả có đáp án. Cùng seed thì cùng kết quả."""

import csv
import random
from calendar import monthrange
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

from .baseline import by_rules
from .match import Result, reconcile
from .memos import Memo, by_bank, with_ref, write
from .models import (
    AMOUNT_MISMATCH,
    BATCH_MISMATCH,
    DUPLICATE,
    FEE_MISMATCH,
    KEEP_DAYS,
    MISSING_RECORD,
    OK,
    REFUND_MISSING,
    REFUND_UNRECORDED,
    TIMING,
    TRANSFER,
    UNKNOWN,
    WRONG_REF,
    BankLine,
    Carried,
    Order,
    PastOrder,
    Settlement,
    Truth,
    bank_name,
    label_of,
    payout_day,
    write_csv,
)

START = date(2026, 11, 1)  # ngày đầu của kỳ đầu tiên, mỗi kỳ là một tháng
# Bỏ I, O, 0, 1 để mã dễ đọc.
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
# Giá lặp lại nhiều như ngoài đời, nên khớp chỉ theo số tiền sẽ sai.
PRICES = (20_000, 50_000, 99_000, 100_000, 199_000, 200_000, 299_000, 500_000, 1_000_000, 2_000_000)
# Kèm tỉ lệ gần đúng: họ Nguyễn chiếm hơn một phần ba.
HO = {"Nguyễn": 38, "Trần": 12, "Lê": 10, "Phạm": 7, "Hoàng": 5, "Vũ": 5, "Đỗ": 3, "Hồ": 3, "Võ": 3}
DEM = ("Văn", "Thị", "Minh", "Ngọc", "Quốc", "Thanh", "Gia", "Hữu")
TEN = tuple(
    "An Anh Bình Chi Dũng Giang Hà Hoa Huy Khoa Linh Mai Nam Phúc Sơn Toàn Trang Tuấn Vy".split()
)
SHARES = {"gate_a": 35, "gate_b": 25, TRANSFER: 40}  # phần đơn hàng đi qua từng kênh
FEES = {"gate_a": 22, "gate_b": 15}  # phí theo hợp đồng với từng cổng, phần nghìn
LAGS = {0: 80, 1: 15, 2: 5}  # khách chuyển khoản sau ngày đặt mấy ngày

# Những chuyện bình thường nhưng nhìn giống lỗi.
REFUNDED = "refunded"  # đơn đã hủy và đã hoàn tiền đủ
RETURNED = "returned"  # khách trả hai lần và đã được hoàn lại một lần
TOGETHER = "together"  # khách chuyển một lần cho hai đơn
# Tỉ lệ từng chuyện xảy ra với một đơn. timing không nằm ở đây: nó tự sinh ra ở cuối kỳ.
GATEWAY_RATES = {
    FEE_MISMATCH: 0.010,
    DUPLICATE: 0.006,
    REFUND_UNRECORDED: 0.006,
    REFUND_MISSING: 0.003,
    AMOUNT_MISMATCH: 0.004,
    MISSING_RECORD: 0.005,
    label_of((FEE_MISMATCH, DUPLICATE)): 0.002,
    label_of((FEE_MISMATCH, REFUND_UNRECORDED)): 0.002,
    REFUNDED: 0.010,
    RETURNED: 0.003,
}
TRANSFER_RATES = {
    WRONG_REF: 0.035,
    MISSING_RECORD: 0.020,
    AMOUNT_MISMATCH: 0.006,
    DUPLICATE: 0.004,
    REFUND_UNRECORDED: 0.004,
    REFUND_MISSING: 0.002,
    label_of((AMOUNT_MISMATCH, WRONG_REF)): 0.004,
    REFUNDED: 0.010,
    RETURNED: 0.003,
    TOGETHER: 0.006,
}
# Đơn cuối kỳ trước mà tiền về ở kỳ này.
LATE_RATES = {WRONG_REF: 0.2, MISSING_RECORD: 0.1, OK: 0.7}


def contract_fee(amount: int, channel: str) -> int:
    return (amount * FEES[channel] + 500) // 1000


class Generator:
    def __init__(self, n: int, seed: int, start: date = START):
        self.n = n
        self.start = start
        self.cutoff = start.replace(day=monthrange(start.year, start.month)[1])
        self.carried = Carried([], [])
        self.rng = random.Random(seed)
        self.orders: list[Order] = []
        self.settlement: list[Settlement] = []
        self.bank: list[BankLine] = []
        self.truth: list[Truth] = []
        self.used: set[str] = set()
        # Càng nhiều đơn thì càng nhiều mức giá, để độ trùng số tiền giữ nguyên khi tăng số đơn.
        more = self.rng.sample(range(20_000, 5_000_000, 1_000), max(0, n // 500 - len(PRICES)))
        self.prices = (*PRICES, *more)
        self.batches: dict[tuple, str] = {}  # kênh và ngày cổng chuyển tiền -> mã lô
        # Đơn đang chờ tiền và dòng tiền không ghi mã đơn, gom theo ngày và số tiền.
        self.waiting: dict[tuple, list[Order]] = defaultdict(list)
        self.vague: dict[tuple, dict[str, Memo]] = defaultdict(dict)

    def new_id(self, prefix: str, size: int) -> str:
        while True:
            value = prefix + "".join(self.rng.choices(ALPHABET, k=size))
            if value not in self.used:
                self.used.add(value)
                return value

    def pick(self, weights: dict):
        return self.rng.choices(tuple(weights), tuple(weights.values()))[0]

    def customer(self) -> str:
        return f"{self.pick(HO)} {self.rng.choice(DEM)} {self.rng.choice(TEN)}"

    def someone_else(self, name: str) -> str:
        """Người có tên gọi khác."""
        while (other := self.customer()).split()[-1] == name.split()[-1]:
            pass
        return other

    def settle(self, order: Order, type_: str, paid: date, gross: int, fee: int) -> None:
        payout = payout_day(paid)
        key = (order.channel, payout)
        if key not in self.batches:
            self.batches[key] = self.new_id("LO", 8)
        ids = self.new_id("GW", 10), self.batches[key], order.channel, order.ref
        agreed = contract_fee(gross, order.channel) if type_ == "payment" else 0
        row = Settlement(*ids, type_, paid, gross, fee, gross - fee, payout, agreed)
        self.settlement.append(row)

    def book(self, booked: date, amount: int, memo: str) -> list[str]:
        """Ghi một dòng sao kê, trả về mã dòng; sau ngày chốt thì sao kê chưa có."""
        if booked > self.cutoff:
            return []
        line = BankLine(self.new_id("FT", 10), booked, amount, memo)
        self.bank.append(line)
        return [line.line_id]

    def off(self, amount: int) -> int:
        """Khách trả lệch một khoản chẵn: quên phí giao hàng, gõ nhầm, trả dư."""
        choices = (-30_000, -20_000, -10_000, 10_000, 50_000)
        return self.rng.choice([d for d in choices if amount + d > 0])

    def add_order(self) -> None:
        rng = self.rng
        ref, customer, amount = self.new_id("DH", 8), self.customer(), rng.choice(self.prices)
        day = self.start + timedelta(days=rng.randrange(self.cutoff.day))
        channel = self.pick(SHARES)
        rates = TRANSFER_RATES if channel == TRANSFER else GATEWAY_RATES
        event = OK
        if day <= self.cutoff - timedelta(days=5):  # chừa đủ ngày để tiền về và để hoàn tiền
            event = self.pick({**rates, OK: 1 - sum(rates.values())})
        status = "refunded" if event in (REFUNDED, REFUND_MISSING) else "paid"
        order = Order(ref, day, customer, amount, channel, status)
        self.orders.append(order)
        if event == TOGETHER:
            self.pay_together(order)
        else:
            self.pay(order, event)

    def pay(self, order: Order, event: str) -> None:
        by_transfer = order.channel == TRANSFER
        pay = self.pay_by_transfer if by_transfer else self.pay_by_gateway
        lines = pay(order, set(event.split("+")))
        label = OK if event in (REFUNDED, RETURNED) else event
        if by_transfer and label == OK and not lines:  # khách trả sau ngày chốt
            label = TIMING
        self.truth.append(Truth(order.ref, label, False, tuple(lines)))

    def refund_of(self, order: Order, events: set[str]) -> int:
        if events & {REFUNDED, RETURNED}:
            return order.amount
        return order.amount // self.rng.choice((1, 2)) if REFUND_UNRECORDED in events else 0

    def pay_by_gateway(self, order: Order, events: set[str]) -> list[str]:
        if MISSING_RECORD in events:
            return []
        gross = order.amount + (self.off(order.amount) if AMOUNT_MISMATCH in events else 0)
        fee = contract_fee(gross, order.channel)
        if FEE_MISMATCH in events:
            fee += max(1_000, gross * self.rng.choice((3, 5, 11)) // 1000)
        for _ in range(2 if events & {DUPLICATE, RETURNED} else 1):
            self.settle(order, "payment", order.created, gross, fee)
        if back := self.refund_of(order, events):
            self.settle(order, "refund", order.created + timedelta(days=2), -back, 0)
        return []  # tiền về ngân hàng theo lô, không theo đơn

    def pay_by_transfer(self, order: Order, events: set[str]) -> list[str]:
        """Trả về các dòng sao kê của đơn này."""
        # Đơn kỳ trước chuyển sang thì tiền chỉ có thể về từ đầu kỳ này.
        early = (self.start - order.created).days
        day = order.created + timedelta(days=self.pick({i: LAGS[i] for i in LAGS if i >= early}))
        if MISSING_RECORD in events or day > self.cutoff:
            self.wait(order)
            return []
        amount = order.amount + (self.off(order.amount) if AMOUNT_MISMATCH in events else 0)
        memo = with_ref(self.rng, order.ref, bank_name(order.customer))
        if WRONG_REF in events:
            memo = self.bad_memo(order, near_miss=AMOUNT_MISMATCH in events)
        if isinstance(memo, Memo):
            self.wait(order)
            lines = self.book(day, amount, memo.text)
            self.vague[day, amount][lines[0]] = memo
        else:
            lines = self.book(day, amount, memo)
        if events & {DUPLICATE, RETURNED}:
            lines += self.book(day, amount, memo)
        if back := self.refund_of(order, events):
            lines += self.book(day + timedelta(days=2), -back, f"HOAN TIEN DON {order.ref}")
        return lines

    def pay_together(self, first: Order) -> None:
        """Khách đặt hai đơn rồi chuyển một lần. Có khi chuyển thiếu, không rõ thiếu của đơn nào."""
        rng = self.rng
        second = replace(first, ref=self.new_id("DH", 8), amount=rng.choice(self.prices))
        self.orders.append(second)
        total, label = first.amount + second.amount, OK
        if rng.random() < 0.25:
            total, label = total + self.off(total), UNKNOWN
        refs = rng.choice(("{} {}", "{} va {}", "{}, {}")).format(first.ref, second.ref)
        day = first.created + timedelta(days=self.pick(LAGS))
        lines = self.book(day, total, with_ref(rng, refs, bank_name(first.customer)))
        ours = () if label == UNKNOWN else tuple(lines)
        self.truth += [Truth(order.ref, label, False, ours) for order in (first, second)]

    def wait(self, order: Order) -> None:
        for day in order.pay_days:
            self.waiting[day, order.amount].append(order)

    def bad_memo(self, order: Order, near_miss: bool) -> str | Memo:
        """Nội dung hỏng mã đơn: chuỗi thường thì mã vẫn đoán ra được, Memo thì chỉ còn tên."""
        rng, ref, customer = self.rng, order.ref, order.customer
        styles = {"typo": 1, "spaces": 1} | ({} if near_miss else {"name": 1, "vague": 4})
        style = self.pick(styles)
        if style == "typo":
            i = rng.randrange(2, len(ref))
            wrong = rng.choice(ALPHABET.replace(ref[i], ""))
            return f"{ref[:i]}{wrong}{ref[i + 1 :]} thanh toan"
        if style == "spaces":
            return f"TT don {ref[:2]} {ref[2:6]}.{ref[6:]}"
        if style == "name":
            holder = bank_name(customer)
            if rng.random() < 0.5:
                return Memo(f"{holder} CHUYEN TIEN MUA HANG", customer, "ho dem ten")
            return Memo(by_bank(rng, "TT DON HANG", holder), customer, "", holder=holder)
        return write(rng, customer, self.someone_else(customer))

    def lose_order(self) -> None:
        """Cổng có giao dịch mà bên bán không có đơn."""
        day = self.start + timedelta(days=self.rng.randrange(25))
        channel = self.rng.choice([c for c in SHARES if c != TRANSFER])
        order = Order(self.new_id("DH", 8), day, "", self.rng.choice(self.prices), channel, "paid")
        self.settle(order, "payment", day, order.amount, contract_fee(order.amount, channel))
        self.truth.append(Truth(order.ref, MISSING_RECORD, False, ()))

    def pay_batches(self) -> None:
        """Cổng chuyển mỗi lô một khoản. Vài lô bị chuyển thiếu, vài lô không thấy về."""
        rows = defaultdict(list)
        for row in (*self.carried.settlement, *self.settlement):
            rows[row.batch_id].append(row)
        due = [batch for batch in rows if rows[batch][0].payout <= self.cutoff]
        self.rng.shuffle(due)
        short, lost = (max(1, round(len(due) * rate)) if due else 0 for rate in (0.05, 0.03))
        labels = dict.fromkeys(due[:short], BATCH_MISMATCH)
        labels |= dict.fromkeys(due[short : short + lost], MISSING_RECORD)
        for batch, found in rows.items():
            total, payout = sum(s.net for s in found), found[0].payout
            label = labels.get(batch, OK if payout <= self.cutoff else TIMING)
            if label == BATCH_MISMATCH:  # cổng bỏ sót một giao dịch, hoặc tự trừ phí chuyển khoản
                left_out = self.rng.choice([s.net for s in found if s.net > 0] or [5_500])
                total -= left_out if self.rng.random() < 0.6 else 5_500
            lines = []
            if label != MISSING_RECORD:
                lines = self.book(payout, total, f"CTT {batch} QUYET TOAN {len(found)} GIAO DICH")
            self.truth.append(Truth(batch, label, False, tuple(lines)))

    def stranger(self, customer: str) -> str:
        """Người khác, có lúc trùng tên gọi với khách này."""
        if self.rng.random() > 0.4:
            return self.someone_else(customer)
        while (other := f"{self.customer().rsplit(' ', 1)[0]} {customer.split()[-1]}") == customer:
            pass
        return other

    def set_trap(self, order: Order) -> None:
        """Thêm khoản tiền trùng ngày, trùng số nhưng của người khác, đọc kỹ thì phân biệt được."""
        rng, customer = self.rng, order.customer
        days = [day for day in order.pay_days if self.start <= day <= self.cutoff]
        key = rng.choice(days), order.amount
        while True:
            person = self.stranger(customer)
            other = customer if rng.random() < 0.3 else self.someone_else(customer)
            if other.split()[-1] == person.split()[-1]:
                continue
            memo = write(rng, person, other, trap_for=customer)
            if not any(memo.fits(o.customer) for o in self.waiting[key]):
                self.vague[key][self.book(*key, memo.text)[0]] = memo
                return

    def answer(self, truth: Truth, order: Order, solved: set[str]) -> Truth:
        """Kết luận của người đọc cẩn thận, chỉ dựa vào những gì nhìn thấy trong dữ liệu."""
        lines, rivals = {}, {}
        for day in order.pay_days:
            key = day, order.amount
            for line_id, memo in self.vague[key].items():
                if line_id not in solved:
                    lines[line_id] = memo
                    rivals[line_id] = [o for o in self.waiting[key] if o.ref not in solved]
        ours = [i for i, memo in lines.items() if memo.fits(order.customer)]
        label = truth.label
        if len(ours) == 1:
            shared = any(lines[ours[0]].fits(o.customer) for o in rivals[ours[0]] if o is not order)
            label = UNKNOWN if shared else WRONG_REF
        elif ours or any(memo.unclear(order.customer) for memo in lines.values()):
            label = UNKNOWN  # có dòng không rõ của ai, hoặc nhiều dòng cùng khớp
        return Truth(truth.ref, label, True, truth.bank_ids)

    def result(self) -> Result:
        return reconcile(self.orders, self.settlement, self.bank, self.cutoff, self.carried)

    def close(self) -> None:
        """Sao kê phải có đến ngày chốt, vì khi đọc file thì dòng cuối cho biết ngày này."""
        if all(line.booked < self.cutoff for line in self.bank):
            self.book(self.cutoff, -11_000, "PHI QUAN LY TAI KHOAN")

    def refund_past(self) -> None:
        """Tiền trả lại khách của các đơn kỳ trước: khoản còn nợ, và đơn mà nay khách trả hàng."""
        rng = self.rng
        for order in self.carried.past:
            if back := order.owed:
                missing = REFUND_MISSING if order.status == "refunded" else AMOUNT_MISMATCH
                label = OK if rng.random() < 0.8 else missing
            elif order.received > 0 and rng.random() < 0.01:
                back, label = order.received, rng.choice((OK, REFUND_UNRECORDED, REFUND_MISSING))
                if label != REFUND_UNRECORDED:  # file kỳ này có lại đơn cũ, với trạng thái mới
                    known = order.ref, order.created, order.customer, order.amount, order.channel
                    self.orders.append(Order(*known, "refunded"))
            else:
                continue
            day, lines = self.start + timedelta(days=rng.randrange(20)), []
            if label in (OK, REFUND_UNRECORDED):
                if order.channel == TRANSFER:
                    lines = self.book(day, -back, f"HOAN TIEN DON {order.ref}")
                else:
                    self.settle(order, "refund", day, -back, 0)
            self.truth.append(Truth(order.ref, label, False, tuple(lines)))

    def run(self) -> "Generator":
        self.refund_past()
        for order in self.carried.orders:
            # Đơn trả qua cổng mà còn chờ đến kỳ này là do cổng làm mất giao dịch.
            by_transfer = order.channel == TRANSFER
            self.pay(order, self.pick(LATE_RATES) if by_transfer else MISSING_RECORD)
        while len(self.orders) < self.n:
            self.add_order()
        for _ in range(self.n // 1000):
            self.lose_order()
        self.pay_batches()
        waiting = {o.ref: o for orders in self.waiting.values() for o in orders}
        for truth in self.truth:
            if truth.ref in waiting and not truth.bank_ids and self.rng.random() < 0.5:
                self.set_trap(waiting[truth.ref])
        # Đơn mà luật tìm ra đúng dòng tiền thì coi như xong. Phần còn lại mới phải đọc nội dung.
        rules = {p.ref: p for p in by_rules(self.result())}
        solved = set()
        for truth in self.truth:
            if truth.ref in waiting and truth.bank_ids == (rules[truth.ref].bank_id,):
                solved |= {truth.ref, *truth.bank_ids}
        for i, truth in enumerate(self.truth):
            if truth.ref in waiting and rules[truth.ref].label == UNKNOWN:
                self.truth[i] = self.answer(truth, waiting[truth.ref], solved)
            elif truth.label == MISSING_RECORD and rules[truth.ref].label == TIMING:
                # Kỳ ít đơn: file quyết toán chưa đến ngày của đơn này nên chưa nói được là thiếu.
                self.truth[i] = replace(truth, label=TIMING)
        # Sao kê thật luôn lẫn giao dịch không liên quan đến đơn hàng.
        for _ in range(self.n // 50):
            day = self.start + timedelta(days=self.rng.randrange(30))
            memo, sign = self.rng.choice(
                (("PHI QUAN LY TAI KHOAN", -1), ("LAI TIEN GUI", 1), ("CHI LUONG NHAN VIEN", -1))
            )
            self.book(day, sign * self.rng.randrange(10_000, 5_000_000), memo)
        self.close()
        # Xáo trộn để thứ tự dòng không làm lộ đáp án.
        for rows in (self.orders, self.settlement, self.bank, self.truth):
            self.rng.shuffle(rows)
        return self

    def next(self) -> "Generator":
        """Kỳ kế tiếp, chờ tiếp các khoản mà kỳ này chưa thấy tiền về."""
        late = {t.ref for t in self.truth if t.label == TIMING}
        made = Generator(self.n, self.rng.randrange(2**32), self.cutoff + timedelta(days=1))
        # Dùng chung mã đã cấp, và lô tiền có thể gồm giao dịch của cả hai kỳ.
        made.used, made.batches = self.used, self.batches
        orders, old = self.carried.refresh(self.orders)
        orders, oldest = [*old.orders, *orders], self.cutoff - timedelta(days=KEEP_DAYS)
        reviewed = self.reviewed([*old.past, *orders])
        made.carried = Carried(
            [o for o in orders if o.ref in late],
            [s for s in (*self.carried.settlement, *self.settlement) if s.batch_id in late],
            [o for o in reviewed if o.ref not in late and (o.owed or o.created > oldest)],
            {row.key for row in (*self.carried.settlement, *self.settlement, *self.bank)},
        )
        return made

    def reviewed(self, orders: list[Order]) -> Iterator[PastOrder]:
        """Đơn kèm số tiền đã thu đến hết kỳ này, theo những gì người đối soát biết."""
        ends, came = {t.ref: t for t in self.truth}, Counter()
        for row in self.settlement:
            came[row.ref] += row.gross
        lines = {line.line_id: line.amount for line in self.bank}
        for order in orders:
            received, end = getattr(order, "received", 0), ends.get(order.ref)
            if end and end.label == OK:  # cũng đúng khi khách chuyển chung một khoản cho hai đơn
                received = order.due
            elif end and end.label != UNKNOWN:
                received += came[order.ref] + sum(lines[i] for i in end.bank_ids)
            yield PastOrder.of(order, received)

    def save(self, out: Path) -> None:
        self.carried.save(out)
        write_csv(out / "orders.csv", self.orders, Order)
        write_csv(out / "settlement.csv", self.settlement, Settlement)
        write_csv(out / "bank.csv", self.bank, BankLine)
        write_csv(out / "truth.csv", self.truth, Truth)


def periods(n: int, seed: int, count: int) -> Iterator[Generator]:
    """Các kỳ liền nhau."""
    made = Generator(n, seed).run()
    yield made
    for _ in range(count - 1):
        yield (made := made.next().run())


def from_memos(path: Path) -> Generator:
    """Biến danh sách nội dung viết tay thành một kỳ đối soát, mỗi dòng một đơn chưa thấy tiền."""
    g = Generator(0, 0)
    with path.open(encoding="utf-8", newline="") as f:
        for i, row in enumerate(csv.DictReader(f)):
            # Mỗi đơn một số tiền riêng, để chỉ còn việc đọc tên.
            day, amount = g.start + timedelta(days=i % 28), 100_000 + i * 1_000
            order = Order(g.new_id("DH", 8), day, row["customer"], amount, TRANSFER, "paid")
            g.orders.append(order)
            lines, answer = g.book(day, amount, row["memo"]), row["answer"]
            ours = tuple(lines) if answer == WRONG_REF else ()
            g.truth.append(Truth(order.ref, answer, True, ours))
    g.close()
    return g
