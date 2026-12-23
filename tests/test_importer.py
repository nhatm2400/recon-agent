"""Đọc file xuất từ hệ thống khác: đọc đúng, còn chỗ nào không chắc thì phải dừng và nói rõ."""

import csv
import shutil
import sys
import zipfile
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path

import pytest
from openpyxl import Workbook

from recon import __main__ as cli
from recon.generate import Generator
from recon.importer import DAY, MONEY, Importer, cell_text, to_date, to_money
from recon.server import load_book

EXAMPLE = Path("vi-du")


def example(tmp_path, *changes):
    """Bản sao của bộ file mẫu, mỗi thay đổi gồm tên file, chữ cũ và chữ mới."""
    folder = shutil.copytree(EXAMPLE, tmp_path / "vi-du")
    for name, old, new in changes:
        text = (folder / name).read_text(encoding="utf-8")
        assert old in text
        (folder / name).write_text(text.replace(old, new), encoding="utf-8")
    return Importer(folder / "nhap.toml")


@pytest.mark.parametrize(
    "text",
    ["5/11/2026", "05-11-2026 23:10", "10:02:11 05/11/2026", "2026-11-05T08:00:00+07:00"]
    + ["20261105", "20261105091422"],
)
def test_dates_are_read_day_first(text):
    assert to_date(text) == date(2026, 11, 5)


@pytest.mark.parametrize("text", ["", "05/11/26", "31/02/2026", "11/23/2026", "đến 05/11/2026"])
def test_unclear_dates_are_refused(text):
    with pytest.raises(ValueError, match="không đọc được ngày"):
        to_date(text)


@pytest.mark.parametrize(
    ("text", "amount"),
    [
        ("1250000", 1_250_000),
        ("1.250.000 đ", 1_250_000),
        ("1,250,000.00 VND", 1_250_000),
        ("1.250.000,00₫", 1_250_000),
        ("1250000.00000", 1_250_000),
        ("+50.000", 50_000),
        ("-50000", -50_000),
        ("(50,000)", -50_000),
        ("50.000-", -50_000),
        ("0", 0),
        ("-", 0),
    ],
)
def test_money_is_read_with_either_separator(text, amount):
    assert to_money(text) == amount


@pytest.mark.parametrize(
    "text",
    ["", "12.5", "1250.75", "1.25E+06", "1,250.000", "1250.000", "1.250.00", "12,50,000", "5k"],
)
def test_unclear_amounts_are_refused(text):
    with pytest.raises(ValueError, match="không đọc được số tiền"):
        to_money(text)


def export(path, mark, title, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        out = csv.writer(f, delimiter=mark)
        out.writerows([["CÔNG TY MẪU"], [], title, *rows, ["Tổng cộng"]])


@pytest.mark.parametrize("newest_first", [False, True])
def test_a_foreign_file_gives_back_the_same_records(tmp_path, newest_first):
    """Xuất dữ liệu giả ra kiểu file của hệ thống khác rồi đọc lại."""
    g = Generator(3000, 3).run()
    mark, dot, day = (";", ".", "%d/%m/%Y 08:30") if newest_first else (",", ",", "%Y-%m-%d")

    def money(amount):
        return f"{amount:,} đ".replace(",", dot)

    ways, states = {"transfer": "Chuyển khoản"}, {"paid": "Đã trả", "refunded": "Đã hoàn"}
    export(
        tmp_path / "don.csv",
        mark,
        ["Khách", "Mã", "Ngày", "Tiền", "Kênh", "Tình trạng"],
        [
            (o.customer, o.ref, f"{o.created:{day}}", money(o.amount))
            + (ways.get(o.channel, o.channel), states[o.status])
            for o in g.orders
        ],
    )
    export(
        tmp_path / "cong.csv",
        mark,
        ["Mã GD", "Mã lô", "Cổng", "Mã đơn", "Ngày", "Tiền", "Phí", "Ngày về"],
        [
            (s.txn_id, s.batch_id, s.channel, s.ref, f"{s.paid:{day}}")
            + (money(s.gross), money(s.fee), f"{s.payout:{day}}")
            for s in g.settlement
        ],
    )
    balance, rows = 10**9, []
    for b in g.bank:
        balance += b.amount
        sides = (money(-b.amount), "") if b.amount < 0 else ("", money(b.amount))
        rows.append((b.line_id, f"{b.booked:{day}}", *sides, money(balance), b.memo))
    export(
        tmp_path / "sao-ke.csv",
        mark,
        ["Bút toán", "Ngày", "Nợ", "Có", "Số dư", "Nội dung"],
        rows[::-1] if newest_first else rows,
    )
    (tmp_path / "nhap.toml").write_text(
        """
        orders = { file = "don.csv", ref = "mã", created = "ngày", customer = "KHÁCH", \
            amount = "Tiền", channel = "Kênh", status = "Tình trạng", \
            values = { "chuyển khoản" = "transfer", "Đã trả" = "paid", "Đã hoàn" = "refunded" } }
        settlement = { file = "cong.csv", txn_id = "Mã GD", batch_id = "Mã lô", channel = "Cổng", \
            ref = "Mã đơn", paid = "Ngày", gross = "Tiền", fee = "Phí", payout = "Ngày về" }
        bank = { file = "sao-ke.csv", line_id = "Bút toán", booked = "Ngày", amount_in = "Có", \
            amount_out = "Nợ", balance = "Số dư", memo = "Nội dung" }
        fees = { gate_a = { percent = 2.2 }, gate_b = { percent = 1.5 } }
        """,
        encoding="utf-8",
    )
    found = Importer(tmp_path / "nhap.toml")
    assert found.orders == g.orders
    assert found.settlement == g.settlement
    assert found.bank == g.bank[:: -1 if newest_first else 1]
    assert [len(rows) for rows in found.skipped.values()] == [1, 1, 1]


def test_the_example_files_work_from_the_command_line(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys.stdout, "reconfigure", lambda **_: None, raising=False)
    monkeypatch.setattr(sys.stderr, "reconfigure", lambda **_: None, raising=False)

    def recon(*args):
        monkeypatch.setattr(sys, "argv", ["recon", *map(str, args)])
        cli.main()
        return capsys.readouterr().out

    data = tmp_path / "data"
    said = recon("import", EXAMPLE / "nhap.toml", "--data", data)
    assert "9 đơn, 5 giao dịch qua cổng, 10 dòng sao kê" in said
    assert "don-hang.csv: bỏ 1 dòng ghi 'Thu hộ' (dòng 13)" in said
    book = load_book(data, "")
    assert {p.ref: p.label for p in book.proposals()} == {
        "DH-2042": "wrong_ref",
        "DH-2043": "unknown",  # còn chờ mô hình đọc "chong ha tra tien ao len"
        "DH-2044": "missing_record",
        "DH-2046": "fee_mismatch",
        "DH-2050": "duplicate",
    }
    assert [text for text in book.unread().values()] == ["chong ha tra tien ao len"]
    with pytest.raises(SystemExit, match="không có đáp án"):
        recon("run", "--data", data)
    recon("generate", "--n", "50", "--data", tmp_path)
    with pytest.raises(SystemExit, match="đang có dữ liệu giả"):
        recon("import", EXAMPLE / "nhap.toml", "--data", tmp_path)


def stripe(rows):
    """docs.stripe.com/reports/report-types/payout-reconciliation"""
    columns = {
        "batch_id": "automatic_payout_id",
        "payout": "automatic_payout_effective_at",
        "txn_id": "balance_transaction_id",
        "paid": "created",
        "ref": "order_id",
        "type": "reporting_category",
        "gross": "gross",
        "fee": "fee",
        "net": "net",
    }
    lines = [
        (s.batch_id, f"{s.payout} 00:00:00", s.txn_id, f"{s.paid} 08:30:15", s.ref)
        + ("charge" if s.gross > 0 else "refund", s.gross, s.fee, s.net)
        for s in rows
    ]
    return [columns.values(), *lines], columns, {"charge": "payment"}


def antom(rows):
    """docs.antom.com/ac/reconcile/settlement_details: có dòng phí riêng, và <END> ở cuối."""
    columns = {
        "batch_id": "settlementBatchId",
        "txn_id": "transactionId",
        "ref": "referenceTransactionId",
        "type": "transactionType",
        "paid": "transactionCreationTime",
        "gross": "transactionAmountValue",
        "net": "settlementAmountValue",
        "payout": "settlementInitiatedDate",
    }
    lines = [
        (s.batch_id, s.txn_id, s.ref, "PAYMENT" if s.gross > 0 else "REFUND")
        + (f"{s.paid}T08:30:15+07:00", s.gross, s.net, f"{s.payout}T02:00:00+07:00")
        for s in rows
    ]
    batch, *_, day, _, _, payout = lines[0]
    fee = (batch, "", "", "SETTLEMENT_FEE", day, "", -5500, payout)
    values = {"PAYMENT": "payment", "REFUND": "refund", "SETTLEMENT_FEE": "fee"}
    return [columns.values(), *lines, fee, fee, ["<END>"]], columns, values


def two_c_two_p(rows):
    """developer.2c2p.com/docs/batch-services-reconcile-report-non-ipp: không có dòng tiêu đề, dòng
    đầu là tổng, tiền hoàn ghi số dương, phí và thuế của phí nằm ở hai cột."""
    columns = {"batch_id": 1, "payout": 6, "paid": 8, "ref": 13, "type": 15}
    columns |= {"gross": 18, "net": 30, "txn_id": 45}

    def line(kind, cells):
        return [kind if i == 3 else cells.get(i, "") for i in range(1, 68)]

    first = rows[0]
    lines = [line("H", {1: first.batch_id, 6: "14/05/2026", 8: "22/06/2026", 15: "000", 18: 1.5})]
    for s in rows:
        cells = {1: s.batch_id, 6: f"{s.payout:%d/%m/%Y}", 8: f"{s.paid:%d/%m/%Y}", 13: s.ref}
        cells |= {15: "001" if s.gross > 0 else "005", 18: f"{abs(s.gross)}.00000"}
        cells |= {21: f"{s.fee - 100}.00000", 22: "100.00000", 30: f"{abs(s.net)}.00000"}
        lines.append(line("D", cells | {45: s.txn_id}))
    return lines, columns, {"000": "skip", "001": "payment", "005": "refund"}


@pytest.mark.parametrize("layout", [stripe, antom, two_c_two_p])
def test_settlement_files_as_real_gateways_document_them(tmp_path, layout):
    """Tên cột, cách viết ngày và số tiền theo tài liệu công khai của cổng, còn số liệu là giả."""
    rows = [s for s in Generator(2000, 4).run().settlement if s.channel == "gate_a"]
    lines, columns, values = layout(rows)
    folder = shutil.copytree(EXAMPLE, tmp_path / "vi-du")
    with (folder / "quyet-toan.csv").open("w", encoding="utf-8", newline="") as f:
        csv.writer(f).writerows(lines)
    config = folder / "nhap.toml"
    text = config.read_text(encoding="utf-8")
    mapping = {"file": "quyet-toan.csv", **columns}
    config.write_text(
        text[: text.index("\n[settlement]")]
        + "\n[settlement]\nfixed = { channel = 'Ví A' }\n"
        + "".join(f"{field} = {column!r}\n" for field, column in mapping.items())
        + "[settlement.values]\n"
        + "".join(f"{word} = {value!r}\n" for word, value in values.items())
        + "[fees]\n'Ví A' = { percent = 2.2 }\n"
        + text[text.index("[bank]") :],
        encoding="utf-8",
    )
    found = Importer(config).settlement
    assert [replace(s, channel="gate_a") for s in found if s.type != "fee"] == rows
    fees = [(s.txn_id, s.batch_id, s.net) for s in found if s.type == "fee"]
    first = rows[0]
    code = f"PHI-{first.paid:%y%m%d}-{first.payout:%y%m%d}-5500"
    expected = [(code, first.batch_id, -5500), (f"{code}-2", first.batch_id, -5500)]
    assert fees == (expected if layout is antom else [])


def test_the_sign_and_the_fee_of_odd_payments(tmp_path):
    changes = [
        ("quyet-toan.csv", "890.000;16.020;873.980", "-890.000;0;-890.000"),  # đảo giao dịch
        ("quyet-toan.csv", "275.000;4.125;270.875", "1.000;1.650;-650"),  # phí lớn hơn số tiền
        ("nhap.toml", "{ percent = 1.5, fixed = 0 }", "{}"),  # không khai phí theo hợp đồng
    ]
    _, back, tiny, *_ = example(tmp_path, *changes).settlement
    assert (back.type, back.gross, back.net, back.agreed) == ("refund", -890_000, -890_000, 0)
    assert (tiny.gross, tiny.fee, tiny.net, tiny.agreed) == (1000, 1650, -650, 1650)


def to_excel(path, twice=False):
    """Bản .xlsx của một file mẫu: ngày là ô ngày, tiền và mã toàn số là ô số, trang đầu là bìa."""
    text = path.read_text(encoding="utf-8")
    book = Workbook()
    book.active.append(["BÁO CÁO"])
    sheet = book.create_sheet("Chi tiết")
    for row in csv.reader(text.splitlines(), delimiter=";" if ";;" in text else ","):
        typed = [to_money(cell) if MONEY.fullmatch(cell) else cell or None for cell in row]
        sheet.append([to_date(cell) if DAY.fullmatch(str(cell)) else cell for cell in typed])
    if twice:
        book.copy_worksheet(sheet)
    book.save(path.with_suffix(".tmp"))
    # Vài phần mềm ghi vùng có dữ liệu chỉ là ô A1.
    with zipfile.ZipFile(path.with_suffix(".tmp")) as old:
        with zipfile.ZipFile(path.with_suffix(".xlsx"), "w") as new:
            for name in old.namelist():
                part = old.read(name)
                if name.endswith("sheet2.xml"):
                    size = f'<dimension ref="{sheet.dimensions}"'.encode()
                    assert size in part
                    part = part.replace(size, b'<dimension ref="A1"')
                new.writestr(name, part)


def test_excel_files_give_the_same_records(tmp_path):
    whole = example(tmp_path)
    for path in whole.folder.glob("*.csv"):
        to_excel(path)
    config = whole.folder / "nhap.toml"
    text = config.read_text(encoding="utf-8")
    config.write_text(text.replace(".csv", ".xlsx"), encoding="utf-8")
    found = Importer(config)
    assert found.orders == whole.orders
    assert found.settlement == whole.settlement
    assert found.bank == whole.bank
    assert list(found.skipped.values()) == list(whole.skipped.values())  # đúng cả số dòng

    to_excel(whole.folder / "sao-ke.csv", twice=True)
    with pytest.raises(ValueError, match="trang 'Chi tiết' và trang 'Chi tiết Copy' đều có"):
        Importer(config)


def test_a_broken_excel_file_is_refused(tmp_path):
    folder = example(tmp_path).folder
    to_excel(folder / "sao-ke.csv")
    raw = (folder / "sao-ke.xlsx").read_bytes()
    middle = raw.index(b"sheet2.xml") + 200
    for broken in (raw[:-900], raw[:middle] + b"?????" + raw[middle + 5 :], b"<table><tr><td>"):
        (folder / "sao-ke.csv").write_bytes(broken)
        with pytest.raises(ValueError, match="sao-ke.csv: không đọc được, hãy mở bằng Excel"):
            Importer(folder / "nhap.toml")


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (None, ""),
        (1_250_000.0, "1250000"),
        (1485.0000000000002, "1485"),
        (12.5, "12.5"),
        (datetime(2026, 11, 5, 9, 14), "2026-11-05 09:14:00"),
        (1234567890123456, "1.234568E+15"),  # Excel đã làm tròn số cuối
    ],
)
def test_excel_cells_become_text(value, text):
    assert cell_text(value) == text


def test_a_gateway_file_may_lack_the_batch_the_type_and_the_net(tmp_path):
    dropped = [("nhap.toml", f"{name} = ", "# ") for name in ("type", "net", "batch_id")]
    whole = example(tmp_path / "a").settlement
    found = example(tmp_path / "b", *dropped).settlement
    batches = ["Ví A 04/11/2026"] * 2 + ["Ví A 05/11/2026"] + ["Ví A 06/11/2026"] * 2
    assert [s.batch_id for s in found] == batches
    assert [s.net for s in found] == [s.net for s in whole]
    assert [s.type for s in found] == [s.type for s in whole]


def test_a_fixed_value_may_be_a_date_or_a_number(tmp_path):
    fixed = 'fixed = { channel = "Ví A", payout = 2026-11-06, fee = 1650 }'
    changes = ('fixed = { channel = "Ví A" }', fixed), ('payout = "', '# "'), ('fee = "', '# "')
    found = example(tmp_path, *(("nhap.toml", *change) for change in changes))
    assert {(s.payout, s.fee) for s in found.settlement} == {(date(2026, 11, 6), 1650)}


def test_the_agreed_fee_may_have_a_fixed_part(tmp_path):
    change = ("nhap.toml", "percent = 1.5, fixed = 0", "percent = 1.1, fixed = 2400")
    rows = example(tmp_path, change).settlement
    # 600.000 x 1,1% + 2.400 = 9.000 đúng bằng phí cổng thu, còn hoàn tiền thì không mất phí.
    assert [s.agreed for s in rows] == [9_000, 12_190, 5_425, 0, 18_900]
    off_by_one = example(tmp_path / "x", ("quyet-toan.csv", ";9.000;591.000", ";8.999;591.001"))
    assert off_by_one.settlement[0].agreed == 8_999  # mỗi cổng làm tròn một kiểu


def test_bank_lines_get_a_stable_code_when_the_file_has_none(tmp_path):
    change = ("nhap.toml", "line_id = ", "# ")
    first = example(tmp_path / "a", change).bank
    more = ("sao-ke.csv", "Số dư đầu kỳ;;;;12.500.000;\n", "")
    assert [b.line_id for b in example(tmp_path / "b", change, more).bank] == [
        b.line_id for b in first
    ]
    twin = ("sao-ke.csv", "LY GIA HUY thanh toan DH2050", "DH2050 Huy ck")
    ids = [b.line_id for b in example(tmp_path / "c", change, twin).bank]
    assert ids[6] == f"{ids[5]}-2" and len(set(ids)) == len(ids)


def test_lines_that_share_a_code_stay_apart(tmp_path):
    shared = ("sao-ke.csv", "FT26310188", "FT26310015")  # phí ghi chung mã với khoản tiền
    ids = [b.line_id for b in example(tmp_path, shared).bank]
    assert ids[7:9] == ["FT26310015", "FT26310015~2"]


@pytest.mark.parametrize(
    ("file", "own", "code", "gone"),
    [
        ("quyet-toan.csv", "4088120004", "4088120003", "4088120003;DH-2047;Thanh toán"),
        ("sao-ke.csv", "FT26310188", "FT26309015", "05/11/2026;FT26309015"),
    ],
)
def test_a_row_has_the_same_key_in_the_next_file(tmp_path, file, own, code, gone):
    """Khoản hoàn ghi chung mã với khoản khách trả, mà file tháng sau chỉ còn khoản hoàn."""
    old = example(tmp_path / "a", (file, own, code), ("nhap.toml", "balance = ", "# "))
    text = (tmp_path / "a/vi-du" / file).read_text(encoding="utf-8")
    line = next(line for line in text.splitlines(keepends=True) if line.startswith(gone))
    more = (file, line, ""), ("nhap.toml", "balance = ", "# ")
    new = example(tmp_path / "b", (file, own, code), *more)
    before, after = ([*found.settlement, *found.bank] for found in (old, new))
    lost = {row.key for row in before} - {row.key for row in after}
    assert len(before) == len(after) + 1 == len({row.key for row in before})
    assert len(lost) == 1 and code in lost.pop()


@pytest.mark.parametrize(
    ("name", "old", "new", "message"),
    [
        (
            "nhap.toml",
            'ref = "Mã đơn hàng"',
            'ref = "Mã đơn"',
            "tên Mã đơn. File có: STT, Mã đơn hàng",
        ),
        ("nhap.toml", 'customer = "Khách hàng"', "customer =", "nhap.toml: .*line 9"),
        ("nhap.toml", 'customer = "Khách hàng"', "", "phần orders: thiếu customer"),
        ("nhap.toml", "customer =", "khach =", "phần orders: không có trường khach"),
        ("nhap.toml", "[bank]", "[ngan-hang]", "không có trường ngan-hang"),
        ("nhap.toml", "{ percent = 1.5, fixed = 0 }", "1.5", "phí của Ví A phải ghi kiểu"),
        ("nhap.toml", "percent = 1.5", 'percent = "1,5%"', "phí của Ví A phải ghi kiểu"),
        ("nhap.toml", '"Thu hộ" = "skip"', "", "don-hang.csv dòng 13: chưa rõ 'Thu hộ' là gì"),
        ("nhap.toml", '"Ví A" = {', '"Ví B" = {', "chưa rõ 'Ví A' là gì"),
        ("nhap.toml", "amount_out =", "# ", "cần ghép cột amount"),
        ("nhap.toml", 'balance = "Số dư"', "balance = 7", "tên 7. File có: Ngày giao dịch"),
        ("don-hang.csv", "2,DH-2042,", "2,DH-2041,", "dòng 7: đơn DH-2041 đã đọc ở trên"),
        ("don-hang.csv", "2,DH-2042,", "2,,", "dòng 7: thiếu mã đơn"),
        ("don-hang.csv", "2,DH-2042,", '2,"1,23457E+11",', "dòng 7: Excel đã rút gọn mã"),
        ("don-hang.csv", "03/11/2026 08:32", "2026-11-03", "dòng 8: ngày .* viết khác kiểu"),
        ("don-hang.csv", '"320,000"', "320.5", "dòng 8: không đọc được số tiền '320.5'"),
        ("don-hang.csv", "03/11/2026 08:32", "31/11/2026", "dòng 8: không đọc được ngày"),
        ("don-hang.csv", "/2026 ", "/26 ", "không đọc được dòng nào"),
        ("don-hang.csv", "Áo len,", '"Áo "len",', "dòng 8: sai dấu ngoặc kép"),
        ("quyet-toan.csv", "4088120001", "", "dòng 3: thiếu mã giao dịch"),
        ("sao-ke.csv", "02/11/2026;FT26306204", ";FT26306204", "dòng 8: số dư không nối tiếp"),
        ("sao-ke.csv", ";11.000;;", ";;11.000;", "dòng 14: số dư không nối tiếp"),
    ],
)
def test_bad_files_stop_with_the_place_and_the_reason(tmp_path, name, old, new, message):
    with pytest.raises(ValueError, match=message):
        example(tmp_path, (name, old, new))


def test_a_header_may_take_two_rows(tmp_path):
    old = "Ngày giao dịch;Số tham chiếu;Ghi nợ;Ghi có;Số dư;Nội dung\n"
    new = "Ngày giao dịch;Số tham chiếu;Số tiền;;Số dư;Nội dung\n;;Ghi nợ;Ghi có;;\n"
    found = example(tmp_path / "a", ("sao-ke.csv", old, new)).bank
    assert found == example(tmp_path / "b").bank


def test_the_same_line_twice_is_refused(tmp_path):
    line = "02/11/2026;FT26306118;;450.000;12.950.000;DH-2041 NGUYEN THI MAI chuyen khoan\n"
    with pytest.raises(ValueError, match="dòng 7: giống hệt một dòng FT26306118 đã đọc"):
        example(tmp_path, ("sao-ke.csv", line, line * 2))


def test_files_that_are_not_utf8_are_refused(tmp_path):
    folder = shutil.copytree(EXAMPLE, tmp_path / "vi-du")
    text = (folder / "don-hang.csv").read_text(encoding="utf-8")
    (folder / "don-hang.csv").write_text(text, encoding="utf-16")
    with pytest.raises(ValueError, match="hoặc CSV UTF-8"):
        Importer(folder / "nhap.toml")


def test_several_files_of_one_kind_are_joined(tmp_path):
    folder = example(tmp_path).folder
    text = (folder / "nhap.toml").read_text(encoding="utf-8")
    first = "[" + text[text.index("[settlement]\n") : text.index("[fees]")].replace("]", "]]", 1)
    second = first.replace("quyet-toan.csv", "vi-b.csv").replace("Ví A", "Ví B")
    text = text.replace(first[1:].replace("]]", "]", 1), f"{first}\n{second}")
    text = text.replace("[fees]", '[fees]\n"Ví B" = { percent = 2 }\n')
    (folder / "nhap.toml").write_text(text, encoding="utf-8")
    rows = (folder / "quyet-toan.csv").read_text(encoding="utf-8").replace("40881", "50991")
    (folder / "vi-b.csv").write_text(rows, encoding="utf-8")
    found = Importer(folder / "nhap.toml").settlement
    assert [s.channel for s in found] == ["Ví A"] * 5 + ["Ví B"] * 5
    assert (found[0].agreed, found[5].agreed) == (9_000, 12_000)
