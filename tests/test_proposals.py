import csv
import json
from dataclasses import replace
from pathlib import Path

import pytest
from test_recon import D2, ORDER, PAY, REF

from recon.match import reconcile
from recon.models import MISSING_RECORD, UNKNOWN, WRONG_REF, BankLine
from recon.proposals import Book, is_clear, problem, same_person

OURS = BankLine("FT5", D2, 489_000, "C AN CK TIEN DON HANG")
OTHER_ORDER = replace(ORDER, ref="DHZZZZZZZZ", customer="Trần Thị An")
OTHER_PAY = replace(PAY, txn_id="GW2", ref=OTHER_ORDER.ref)


def make_book(tmp_path, *memos, orders=(ORDER,), settlement=(PAY,)):
    """Mỗi nội dung là một dòng tiền đúng ngày, đúng số của đơn: FT0, FT1..."""
    bank = [replace(OURS, line_id=f"FT{i}", memo=m) for i, m in enumerate(memos)]
    return Book(reconcile(list(orders), list(settlement), bank), tmp_path / "names-x.jsonl")


@pytest.mark.parametrize(
    ("memo", "name", "message"),
    [
        ("HOANG T. AN MUA HANG", "HOANG T. AN", ""),
        ("hoang t. an mua hang", "Hoàng T. An", ""),
        ("CHUYEN HO C AN", "AN", ""),  # chuyển hộ, không phải họ Hồ
        ("MBVCB.12.34.thu trang ck.CT tu 99 LE VAN AN toi 10", "thu trang", ""),
        ("minh la AN nhe", "AN", ""),
        ("CK TIEN HANG", "", ""),
        ("HOANG T. AN MUA HANG", "AN", "còn thiếu chữ 'T'"),
        ("HO AN CK", "AN", "còn thiếu chữ 'HO'"),
        ("AN HOANG TT DON HANG", "AN", "còn thiếu chữ 'HOANG'"),
        ("AN HOANG TT DON HANG", "HOANG AN", "không có trong nội dung"),
        ("C TOAN CK", "AN", "không có trong nội dung"),
    ],
)
def test_names_must_be_copied_as_written(memo, name, message):
    assert problem(memo, name) == "" if not message else message in problem(memo, name)


@pytest.mark.parametrize(
    ("customer", "name", "expected"),
    [
        ("Vũ Thị Phúc", "VU T. PHUC", True),
        ("Vũ Thị Phúc", "PHUC VU", True),
        ("Vũ Thị Phúc", "phuc", True),
        ("Vũ Thị Phúc", "vuthiphuc", True),
        ("Vũ Thị Phúc", "VT PHUC", True),
        ("Nguyễn Văn An", "NG VAN AN", True),
        ("Hồ Thị Hà", "C HA", True),
        ("Trần Thị Ánh Tuyết", "ANH TUYET", True),
        # Các lỗi đo được với Gemini ở seed 11 và 12.
        ("Vũ Thị Phúc", "HOANG T. PHUC", False),
        ("Lê Ngọc Chi", "NGUYEN N. CHI", False),
        ("Phạm Quốc Vy", "AN", False),
        # Trùng họ và tên gọi nhưng khác tên đệm.
        ("Nguyễn Văn An", "NGUYEN M. AN", False),
        ("Trần Minh Hoa", "TRAN T. HOA", False),
        # Chỉ trùng họ hoặc tên đệm.
        ("Phạm Thị Hà", "PHAM", False),
        ("Phạm Ngọc Hà", "NGOC", False),
    ],
)
def test_same_person(customer, name, expected):
    assert same_person(customer, name) == expected


def test_a_title_alone_is_not_a_name():
    assert is_clear("CHI CHI ck tien", "CHI")
    assert not is_clear("CHI ck tien", "CHI")  # chị nào đó, hay khách tên Chi?
    assert not is_clear("ck tien", None)


@pytest.mark.parametrize(
    ("memos", "names", "label", "bank_id"),
    [
        (["C AN CK"], ["AN"], WRONG_REF, "FT0"),
        (["C VY CK"], ["VY"], MISSING_RECORD, ""),
        (["C VY CK", "HOANG T. AN CK"], ["VY", "HOANG T. AN"], MISSING_RECORD, ""),
        (["C VY CK", "NGUYEN V. AN"], ["VY", "NGUYEN V. AN"], WRONG_REF, "FT1"),
        (["C AN CK", "TT DON HANG"], ["AN", ""], WRONG_REF, "FT0"),
        (["C VY CK", "TT DON HANG"], ["VY", ""], UNKNOWN, ""),  # dòng không tên có thể của khách
        (["C AN CK", "NGUYEN V. AN"], ["AN", "NGUYEN V. AN"], UNKNOWN, ""),
        (["C AN CK", "C VY CK"], ["AN"], UNKNOWN, ""),  # chưa đọc hết thì chưa kết luận
    ],
)
def test_code_concludes_from_the_names(tmp_path, memos, names, label, bank_id):
    book = make_book(tmp_path, *memos)
    assert book.submit({f"FT{i}": name for i, name in enumerate(names)}) == {}
    proposal = book.propose(REF)
    assert (proposal.label, proposal.bank_id) == (label, bank_id)


def test_payment_that_fits_two_customers_needs_a_person(tmp_path):
    both = {"orders": (ORDER, OTHER_ORDER), "settlement": (PAY, OTHER_PAY)}
    book = make_book(tmp_path, "C AN CK", **both)
    book.submit({"FT0": "AN"})
    assert {p.ref: p.label for p in book.proposals()} == {REF: UNKNOWN, OTHER_ORDER.ref: UNKNOWN}
    assert OTHER_ORDER.ref in book.propose(REF).reason

    book = make_book(tmp_path / "..", "TRAN T. AN CK", **both)
    book.submit({"FT0": "TRAN T. AN"})
    found = {p.ref: p.label for p in book.proposals()}
    assert found == {REF: MISSING_RECORD, OTHER_ORDER.ref: WRONG_REF}


def test_lines_linked_by_the_rules_are_not_read_again(tmp_path):
    both = {"orders": (ORDER, OTHER_ORDER), "settlement": (PAY, OTHER_PAY)}
    book = make_book(tmp_path, "CTT DHZZZZZZZY", "C VY CK", **both)
    assert [b.line_id for b in book.unread()] == ["FT1"]
    assert book.submit({"FT0": ""}) == {"FT0": "không phải dòng đang cần đọc"}
    book.submit({"FT1": "VY"})
    assert (book.propose(OTHER_ORDER.ref).bank_id, book.propose(REF).label) == (
        "FT0",
        MISSING_RECORD,
    )


def test_names_are_remembered_and_belong_to_one_data_set(tmp_path):
    book = make_book(tmp_path, "C AN CK", "HOANG T. AN")
    assert list(book.submit({"FT0": "an", "FT1": "AN"})) == ["FT1"]
    again = make_book(tmp_path, "C AN CK", "HOANG T. AN")
    assert again.names == {"FT0": "AN"}
    assert [b.line_id for b in again.unread()] == ["FT1"]
    assert again.submit({"FT0": ""}) != {}  # đã đọc rồi thì không sửa được nữa
    with pytest.raises(ValueError, match="bộ dữ liệu khác"):
        make_book(tmp_path)


def test_hand_written_memos_lead_to_the_right_answer(tmp_path):
    """Đọc đúng tên thì code phải kết luận đúng, kể cả với cách viết không có trong bộ sinh."""
    with Path("eval/memos.csv").open(encoding="utf-8", newline="") as f:
        for i, row in enumerate(csv.DictReader(f)):
            order = replace(ORDER, customer=row["customer"])
            (tmp_path / str(i)).mkdir()
            book = make_book(tmp_path / str(i), row["memo"], orders=(order,))
            if book.submit({"FT0": row["name"]}):
                book.save("FT0", None)  # mô hình không nộp được tên hợp lệ
            assert book.propose(REF).label == row["answer"], row


def test_names_file_is_plain_json_lines(tmp_path):
    make_book(tmp_path, "C AN CK").submit({"FT0": "AN"})
    text = (tmp_path / "names-x.jsonl").read_text(encoding="utf-8")
    assert json.loads(text) == {"line_id": "FT0", "name": "AN"}
