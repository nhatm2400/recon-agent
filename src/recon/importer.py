"""Đọc file xuất từ phần mềm bán hàng, cổng thanh toán và ngân hàng, theo một file ghép cột."""

import csv
import hashlib
import io
import re
import tomllib
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Iterator
from datetime import date
from decimal import Decimal
from itertools import pairwise, zip_longest
from pathlib import Path

from .models import TRANSFER, BankLine, Order, Settlement, write_csv

# Với mỗi loại file: các trường phải có, các trường có thể bỏ, và trường ngày.
FIELDS = {
    "orders": ("file ref created customer amount channel status", "", "created"),
    "settlement": ("file txn_id channel ref paid gross fee payout", "batch_id type net", "paid"),
    "bank": ("file booked memo", "line_id amount amount_in amount_out balance", "booked"),
}
SKIP = "skip"
DAY = re.compile(
    r"(?:[\d:]+ )?(?:(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})|(\d{4})[/.-](\d{1,2})[/.-](\d{1,2}))"
    r"(?:[T ,].*)?"
)
UNIT = re.compile(r"VND|VNĐ|đồng|[đ₫+\s]", re.IGNORECASE)
# Chấm hay phẩy đều có thể là dấu phân nhóm. Phần lẻ phải bằng 0 vì tiền Việt không có xu.
MONEY = re.compile(r"(\d{1,3}(?:\.\d{3})+|\d{1,3}(?:,\d{3})+|\d+)(?:[.,]0{1,2})?")


class Skipped(Exception):
    """Dòng này không cần đối soát, kèm lý do."""


def tidy(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split())


def to_date(text: str) -> date:
    """Ngày trước tháng sau, hoặc kiểu 2026-11-05. Có kèm giờ cũng được."""
    if found := DAY.fullmatch(text):
        day, month, year, *iso = found.groups()
        try:
            return date(*map(int, (year, month, day) if year else iso))
        except ValueError:
            pass
    raise ValueError(f"không đọc được ngày '{text}'")


def to_money(text: str) -> int:
    """Đọc được "1.250.000 đ", "1,250,000.00", "(50,000)" và "-50000"."""
    cell = UNIT.sub("", text)
    if cell == "-":  # Excel hiện số 0 kiểu kế toán bằng một gạch
        return 0
    if not (found := MONEY.fullmatch(cell.strip("-()"))):
        raise ValueError(f"không đọc được số tiền '{text}'")
    amount = int(re.sub(r"[.,]", "", found[1]))
    return -amount if set(cell) & set("-(") else amount


def table(path: Path, columns: dict[str, str]) -> Iterator[tuple[int, dict[str, str]]]:
    """Số dòng và các ô cần lấy. Phía trên dòng tiêu đề có thể có tên ngân hàng, số tài khoản..."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{path.name}: hãy mở bằng Excel rồi lưu thành kiểu CSV UTF-8") from None
    names = {field: tidy(name).casefold() for field, name in columns.items()}
    closest, at = (list(columns.values()), []), {}
    for mark in ",;\t":
        rows, above = csv.reader(io.StringIO(text), delimiter=mark, strict=True), []
        try:
            for row in rows:
                if at:
                    cells = {field: tidy("".join(row[i : i + 1])) for field, i in at.items()}
                    yield rows.line_num, cells
                    continue
                # Tiêu đề có khi gồm hai hàng: "Số tiền" ở trên, "Nợ" và "Có" ở dưới.
                cells = [tidy(cell) for cell in row]
                titles = [low or high for low, high in zip_longest(cells, above, fillvalue="")]
                heads, above = [title.casefold() for title in titles], cells
                missing = [columns[f] for f, name in names.items() if heads.count(name) != 1]
                closest = min(closest, (missing, titles), key=lambda found: len(found[0]))
                if not missing:
                    at = {field: heads.index(name) for field, name in names.items()}
        except csv.Error:
            if at:  # đọc tiếp thì nhiều dòng có thể dính thành một
                raise ValueError(f"{path.name} dòng {rows.line_num}: sai dấu ngoặc kép") from None
        if at:
            return
    missing, titles = (", ".join(filter(None, found)) for found in closest)
    raise ValueError(f"{path.name}: không có, hoặc có hai cột tên {missing}. File có: {titles}")


def check(where: str, given: set[str], needed: str, extra: str = "") -> None:
    if unknown := given - set(f"{needed} {extra}".split()):
        raise ValueError(f"{where}: không có trường {', '.join(sorted(unknown))}")
    if missing := set(needed.split()) - given:
        raise ValueError(f"{where}: thiếu {', '.join(sorted(missing))}")


def check_balance(file: str, rows: list[tuple[int, int, int]]) -> None:
    """Số dư phải nối tiếp nhau, dù sao kê xếp từ cũ đến mới hay ngược lại."""
    pairs = list(pairwise(rows))
    older_first = [now for then, now in pairs if then[2] + now[1] != now[2]]
    newer_first = [now for then, now in pairs if now[2] + then[1] != then[2]]
    if broken := min(older_first, newer_first, key=len):
        raise ValueError(f"{file} dòng {broken[0][0]}: số dư không nối tiếp dòng trước")


class Importer:
    """Đọc xong thì có orders, settlement, bank; dòng bị bỏ nằm ở skipped, theo file và lý do."""

    def __init__(self, path: Path):
        try:
            config = tomllib.loads(path.read_text(encoding="utf-8-sig"), parse_float=Decimal)
        except ValueError as e:
            raise ValueError(f"{path.name}: {e}") from None
        check(path.name, config.keys(), "orders bank", "settlement fees")
        self.folder, self.config, self.fees = path.parent, config, {}
        for name, rate in config.get("fees", {}).items():
            try:
                check(f"phí của {name}", rate.keys(), "percent", "fixed")
                self.fees[name] = Decimal(rate["percent"]), int(rate.get("fixed", 0))
            except (AttributeError, ArithmeticError):
                example = "{ percent = 2.2, fixed = 1650 }"
                raise ValueError(f"phí của {name} phải ghi kiểu {example}") from None
        self.skipped: dict[tuple[str, str], list[int]] = defaultdict(list)
        self.orders = self.read("orders", self.order)
        self.settlement = self.read("settlement", self.payment)
        self.bank = self.read("bank", self.line)

    def read(self, section: str, make: Callable[[dict[str, str]], object]) -> list:
        needed, extra, day = FIELDS[section]
        self.seen = defaultdict(list)  # các dòng đã đọc, theo mã
        sources, found = self.config.get(section, []), []
        for source in sources if isinstance(sources, list) else [sources]:
            columns = dict(source)
            fixed, values = columns.pop("fixed", {}), columns.pop("values", {})
            check(f"phần {section}", columns.keys() | fixed.keys(), needed, extra)
            self.values = {tidy(word).casefold(): value for word, value in values.items()}
            file, before, balances = columns.pop("file"), len(found), []
            for number, cells in table(self.folder / file, columns):
                cells |= fixed
                try:
                    if not DAY.fullmatch(cells[day]):
                        raise Skipped("không có ngày")
                    found.append(make(cells))
                    if "balance" in cells:
                        balances.append((number, found[-1].amount, to_money(cells["balance"])))
                except Skipped as e:
                    self.skipped[file, str(e)].append(number)
                except ValueError as e:
                    raise ValueError(f"{file} dòng {number}: {e}") from None
            if len(found) == before:
                raise ValueError(f"{file}: không đọc được dòng nào, hãy xem lại cột ngày")
            check_balance(file, balances)
        return found

    def unique(self, ref: str, row: tuple) -> str:
        """Vài dòng có thể chung một mã, như khoản tiền và phí của nó, nên thêm số thứ tự."""
        if row in self.seen[ref]:
            raise ValueError(f"giống hệt một dòng {ref} đã đọc")
        self.seen[ref].append(row)
        return ref if len(self.seen[ref]) == 1 else f"{ref}-{len(self.seen[ref])}"

    def word(self, text: str, allowed: tuple[str, ...]) -> str:
        """Đổi chữ trong file sang chữ chương trình hiểu, theo phần values."""
        value = self.values.get(text.casefold(), text)
        if value == SKIP:
            raise Skipped(f"ghi '{text}'")
        if value not in allowed:
            choices = ", ".join((*allowed, SKIP))
            raise ValueError(f"chưa rõ '{text}' là gì, hãy thêm vào values một trong: {choices}")
        return value

    def order(self, c: dict[str, str]) -> Order:
        if not c["ref"]:
            raise ValueError("thiếu mã đơn")
        # Nhiều phần mềm ghi mỗi món hàng một dòng, lặp lại hoặc bỏ trống thông tin của đơn.
        if first := self.seen[c["ref"]]:
            if all(text in ("", first[0].get(field)) for field, text in c.items()):
                raise Skipped("thêm món hàng của đơn đã đọc")
            raise ValueError(f"đơn {c['ref']} đã đọc ở trên nhưng thông tin khác")
        first.append(c)
        channel = self.word(c["channel"], (TRANSFER, *self.fees))
        status = self.word(c["status"], ("paid", "refunded"))
        created, amount = to_date(c["created"]), to_money(c["amount"])
        return Order(c["ref"], created, c["customer"], amount, channel, status)

    def payment(self, c: dict[str, str]) -> Settlement:
        if not c["txn_id"]:
            raise ValueError("thiếu mã giao dịch")
        channel = self.word(c["channel"], tuple(self.fees))
        gross, fee = to_money(c["gross"]), abs(to_money(c["fee"] or "0"))
        type_ = "payment" if gross > 0 else "refund"
        if "type" in c:
            type_ = self.word(c["type"], ("payment", "refund"))
        sign = 1 if type_ == "payment" else -1
        gross = sign * abs(gross)
        net = sign * abs(to_money(c["net"])) if "net" in c else gross - fee
        agreed = 0
        if type_ == "payment":
            percent, fixed = self.fees[channel]
            agreed = int(percent * gross / 100 + fixed + Decimal("0.5"))
            if abs(fee - agreed) <= 1:  # mỗi cổng làm tròn một kiểu
                agreed = fee
        paid, payout = to_date(c["paid"]), to_date(c["payout"])
        batch = c.get("batch_id") or f"{channel} {payout:%d/%m/%Y}"
        txn_id = self.unique(c["txn_id"], (type_, paid, gross))
        ids = txn_id, batch, channel, c["ref"] or txn_id
        return Settlement(*ids, type_, paid, gross, fee, net, payout, agreed)

    def line(self, c: dict[str, str]) -> BankLine:
        if "amount" in c:
            amount = to_money(c["amount"] or "0")
        elif "amount_in" in c and "amount_out" in c:
            came, went = (to_money(c[name] or "0") for name in ("amount_in", "amount_out"))
            amount = abs(came) - abs(went)
        else:
            raise ValueError("cần ghép cột amount, hoặc cả hai cột amount_in và amount_out")
        if not amount:
            raise Skipped("không có tiền vào hay ra")
        row = to_date(c["booked"]), amount, c["memo"]
        if c.get("line_id"):
            return BankLine(self.unique(c["line_id"], row), *row)
        # Mã theo nội dung, để lần sau xuất lại file thì vẫn là mã cũ.
        mark = "S" + hashlib.sha256("{} {} {}".format(*row).encode()).hexdigest()[:10].upper()
        return BankLine(self.unique(mark, (len(self.seen[mark]),)), *row)

    def save(self, data: Path) -> None:
        data.mkdir(parents=True, exist_ok=True)
        write_csv(data / "orders.csv", self.orders, Order)
        write_csv(data / "settlement.csv", self.settlement, Settlement)
        write_csv(data / "bank.csv", self.bank, BankLine)
