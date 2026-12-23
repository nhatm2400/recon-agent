"""Ba nguồn dữ liệu và cách đọc chúng. Tiền luôn là số nguyên, đơn vị đồng."""

import csv
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

PERIOD_START = date(2026, 11, 1)
CUTOFF = date(2026, 11, 30)  # sao kê chỉ có giao dịch đến hết ngày này
# Kênh thanh toán và phí theo hợp đồng, phần nghìn. Khách chuyển khoản thẳng thì không mất phí.
TRANSFER = "transfer"
CHANNELS = {"gate_a": 22, "gate_b": 15, TRANSFER: 0}
PAY_DAYS = 2  # khách chuyển khoản ngay trong ngày đặt, hoặc trễ tối đa chừng này ngày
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
    TIMING: "Chờ sao kê kỳ sau",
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


def contract_fee(amount: int, channel: str) -> int:
    return (amount * CHANNELS[channel] + 500) // 1000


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


@dataclass(frozen=True)
class Order:
    ref: str
    created: date
    customer: str
    amount: int
    channel: str  # một trong CHANNELS
    status: str  # paid | refunded

    @property
    def pay_days(self) -> list[date]:
        """Những ngày mà khoản khách chuyển cho đơn này có thể về."""
        return [self.created + timedelta(days=i) for i in range(PAY_DAYS + 1)]


@dataclass(frozen=True)
class Settlement:
    """Một giao dịch trong file quyết toán của cổng. Cổng chuyển tiền gộp theo lô."""

    txn_id: str
    batch_id: str
    channel: str
    ref: str
    type: str  # payment | refund
    paid: date
    gross: int  # âm nếu là hoàn tiền
    fee: int
    net: int
    payout: date  # ngày cổng hẹn chuyển cả lô về ngân hàng


@dataclass(frozen=True)
class BankLine:
    line_id: str
    booked: date
    amount: int  # dương là tiền vào, âm là tiền ra
    memo: str


@dataclass(frozen=True)
class Truth:
    ref: str  # mã đơn hoặc mã lô
    label: str
    hard: bool
    bank_ids: tuple[str, ...]  # các dòng sao kê thật sự thuộc về đơn hoặc lô này


_PARSE = {
    str: str,
    int: int,
    date: date.fromisoformat,
    bool: {"True": True, "False": False}.__getitem__,
    tuple[str, ...]: lambda s: tuple(s.split(";")) if s else (),
}
_ALLOWED = {
    (Order, "status"): {"paid", "refunded"},
    (Order, "channel"): set(CHANNELS),
    (Settlement, "channel"): set(CHANNELS) - {TRANSFER},
    (Settlement, "type"): {"payment", "refund"},
}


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
    rows, seen = [], set()
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        missing = fields.keys() - set(reader.fieldnames or ())
        if missing:
            raise ValueError(f"{path.name}: thiếu cột {', '.join(sorted(missing))}")
        for raw in reader:
            where = f"{path.name} dòng {reader.line_num}"
            try:
                row = cls(**{name: _PARSE[field.type](raw[name]) for name, field in fields.items()})
            except (ValueError, KeyError, TypeError, AttributeError) as e:
                raise ValueError(f"{where}: giá trị không hợp lệ ({e})") from e
            for name in fields:
                allowed = _ALLOWED.get((cls, name))
                if allowed and getattr(row, name) not in allowed:
                    raise ValueError(f"{where}: {name} phải là một trong {sorted(allowed)}")
            key = getattr(row, next(iter(fields)))
            if key in seen:
                raise ValueError(f"{where}: trùng mã {key}")
            seen.add(key)
            rows.append(row)
    return rows
