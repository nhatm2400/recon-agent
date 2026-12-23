"""Ba nguồn dữ liệu và cách đọc chúng. Tiền luôn là số nguyên, đơn vị đồng."""

import csv
import unicodedata
from dataclasses import dataclass
from datetime import date
from pathlib import Path

PERIOD_START = date(2026, 11, 1)
CUTOFF = date(2026, 11, 30)  # sao kê chỉ có giao dịch đến hết ngày này
FEE_PERMILLE = 22  # phí cổng theo hợp đồng: 2,2%

OK = "ok"
FEE_MISMATCH = "fee_mismatch"
TIMING = "timing"
DUPLICATE = "duplicate"
REFUND_UNRECORDED = "refund_unrecorded"
MISSING_RECORD = "missing_record"
WRONG_REF = "wrong_ref"
UNKNOWN = "unknown"  # không đủ căn cứ, chuyển người xử lý
KINDS = (FEE_MISMATCH, TIMING, DUPLICATE, REFUND_UNRECORDED, MISSING_RECORD, WRONG_REF)

# Việc cần làm do code quyết định theo loại lệch, mô hình không tự nghĩ ra hành động.
ACTIONS = {
    FEE_MISMATCH: "Khiếu nại phí với cổng thanh toán",
    TIMING: "Chờ sao kê kỳ sau",
    DUPLICATE: "Tạo yêu cầu hoàn khoản trả thừa",
    REFUND_UNRECORDED: "Cập nhật đơn thành đã hoàn tiền",
    MISSING_RECORD: "Tra soát với cổng hoặc ngân hàng",
    WRONG_REF: "Gắn dòng sao kê vào đơn",
    UNKNOWN: "Chuyển người xử lý",
}


def contract_fee(amount: int) -> int:
    return (amount * FEE_PERMILLE + 500) // 1000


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
    status: str  # paid | refunded


@dataclass(frozen=True)
class Settlement:
    txn_id: str
    ref: str
    type: str  # payment | refund
    paid: date
    gross: int  # âm nếu là hoàn tiền
    fee: int
    net: int
    payout: date  # ngày cổng hẹn chuyển tiền về ngân hàng


@dataclass(frozen=True)
class BankLine:
    line_id: str
    booked: date
    amount: int  # dương là tiền vào, âm là tiền ra
    memo: str


@dataclass(frozen=True)
class Truth:
    ref: str
    label: str
    hard: bool
    bank_ids: tuple[str, ...]  # các dòng sao kê thật sự thuộc về đơn này


_PARSE = {
    str: str,
    int: int,
    date: date.fromisoformat,
    bool: {"True": True, "False": False}.__getitem__,
    tuple[str, ...]: lambda s: tuple(s.split(";")) if s else (),
}
_ALLOWED = {(Order, "status"): {"paid", "refunded"}, (Settlement, "type"): {"payment", "refund"}}


def write_csv(path: Path, rows: list) -> None:
    with path.open("w", encoding="utf-8", newline="") as f:
        out = csv.writer(f)
        out.writerow(rows[0].__dataclass_fields__)
        for row in rows:
            values = [getattr(row, name) for name in row.__dataclass_fields__]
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
