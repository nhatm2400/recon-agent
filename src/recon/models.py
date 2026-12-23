"""Ba nguồn dữ liệu và cách đọc chúng. Tiền luôn là số nguyên, đơn vị đồng."""

import csv
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path

TRANSFER = "transfer"  # khách chuyển khoản thẳng, mọi kênh khác là tên một cổng thanh toán
PAY_DAYS = 2  # khách chuyển khoản ngay trong ngày đặt, hoặc trễ tối đa chừng này ngày
KEEP_DAYS = 90  # kỳ sau còn nhớ những đơn đặt trong chừng này ngày, và mọi đơn còn nợ khách
NTH = "~"  # đứng trước số thứ tự khi vài dòng trong một file chung mã
# Ngày lễ cổng không chuyển tiền, cập nhật theo từng năm. 24/11 là ngày nghỉ lễ từ năm 2026.
HOLIDAYS = {date(2026, 11, 24), date(2027, 1, 1)}

OK = "ok"
FEE_MISMATCH = "fee_mismatch"
TIMING = "timing"
DUPLICATE = "duplicate"
REFUND_UNRECORDED = "refund_unrecorded"
REFUND_MISSING = "refund_missing"
MISSING_RECORD = "missing_record"
AMOUNT_MISMATCH = "amount_mismatch"
BATCH_MISMATCH = "batch_mismatch"
WRONG_REF = "wrong_ref"
UNKNOWN = "unknown"  # không đủ căn cứ, chuyển người xử lý
# Một đơn có thể có nhiều lỗi, khi đó nhãn là các mã dưới đây nối bằng dấu + theo đúng thứ tự này.
KINDS = (
    FEE_MISMATCH,
    TIMING,
    DUPLICATE,
    REFUND_UNRECORDED,
    REFUND_MISSING,
    BATCH_MISMATCH,
    AMOUNT_MISMATCH,
    MISSING_RECORD,
    WRONG_REF,
)

# Việc cần làm do code quyết định theo loại lệch, mô hình không tự nghĩ ra hành động.
ACTIONS = {
    FEE_MISMATCH: "Khiếu nại phí với cổng thanh toán",
    TIMING: "Chờ dữ liệu kỳ sau",
    DUPLICATE: "Tạo yêu cầu hoàn khoản trả thừa",
    REFUND_UNRECORDED: "Cập nhật đơn thành đã hoàn tiền",
    REFUND_MISSING: "Hoàn tiền cho khách",
    BATCH_MISMATCH: "Đối chiếu lại lô với cổng",
    AMOUNT_MISMATCH: "Thu thêm hoặc trả lại phần chênh",
    MISSING_RECORD: "Tra soát với cổng, ngân hàng hoặc khách",
    WRONG_REF: "Gắn dòng sao kê vào đơn",
    UNKNOWN: "Chuyển người xử lý",
}


def label_of(kinds: Iterable[str]) -> str:
    return "+".join(sorted(kinds, key=KINDS.index))


def actions_for(label: str) -> list[str]:
    return [ACTIONS[kind] for kind in label.split("+") if kind in ACTIONS]


def payout_day(paid: date) -> date:
    """Cổng gộp giao dịch rồi chuyển vào ngày làm việc kế tiếp: cuối tuần dồn vào thứ Hai."""
    day = paid + timedelta(days=1)
    while day.weekday() >= 5 or day in HOLIDAYS:
        day += timedelta(days=1)
    return day


def bank_name(name: str) -> str:
    """Tên như trên sao kê: chữ hoa, không dấu."""
    text = unicodedata.normalize("NFD", name.replace("Đ", "D").replace("đ", "d"))
    return "".join(c for c in text if not unicodedata.combining(c)).upper()


def own_code(code: str) -> str:
    """Bỏ số thứ tự, vì file kỳ sau có thể không còn đủ các dòng chung mã, hoặc xếp ngược lại."""
    return code.partition(NTH)[0]


@dataclass(frozen=True, slots=True)
class Order:
    ref: str
    created: date
    customer: str
    amount: int
    channel: str  # transfer, hoặc tên cổng thanh toán
    status: str  # paid | refunded

    @property
    def key(self) -> str:
        return self.ref

    @property
    def pay_days(self) -> list[date]:
        """Những ngày mà khoản khách chuyển cho đơn này có thể về."""
        return [self.created + timedelta(days=i) for i in range(PAY_DAYS + 1)]

    @property
    def due(self) -> int:
        """Số tiền bên bán được giữ."""
        return self.amount if self.status == "paid" else 0


@dataclass(frozen=True, slots=True)
class PastOrder(Order):
    """Đơn đã xét ở kỳ trước, giữ lại để nhận ra khoản hoàn tiền hay trả thêm về sau."""

    received: int  # tiền đã thu trừ tiền đã hoàn, tính đến hết kỳ trước

    @classmethod
    def of(cls, order: Order, received: int) -> "PastOrder":
        return cls(*(getattr(order, name) for name in Order.__dataclass_fields__), received)

    @property
    def owed(self) -> int:
        """Tiền còn nợ khách: đơn hủy mà chưa hoàn, hoặc phần khách trả thừa."""
        return max(0, self.received - self.due)


@dataclass(frozen=True, slots=True)
class Settlement:
    """Một giao dịch trong file quyết toán của cổng. Cổng chuyển tiền gộp theo lô."""

    txn_id: str
    batch_id: str
    channel: str
    ref: str
    type: str  # payment | refund | fee, fee là khoản cổng trừ thẳng vào lô, không của đơn nào
    paid: date
    gross: int  # âm nếu là hoàn tiền
    fee: int
    net: int
    payout: date  # ngày cổng hẹn chuyển cả lô về ngân hàng
    agreed: int  # phí theo hợp đồng

    @property
    def key(self) -> str:
        return f"{self.paid} {self.channel} {own_code(self.txn_id)} {self.gross}"


@dataclass(frozen=True, slots=True)
class BankLine:
    line_id: str
    booked: date
    amount: int  # dương là tiền vào, âm là tiền ra
    memo: str

    @property
    def key(self) -> str:
        return f"{self.booked} {own_code(self.line_id)} {self.amount}"


@dataclass(frozen=True, slots=True)
class Seen:
    """Một dòng sao kê hay một giao dịch qua cổng đã tính ở kỳ trước."""

    key: str


@dataclass(frozen=True, slots=True)
class Truth:
    ref: str  # mã đơn hoặc mã lô
    label: str
    hard: bool
    bank_ids: tuple[str, ...]  # các dòng sao kê thật sự thuộc về đơn hoặc lô này


def one_of(*allowed: str) -> Callable[[str], str]:
    known = {value: value for value in allowed}

    def parse(text: str) -> str:
        if text not in known:
            raise ValueError(f"phải là một trong {sorted(known)}")
        return known[text]

    return parse


_PARSE = {
    str: str,
    int: int,
    date: lru_cache(date.fromisoformat),  # cả kỳ chỉ có vài chục ngày khác nhau
    bool: {"True": True, "False": False}.__getitem__,
    tuple[str, ...]: lambda s: tuple(s.split(";")) if s else (),
}
_PARSE_FIELD = {
    (Order, "status"): one_of("paid", "refunded"),
    (PastOrder, "status"): one_of("paid", "refunded"),
    (Settlement, "type"): one_of("payment", "refund", "fee"),
}


@dataclass(frozen=True)
class Carried:
    """Các khoản kỳ trước chưa thấy tiền về: đơn chuyển khoản, và giao dịch của lô tiền còn chờ.

    Kèm các đơn khác của kỳ trước, vì kỳ này khách vẫn có thể được hoàn tiền, và mã của những
    dòng đã tính, vì file kỳ này có thể được xuất chồng vài ngày với kỳ trước.
    """

    orders: list[Order]
    settlement: list[Settlement]
    past: list[PastOrder] = field(default_factory=list)
    seen: set[str] = field(default_factory=set)

    @property
    def batches(self) -> set[str]:
        return {row.batch_id for row in self.settlement}

    @property
    def amount(self) -> int:
        return sum(o.due for o in self.orders) + sum(s.net for s in self.settlement)

    @property
    def refs(self) -> set[str]:
        return {o.ref for o in (*self.orders, *self.past)}

    def refresh(self, orders: list[Order]) -> tuple[list[Order], "Carried"]:
        """Đơn cũ có mặt lại trong file kỳ này thì lấy thông tin mới, chứ không tính hai lần."""
        old = self.refs
        now = {o.ref: o for o in orders if o.ref in old}
        waiting = [now.get(o.ref, o) for o in self.orders]
        past = [PastOrder.of(now[o.ref], o.received) if o.ref in now else o for o in self.past]
        return [o for o in orders if o.ref not in old], replace(self, orders=waiting, past=past)

    def save(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        write_csv(folder / "carried_orders.csv", self.orders, Order)
        write_csv(folder / "carried_settlement.csv", self.settlement, Settlement)
        write_csv(folder / "carried_past.csv", self.past, PastOrder)
        write_csv(folder / "carried_seen.csv", [Seen(key) for key in sorted(self.seen)], Seen)

    @classmethod
    def load(cls, folder: Path) -> "Carried":
        files = {"orders": Order, "settlement": Settlement, "past": PastOrder, "seen": Seen}
        found = ((folder / f"carried_{name}.csv", row) for name, row in files.items())
        *rows, seen = (read_csv(path, row) if path.exists() else [] for path, row in found)
        return cls(*rows, {row.key for row in seen})


def write_csv(path: Path, rows: list, cls: type) -> None:
    with path.open("w", encoding="utf-8", newline="") as f:
        out = csv.writer(f)
        out.writerow(cls.__dataclass_fields__)
        for row in rows:
            values = [getattr(row, name) for name in cls.__dataclass_fields__]
            out.writerow([";".join(v) if isinstance(v, tuple) else v for v in values])


def read_csv(path: Path, cls: type) -> list:
    """Đọc và kiểm từng dòng. Dữ liệu hỏng thì dừng, vì đối soát trên dữ liệu thiếu sẽ ra số sai."""
    fields = cls.__dataclass_fields__
    rows = {}
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)
        header = next(reader, [])
        if missing := fields.keys() - set(header):
            names = ", ".join(sorted(missing))
            raise ValueError(f"{path.name}: thiếu cột {names}. File từ bản cũ thì hãy tạo lại")
        parsers = [_PARSE_FIELD.get((cls, n), _PARSE[field.type]) for n, field in fields.items()]
        plan = list(zip(parsers, map(header.index, fields), strict=True))
        for raw in reader:
            if not raw:
                continue  # dòng trống
            where = f"{path.name} dòng {reader.line_num}"
            try:
                row = cls(*[parse(raw[i]) for parse, i in plan])
            except (ValueError, KeyError, IndexError) as e:
                raise ValueError(f"{where}: {problem(raw, header, plan)}") from e
            key = raw[plan[0][1]]
            if key in rows:
                raise ValueError(f"{where}: trùng mã {key}")
            rows[key] = row
    return list(rows.values())


def problem(raw: list[str], header: list[str], plan: list) -> str:
    """Chỉ ra ô bị hỏng của một dòng."""
    for parse, i in plan:
        if i >= len(raw):
            return f"thiếu ô {header[i]}"
        try:
            parse(raw[i])
        except (ValueError, KeyError) as e:
            why = str(e) if "phải là" in str(e) else f"không hợp lệ ({raw[i]!r})"
            return f"{header[i]} {why}"
    return "không đọc được"
