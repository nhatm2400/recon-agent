"""Đọc file xuất từ phần mềm bán hàng, cổng thanh toán và ngân hàng, theo một file ghép cột."""

import csv
import hashlib
import io
import re
import tomllib
import unicodedata
import warnings
import zipfile
from collections import defaultdict
from collections.abc import Callable, Iterator
from datetime import date
from decimal import Decimal
from itertools import pairwise, zip_longest
from pathlib import Path

from openpyxl import load_workbook

from .models import NTH, TRANSFER, BankLine, Order, Settlement, write_csv

warnings.filterwarnings("ignore", module="openpyxl")  # như file thiếu kiểu chữ mặc định
# Với mỗi loại file: các trường phải có, các trường có thể bỏ, và trường ngày.
FIELDS = {
    "orders": ("file ref created customer amount channel status", "", "created"),
    "settlement": ("file txn_id channel ref paid gross payout", "batch_id type fee net", "paid"),
    "bank": ("file booked memo", "line_id amount amount_in amount_out balance", "booked"),
}
SKIP = "skip"
DAY = re.compile(
    r"(?:[\d:]+ )?(?:(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})|(\d{4})[/.-](\d{1,2})[/.-](\d{1,2}))"
    r"(?:[T ,].*)?|(20\d\d)(\d\d)(\d\d)(?:\d{6})?"
)
UNIT = re.compile(r"VND|VNĐ|đồng|[đ₫+\s]", re.IGNORECASE)
# Chấm hay phẩy đều có thể là dấu phân nhóm. Phần lẻ phải bằng 0 vì tiền Việt không có xu, và không
# được có đúng ba số 0: "1250.000" có thể là một triệu hai trăm năm mươi nghìn gõ thiếu dấu.
CENTS = "(?:00?|0{4,})"
MONEY = re.compile(
    rf"(\d{{1,3}}(?:\.\d{{3}})+)(?:,{CENTS})?|(\d{{1,3}}(?:,\d{{3}})+)(?:\.{CENTS})?"
    rf"|(\d+)(?:[.,]{CENTS})?"
)
CODES = {"ref", "txn_id", "batch_id", "line_id"}
SHORTENED = re.compile(r"\d(?:[.,]\d+)?E\+\d+")  # mã 123456789012 thành 1.23457E+11
RESAVE = "hãy mở bằng Excel rồi lưu thành .xlsx không có mật khẩu, hoặc CSV UTF-8"
Rows = Iterator[tuple[int, list[str]]]  # số dòng và các ô


class Skipped(Exception):
    """Dòng này không cần đối soát, kèm lý do."""


def tidy(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split())


def to_date(text: str) -> date:
    """Ngày trước tháng sau, hoặc kiểu 2026-11-05 và 20261105. Có kèm giờ cũng được."""
    if found := DAY.fullmatch(text):
        day, month, year, *iso = found.groups()
        try:
            return date(*map(int, (year, month, day) if year else filter(None, iso)))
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
    amount = int(re.sub(r"[.,]", "", found[found.lastindex]))
    return -amount if set(cell) & set("-(") else amount


def cell_text(value: object) -> str:
    """Ô Excel thành chữ. Excel chỉ giữ 15 chữ số nên số dài hơn thì coi như đã bị rút gọn."""
    if isinstance(value, int | float) and abs(value) >= 10**15:
        return f"{value:E}"
    if isinstance(value, float) and (value := round(value, 2)).is_integer():
        value = int(value)  # ô công thức có khi ra 1485.0000000000002
    return "" if value is None else str(value)


def intact(path: Path, found: Iterator) -> Iterator:
    """File Excel hỏng thì thư viện báo đủ loại lỗi, đổi hết thành một câu người dùng hiểu được."""
    try:
        yield from found
    except Exception as e:
        raise ValueError(f"{path.name}: không đọc được, {RESAVE}") from e


def excel_sheets(path: Path) -> Iterator[tuple[str, Rows]]:
    with path.open("rb") as f:
        for sheet in load_workbook(f, read_only=True, data_only=True):
            sheet.reset_dimensions()  # vài phần mềm ghi sai vùng có dữ liệu
            rows = enumerate(sheet.iter_rows(values_only=True), 1)
            yield sheet.title, intact(path, ((i, list(map(cell_text, row))) for i, row in rows))


def sheets(path: Path) -> Iterator[tuple[str, Rows]]:
    """Từng trang của file Excel, kèm tên. File CSV thì thử từng cách ngăn cột, không có tên."""
    if zipfile.is_zipfile(path):
        yield from intact(path, excel_sheets(path))
        return
    try:
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        text = "<"
    if text.lstrip().startswith("<"):  # file .xls cũ, hoặc trang web được đặt đuôi .xls
        raise ValueError(f"{path.name}: không đọc được, {RESAVE}")
    for mark in ",;\t|":
        rows = csv.reader(io.StringIO(text), delimiter=mark, strict=True)
        yield "", ((rows.line_num, row) for row in rows)


def place(column: str | int, heads: list[str]) -> int | None:
    """Vị trí của cột, theo tên trong dòng tiêu đề hoặc theo số thứ tự đếm từ 1."""
    if isinstance(column, int):
        return column - 1 if 0 < column <= len(heads) else None
    name = tidy(str(column)).casefold()
    return heads.index(name) if heads.count(name) == 1 else None


def table(path: Path, columns: dict[str, str | int]) -> Iterator[tuple[int, dict[str, str]]]:
    """Số dòng và các ô cần lấy. Phía trên dòng tiêu đề có thể có tên ngân hàng, số tài khoản..."""

    def wanted(row: list[str]) -> dict[str, str]:
        return {field: tidy("".join(row[i : i + 1])) for field, i in at.items()}

    untitled = all(isinstance(column, int) for column in columns.values())
    closest, used, number = (list(columns.values()), []), None, 0
    for sheet, rows in sheets(path):
        above, at, early = [], {}, []
        try:
            for number, row in rows:
                if not at:
                    # Tiêu đề có khi gồm hai hàng: "Số tiền" ở trên, "Nợ" và "Có" ở dưới.
                    cells = [tidy(cell) for cell in row]
                    titles = [low or high for low, high in zip_longest(cells, above, fillvalue="")]
                    heads, above = [title.casefold() for title in titles], cells
                    places = {field: place(column, heads) for field, column in columns.items()}
                    missing = [columns[field] for field, i in places.items() if i is None]
                    closest = min(closest, (missing, titles), key=lambda found: len(found[0]))
                    if missing:
                        if untitled:
                            early.append((number, row))
                        continue
                    if used:
                        both = f"trang '{used}' và trang '{sheet}' đều có các cột cần đọc"
                        raise ValueError(f"{path.name}: {both}, hãy gộp lại hoặc xóa bớt một trang")
                    at, used = places, sheet
                    if not untitled:
                        continue
                    # Không có dòng tiêu đề thì mọi dòng đều là dữ liệu, kể cả dòng thiếu ô ở đầu.
                    yield from ((i, wanted(first)) for i, first in early)
                yield number, wanted(row)
        except csv.Error:
            if at:  # đọc tiếp thì nhiều dòng có thể dính thành một
                raise ValueError(f"{path.name} dòng {number + 1}: sai dấu ngoặc kép") from None
        if used == "":  # file CSV chỉ có một cách ngăn cột đúng
            return
    if used is None:
        missing, titles = (", ".join(map(str, filter(None, found))) for found in closest)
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
                check(f"phí của {name}", rate.keys(), "percent" if rate else "", "fixed")
                self.fees[name] = rate and (Decimal(rate["percent"]), int(rate.get("fixed", 0)))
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
            fixed = {field: str(value) for field, value in fixed.items()}  # số, hoặc ngày
            check(f"phần {section}", columns.keys() | fixed.keys(), needed, extra)
            self.values = {tidy(word).casefold(): value for word, value in values.items()}
            self.year_first: dict[str, bool] = {}  # cách viết ngày của từng cột trong file này
            file, before, balances = str(columns.pop("file")), len(found), []
            for number, cells in table(self.folder / file, columns):
                cells |= fixed
                try:
                    if not DAY.fullmatch(cells[day]):
                        raise Skipped("không có ngày")
                    for code in (cells[field] for field in CODES & cells.keys()):
                        if SHORTENED.fullmatch(code):
                            how = "hãy đổi cột này sang kiểu Text trong file gốc rồi xuất lại"
                            raise ValueError(f"Excel đã rút gọn mã thành '{code}', {how}")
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

    def unique(self, code: str, row: tuple | None = None) -> str:
        """Vài dòng có thể chung một mã, như khoản tiền và phí của nó, nên thêm số thứ tự.

        Dòng không có mã thì không có row, khi đó số thứ tự là một phần của mã."""
        rows = self.seen[code]
        if row and row in rows:
            raise ValueError(f"giống hệt một dòng {code} đã đọc")
        rows.append(row)
        return code if len(rows) == 1 else f"{code}{NTH if row else '-'}{len(rows)}"

    def word(self, text: str, allowed: tuple[str, ...]) -> str:
        """Đổi chữ trong file sang chữ chương trình hiểu, theo phần values."""
        value = self.values.get(text.casefold(), text)
        if value == SKIP:
            raise Skipped(f"ghi '{text}'")
        if value not in allowed:
            choices = ", ".join((*allowed, SKIP))
            raise ValueError(f"chưa rõ '{text}' là gì, hãy thêm vào values một trong: {choices}")
        return value

    def day(self, c: dict[str, str], field: str) -> date:
        """Excel máy kiểu Mỹ đọc "05/11/2026" thành ngày 11 tháng 5, còn "13/11/2026" để nguyên."""
        year_first = c[field][:4].isdigit()
        if self.year_first.setdefault(field, year_first) != year_first:
            why = "Excel có thể đã đảo ngày với tháng ở một số ô, hãy xuất lại từ phần mềm gốc"
            raise ValueError(f"ngày '{c[field]}' viết khác kiểu các dòng trên. {why}")
        return to_date(c[field])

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
        created, amount = self.day(c, "created"), to_money(c["amount"])
        return Order(c["ref"], created, c["customer"], amount, channel, status)

    def payment(self, c: dict[str, str]) -> Settlement:
        if "fee" not in c and "net" not in c:
            raise ValueError("cần ghép cột fee, hoặc cột net")
        type_ = self.word(c["type"], ("payment", "refund", "fee")) if "type" in c else "payment"
        channel, txn_id = self.word(c["channel"], tuple(self.fees)), c["txn_id"]
        paid, payout = self.day(c, "paid"), self.day(c, "payout")
        batch = c.get("batch_id") or f"{channel} {payout:%d/%m/%Y}"
        if type_ == "fee":  # cổng trừ thẳng vào lô tiền, có khi không ghi mã nào
            amounts = (to_money(c.get(name) or "0") for name in ("net", "fee", "gross"))
            fee = abs(next(filter(None, amounts), 0))
            if txn_id:
                code = self.unique(txn_id, (type_, paid, fee))
            else:
                code = self.unique(f"PHI-{paid:%y%m%d}-{payout:%y%m%d}-{fee}")
            ids = code, batch, channel, c["ref"] or code
            return Settlement(*ids, type_, paid, 0, fee, -fee, payout, 0)
        if not txn_id:
            raise ValueError("thiếu mã giao dịch")
        gross, agreed = to_money(c["gross"]), 0
        if type_ == "refund" or gross < 0:  # có cổng ghi số tiền hoàn là số dương
            type_, gross = "refund", -abs(gross)
        fee = abs(to_money(c["fee"] or "0")) if "fee" in c else None
        net = to_money(c["net"]) if "net" in c else gross - fee
        if type_ == "refund":
            net = -abs(net)
        if fee is None:
            fee = gross - net
        if type_ == "payment":
            # Không khai phí theo hợp đồng thì coi phí cổng thu là đúng.
            percent, fixed = self.fees[channel] or (Decimal(0), fee)
            agreed = int(percent * gross / 100 + fixed + Decimal("0.5"))
            if abs(fee - agreed) <= 1:  # mỗi cổng làm tròn một kiểu
                agreed = fee
        txn_id = self.unique(txn_id, (type_, paid, gross))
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
        row = self.day(c, "booked"), amount, c["memo"]
        if c.get("line_id"):
            return BankLine(self.unique(c["line_id"], row), *row)
        # Mã theo nội dung, để lần sau xuất lại file thì vẫn là mã cũ.
        mark = "S" + hashlib.sha256("{} {} {}".format(*row).encode()).hexdigest()[:10].upper()
        return BankLine(self.unique(mark), *row)

    def save(self, data: Path) -> None:
        data.mkdir(parents=True, exist_ok=True)
        write_csv(data / "orders.csv", self.orders, Order)
        write_csv(data / "settlement.csv", self.settlement, Settlement)
        write_csv(data / "bank.csv", self.bank, BankLine)
