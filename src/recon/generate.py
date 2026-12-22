"""Sinh dữ liệu giả có đáp án. Cùng seed thì cùng kết quả."""

import random
from datetime import date, timedelta
from pathlib import Path

from .models import (
    CUTOFF,
    DUPLICATE,
    FEE_MISMATCH,
    MISSING_RECORD,
    OK,
    PERIOD_START,
    REFUND_UNRECORDED,
    TIMING,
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
HO = ("Nguyễn", "Trần", "Lê", "Phạm", "Hoàng", "Vũ", "Đặng", "Bùi", "Đỗ", "Hồ")
DEM = ("Văn", "Thị", "Minh", "Ngọc", "Quốc", "Thanh", "Gia", "Hữu")
TEN = ("An", "Bình", "Chi", "Dũng", "Giang", "Hà", "Khoa", "Linh", "Nam", "Phúc", "Trang", "Vy")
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

    def new_id(self, prefix: str, size: int) -> str:
        while True:
            value = prefix + "".join(self.rng.choices(ALPHABET, k=size))
            if value not in self.used:
                self.used.add(value)
                return value

    def customer(self) -> str:
        return " ".join(self.rng.choice(part) for part in (HO, DEM, TEN))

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

    def bad_memo(self, ref: str, customer: str) -> tuple[str, bool]:
        """Nội dung chuyển khoản hỏng mã. Trả về (memo, có khó không)."""
        style = self.rng.choice(("typo", "spaces", "name", "vague", "vague"))
        if style == "typo":
            i = self.rng.randrange(2, len(ref))
            wrong = self.rng.choice(ALPHABET.replace(ref[i], ""))
            return f"CTT {ref[:i]}{wrong}{ref[i + 1 :]} THANH TOAN DON HANG", False
        if style == "spaces":
            return f"CTT {ref[:2]} {ref[2:6]}.{ref[6:]} THANH TOAN DON HANG", False
        if style == "name":
            return f"{bank_name(customer)} CHUYEN TIEN MUA HANG", False
        return self.vague_memo(customer), True

    def vague_memo(self, customer: str) -> str:
        """Kiểu người thật hay viết: không có mã, tên chỉ còn một phần."""
        ho, dem, ten = bank_name(customer).split()
        return self.rng.choice(
            (
                f"{ho} {dem[0]}. {ten} MUA HANG",
                f"{ten} {ho} TT DON HANG",
                f"C {ten} CK TIEN DON HANG",
                f"NGUOI NHA {ten} CHUYEN HO",
            )
        )

    def stranger_memo(self, customer: str) -> str:
        """Khoản tiền trùng ngày, trùng số nhưng của người khác."""
        ho, _, ten = bank_name(customer).split()
        if self.rng.random() < 0.3:
            # Trùng tên, khác họ: chỉ nhìn tên gọi thì sẽ gắn nhầm.
            other = self.rng.choice([h for h in map(bank_name, HO) if h != ho])
            return f"{other} {self.rng.choice('VTMNQ')}. {ten} MUA HANG"
        stranger = self.customer()
        while bank_name(stranger).split()[-1] == ten:
            stranger = self.customer()
        return self.vague_memo(stranger)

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
        fee, hard, memo, lines = contract_fee(amount), False, f"CTT {ref} THANH TOAN DON HANG", []

        gateway_lost = kind == MISSING_RECORD and rng.random() < 0.4
        if gateway_lost:
            self.truth.append(Truth(ref, kind, False, ()))
            return
        if kind == FEE_MISMATCH:
            fee += max(1_000, amount * rng.choice((3, 5, 11)) // 1000)
        if kind == WRONG_REF:
            memo, hard = self.bad_memo(ref, customer)

        pay = self.settle(ref, "payment", day, amount, fee)
        if kind == MISSING_RECORD:
            # Bẫy: cùng ngày có khoản tiền đúng bằng số này nhưng là của người khác.
            if rng.random() < 0.5:
                self.book(pay.payout, pay.net, self.stranger_memo(customer))
                hard = True
        else:
            lines.append(self.book(pay.payout, pay.net, memo))
        if kind == DUPLICATE:
            again = self.settle(ref, "payment", day, amount, fee)
            lines.append(self.book(again.payout, again.net, memo))
        if kind in ("refunded", REFUND_UNRECORDED):
            part = 1 if kind == "refunded" else rng.choice((1, 2))
            back = self.settle(ref, "refund", day + timedelta(days=2), -(amount // part), 0)
            lines.append(self.book(back.payout, back.net, f"CTT {ref} HOAN TIEN"))

        label = OK if kind == "refunded" else kind
        self.truth.append(Truth(ref, label, hard, tuple(x for x in lines if x)))

    def run(self) -> "Generator":
        for _ in range(self.n):
            self.add_order()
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
