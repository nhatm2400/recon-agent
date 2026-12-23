"""Sinh dữ liệu giả có đáp án. Cùng seed thì cùng kết quả."""

import csv
import random
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

from .memos import Memo, by_bank, write
from .models import (
    CUTOFF,
    DUPLICATE,
    FEE_MISMATCH,
    MISSING_RECORD,
    OK,
    PERIOD_START,
    REFUND_UNRECORDED,
    TIMING,
    UNKNOWN,
    WRONG_REF,
    BankLine,
    Order,
    Settlement,
    Truth,
    bank_name,
    contract_fee,
    write_csv,
)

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
# timing không nằm ở đây: nó tự sinh ra từ các đơn thanh toán đúng ngày cuối kỳ.
RATES = {
    FEE_MISMATCH: 0.010,
    DUPLICATE: 0.008,
    REFUND_UNRECORDED: 0.008,
    MISSING_RECORD: 0.010,
    WRONG_REF: 0.014,
    "refunded": 0.010,  # hoàn tiền bình thường, không phải lỗi
}


class Generator:
    def __init__(self, n: int, seed: int):
        self.n = n
        self.rng = random.Random(seed)
        self.orders: list[Order] = []
        self.settlement: list[Settlement] = []
        self.bank: list[BankLine] = []
        self.truth: list[Truth] = []
        self.used: set[str] = set()
        # Đơn đang chờ tiền và dòng tiền không rõ của ai, gom theo ngày và số tiền.
        self.waiting: dict[tuple, list[Order]] = defaultdict(list)
        self.vague: dict[tuple, dict[str, Memo]] = defaultdict(dict)

    def new_id(self, prefix: str, size: int) -> str:
        while True:
            value = prefix + "".join(self.rng.choices(ALPHABET, k=size))
            if value not in self.used:
                self.used.add(value)
                return value

    def customer(self) -> str:
        ho = self.rng.choices(tuple(HO), tuple(HO.values()))[0]
        return f"{ho} {self.rng.choice(DEM)} {self.rng.choice(TEN)}"

    def someone_else(self, name: str) -> str:
        """Người có tên gọi khác."""
        while (other := self.customer()).split()[-1] == name.split()[-1]:
            pass
        return other

    def settle(self, ref: str, type_: str, paid: date, gross: int, fee: int) -> Settlement:
        payout = paid + timedelta(days=1)
        row = Settlement(self.new_id("GW", 10), ref, type_, paid, gross, fee, gross - fee, payout)
        self.settlement.append(row)
        return row

    def book(self, booked: date, amount: int, memo: str) -> str:
        """Ghi một dòng sao kê, trả về mã dòng; sau ngày chốt thì sao kê chưa có."""
        if booked > CUTOFF:
            return ""
        line = BankLine(self.new_id("FT", 10), booked, amount, memo)
        self.bank.append(line)
        return line.line_id

    def bad_memo(self, ref: str, customer: str) -> str | Memo:
        """Nội dung chuyển khoản hỏng mã: chuỗi thường thì luật đọc được, Memo thì phải đọc hiểu."""
        rng = self.rng
        style = rng.choices(("typo", "spaces", "name", "vague"), (1, 1, 1, 4))[0]
        if style == "typo":
            i = rng.randrange(2, len(ref))
            wrong = rng.choice(ALPHABET.replace(ref[i], ""))
            return f"CTT {ref[:i]}{wrong}{ref[i + 1 :]} THANH TOAN DON HANG"
        if style == "spaces":
            return f"CTT {ref[:2]} {ref[2:6]}.{ref[6:]} THANH TOAN DON HANG"
        if style == "name":
            if rng.random() < 0.5:
                return f"{bank_name(customer)} CHUYEN TIEN MUA HANG"
            holder = bank_name(customer)
            return Memo(by_bank(rng, "TT DON HANG", holder), customer, "", holder=holder)
        return write(rng, customer, self.someone_else(customer))

    def stranger(self, customer: str) -> str:
        """Người khác, có lúc trùng tên gọi với khách này."""
        if self.rng.random() > 0.4:
            return self.someone_else(customer)
        while (other := f"{self.customer().rsplit(' ', 1)[0]} {customer.split()[-1]}") == customer:
            pass
        return other

    def set_trap(self, key: tuple, customer: str) -> None:
        """Thêm khoản tiền trùng ngày, trùng số nhưng của người khác, đọc kỹ thì phân biệt được."""
        rng = self.rng
        while True:
            person = self.stranger(customer)
            other = customer if rng.random() < 0.3 else self.someone_else(customer)
            if other.split()[-1] == person.split()[-1]:
                continue
            memo = write(rng, person, other, trap_for=customer)
            if not any(memo.fits(order.customer) for order in self.waiting[key]):
                self.vague[key][self.book(*key, memo.text)] = memo
                return

    def answer(self, key: tuple, order: Order, truth: Truth) -> Truth:
        """Kết luận của người đọc cẩn thận, chỉ dựa vào những gì nhìn thấy trong dữ liệu."""
        lines = self.vague[key]
        if not lines:
            return truth  # không có dòng nào để nhầm
        others = [o for o in self.waiting[key] if o is not order]
        ours = [i for i, memo in lines.items() if memo.fits(order.customer)]
        if len(ours) == 1 and not any(lines[ours[0]].fits(o.customer) for o in others):
            label = WRONG_REF
        elif not ours and not any(memo.unclear(order.customer) for memo in lines.values()):
            label = MISSING_RECORD
        else:
            label = UNKNOWN  # có dòng không rõ của ai, hoặc hai khách cùng khớp một dòng
        return Truth(order.ref, label, True, truth.bank_ids)

    def add_order(self) -> None:
        rng = self.rng
        ref, customer, amount = self.new_id("DH", 8), self.customer(), rng.choice(PRICES)
        day = PERIOD_START + timedelta(days=rng.randrange((CUTOFF - PERIOD_START).days + 1))
        # Lỗi chỉ gài vào đơn có đủ thời gian quyết toán, để mỗi đơn có đúng một nguyên nhân.
        early = day <= CUTOFF - timedelta(days=5)
        kind = OK if early else (TIMING if day == CUTOFF else OK)
        if early:
            kind = rng.choices((*RATES, OK), (*RATES.values(), 1 - sum(RATES.values())))[0]

        status = "refunded" if kind == "refunded" else "paid"
        self.orders.append(Order(ref, day, customer, amount, status))
        fee, memo, lines = contract_fee(amount), f"CTT {ref} THANH TOAN DON HANG", []

        gateway_lost = kind == MISSING_RECORD and rng.random() < 0.4
        if gateway_lost:
            self.truth.append(Truth(ref, kind, False, ()))
            return
        if kind == FEE_MISMATCH:
            fee += max(1_000, amount * rng.choice((3, 5, 11)) // 1000)
        if kind == WRONG_REF:
            memo = self.bad_memo(ref, customer)

        pay = self.settle(ref, "payment", day, amount, fee)
        key = (pay.payout, pay.net)
        if kind == MISSING_RECORD:
            self.waiting[key].append(self.orders[-1])
        elif isinstance(memo, Memo):
            self.waiting[key].append(self.orders[-1])
            lines.append(self.book(*key, memo.text))
            self.vague[key][lines[0]] = memo
        else:
            lines.append(self.book(*key, memo))
        if kind == DUPLICATE:
            again = self.settle(ref, "payment", day, amount, fee)
            lines.append(self.book(again.payout, again.net, memo))
        if kind in ("refunded", REFUND_UNRECORDED):
            part = 1 if kind == "refunded" else rng.choice((1, 2))
            back = self.settle(ref, "refund", day + timedelta(days=2), -(amount // part), 0)
            lines.append(self.book(back.payout, back.net, f"CTT {ref} HOAN TIEN"))

        label = OK if kind == "refunded" else kind
        self.truth.append(Truth(ref, label, False, tuple(x for x in lines if x)))

    def run(self) -> "Generator":
        for _ in range(self.n):
            self.add_order()
        # Bẫy và đáp án của đơn chờ tiền chỉ tính được khi đã có đủ mọi đơn.
        place = {t.ref: i for i, t in enumerate(self.truth)}
        for key, orders in self.waiting.items():
            for order in orders:
                missing = self.truth[place[order.ref]].label == MISSING_RECORD
                if missing and self.rng.random() < 0.5:
                    self.set_trap(key, order.customer)
        for key, orders in self.waiting.items():
            for order in orders:
                i = place[order.ref]
                self.truth[i] = self.answer(key, order, self.truth[i])
        # Sao kê thật luôn lẫn giao dịch không liên quan đến đơn hàng.
        for _ in range(self.n // 50):
            day = PERIOD_START + timedelta(days=self.rng.randrange(30))
            memo, sign = self.rng.choice(
                (("PHI QUAN LY TAI KHOAN", -1), ("LAI TIEN GUI", 1), ("CHI LUONG NHAN VIEN", -1))
            )
            self.book(day, sign * self.rng.randrange(10_000, 5_000_000), memo)
        # Xáo trộn để thứ tự dòng không làm lộ đáp án.
        for rows in (self.orders, self.settlement, self.bank, self.truth):
            self.rng.shuffle(rows)
        return self

    def save(self, out: Path) -> None:
        out.mkdir(parents=True, exist_ok=True)
        write_csv(out / "orders.csv", self.orders)
        write_csv(out / "settlement.csv", self.settlement)
        write_csv(out / "bank.csv", self.bank)
        write_csv(out / "truth.csv", self.truth)


def from_memos(path: Path) -> Generator:
    """Biến danh sách nội dung viết tay thành một kỳ đối soát, mỗi dòng một đơn chưa thấy tiền."""
    g = Generator(0, 0)
    with path.open(encoding="utf-8", newline="") as f:
        for i, row in enumerate(csv.DictReader(f)):
            # Mỗi đơn một cặp ngày và số tiền riêng, để chỉ còn việc đọc tên.
            day, amount = PERIOD_START + timedelta(days=i % 28), PRICES[i // 28]
            ref, answer = g.new_id("DH", 8), row["answer"]
            g.orders.append(Order(ref, day, row["customer"], amount, "paid"))
            pay = g.settle(ref, "payment", day, amount, contract_fee(amount))
            line = g.book(pay.payout, pay.net, row["memo"])
            g.truth.append(Truth(ref, answer, True, (line,) if answer == WRONG_REF else ()))
    return g
