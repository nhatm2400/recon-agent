"""Test gây lỗi cho sổ duyệt: ngắt giữa chừng, tranh nhau, bấm lại, sửa trộm."""

import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from test_proposals import OTHER_ORDER, make_book, read
from test_recon import BATCH, GATE, ORDER, PAID, PAY, PAYOUT, REF, match

from recon.ledger import Choice, Ledger, Refused
from recon.models import DUPLICATE, MISSING_RECORD, OK, WRONG_REF
from recon.proposals import Book

OTHER = OTHER_ORDER.ref


def make_ledger(tmp_path, *memos, names=("AN",), **data):
    """Mặc định: một đơn của khách An đang chờ tiền, FT0 ghi tên An."""
    book = make_book(tmp_path, *(memos or ("C AN CK",)), **data)
    for line_id, name in zip(list(book.unread()), names, strict=False):
        read(book, line_id, name)
    return Ledger(book, tmp_path / "ledger.db")


def choose(ledger, ref=REF, label=WRONG_REF, bank_id="FT0", note=""):
    return Choice(ref, label, bank_id, note, ledger.digest(ref))


def rows(ledger):
    """(số quyết định, số dòng nhật ký) sau khi đã kiểm cả chuỗi."""
    assert ledger.verify() == []
    return len(ledger.decisions()), len(ledger.audit())


def test_approving_writes_one_decision_and_one_log_line(tmp_path):
    ledger = make_ledger(tmp_path)
    [decision] = ledger.decide([choose(ledger)], " Lan ")
    assert (decision.label, decision.bank_id, decision.actor) == (WRONG_REF, "FT0", "Lan")
    assert ledger.decisions() == {REF: decision}
    assert rows(ledger) == (1, 1)


def test_sending_the_same_approval_again_changes_nothing(tmp_path):
    ledger = make_ledger(tmp_path)
    first = ledger.decide([choose(ledger)], "Lan")
    assert ledger.decide([choose(ledger)], "Lan") == first
    assert rows(ledger) == (1, 1)
    with pytest.raises(Refused, match="đã được Lan duyệt"):
        ledger.decide([choose(ledger)], "Minh")
    with pytest.raises(Refused, match="đã được Lan duyệt"):
        ledger.decide([choose(ledger, label=MISSING_RECORD, bank_id="", note="x")], "Lan")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"ref": "DHKHACXXXX"}, "không phải đơn hay lô đang bị lệch"),
        ({"digest": "cu"}, "đã đổi từ lúc bạn mở"),
        ({"label": DUPLICATE, "bank_id": "", "note": "x"}, "không hợp với số liệu"),
        ({"bank_id": "FT9", "note": "x"}, "không hợp với số liệu"),
        ({"label": MISSING_RECORD, "bank_id": "", "note": " "}, "phải ghi lý do"),
    ],
)
def test_bad_choices_are_refused(tmp_path, change, message):
    ledger = make_ledger(tmp_path)
    with pytest.raises(Refused, match=message):
        ledger.decide([replace(choose(ledger), **change)], "Lan")
    assert rows(ledger) == (0, 0)


def test_a_person_can_overrule_the_proposal_with_a_reason(tmp_path):
    ledger = make_ledger(tmp_path)
    ledger.decide([choose(ledger, label=OK, bank_id="", note="khách trả tiền mặt")], "Lan")
    assert ledger.decisions()[REF].label == OK
    assert '"proposed": ["wrong_ref", "FT0"' in ledger.audit()[0][5]


def test_one_payment_cannot_be_given_to_two_orders(tmp_path):
    both = {"orders": (ORDER, OTHER_ORDER)}
    ledger = make_ledger(tmp_path, **both)
    ledger.decide([choose(ledger, note="đã gọi khách")], "Lan")
    with pytest.raises(Refused, match=f"FT0 đã gắn cho đơn {REF}"):
        ledger.decide([choose(ledger, OTHER, note="đã gọi khách")], "Minh")
    assert rows(ledger) == (1, 1)


def test_a_group_is_written_whole_or_not_at_all(tmp_path):
    both = {"orders": (ORDER, OTHER_ORDER)}
    ledger = make_ledger(tmp_path, **both)
    good, clash = choose(ledger, note="x"), choose(ledger, OTHER, note="x")
    with pytest.raises(Refused, match="FT0 đã gắn"):
        ledger.decide([good, clash], "Lan")
    assert rows(ledger) == (0, 0)
    ledger.decide([good, replace(clash, label=MISSING_RECORD, bank_id="")], "Lan")
    assert rows(ledger) == (2, 2)


def test_many_people_approving_at_once_leave_one_decision(tmp_path):
    ledger = make_ledger(tmp_path)

    def approve(i):
        try:
            return ledger.decide([choose(ledger)], f"người {i}")[0].actor
        except Refused:
            return None

    with ThreadPoolExecutor(8) as pool:
        winners = [w for w in pool.map(approve, range(24)) if w]
    assert len(winners) == 1
    assert ledger.decisions()[REF].actor == winners[0]
    assert rows(ledger) == (1, 1)


KILLED = """
import sys
from pathlib import Path
from test_ledger import make_ledger, choose
import os, sqlite3
import recon.ledger as module

ledger = make_ledger(Path(sys.argv[1]))
real = sqlite3.connect
def connect(*args, **kwargs):
    db = real(*args, **kwargs)
    db.set_trace_callback(lambda sql: os._exit(9) if sql.startswith(sys.argv[2]) else None)
    return db
module.sqlite3.connect = connect
ledger.decide([choose(ledger)], "Lan")
os._exit(7)  # ghi xong nhưng chết trước khi kịp trả lời
"""


@pytest.mark.parametrize(
    ("dies_at", "code", "saved"),
    [
        ("BEGIN", 9, 0),
        ("INSERT INTO audit", 9, 0),
        ("INSERT INTO decisions", 9, 0),
        ("COMMIT", 9, 0),
        ("không bao giờ", 7, 1),
    ],
)
def test_process_killed_while_approving(tmp_path, dies_at, code, saved):
    done = subprocess.run([sys.executable, "-c", KILLED, tmp_path, dies_at], cwd="tests")
    assert done.returncode == code
    ledger = make_ledger(tmp_path)
    assert rows(ledger) == (saved, saved)
    ledger.decide([choose(ledger)], "Lan")  # người duyệt bấm lại
    assert rows(ledger) == (1, 1)


def test_undo_frees_the_payment_and_keeps_the_history(tmp_path):
    ledger = make_ledger(tmp_path)
    ledger.decide([choose(ledger)], "Lan")
    with pytest.raises(Refused, match="tên và lý do"):
        ledger.undo(REF, "Lan", " ")
    ledger.undo(REF, "Lan", "bấm nhầm")
    with pytest.raises(Refused, match="chưa được duyệt"):
        ledger.undo(REF, "Lan", "bấm nhầm")
    assert rows(ledger) == (0, 2)
    ledger.decide([choose(ledger)], "Minh")
    assert rows(ledger) == (1, 3)
    assert [line[3] for line in ledger.audit()] == ["approve", "undo", "approve"]


@pytest.mark.parametrize(
    ("sql", "problem"),
    [
        ("UPDATE audit SET actor = 'Minh' WHERE seq = 1", "dòng 1 đã bị sửa"),
        ("DELETE FROM audit WHERE seq = 2", "dòng 3 đã bị sửa, hoặc mất dòng"),
        ("DELETE FROM audit WHERE seq = 3", "sổ không khớp với nhật ký"),
        ("UPDATE decisions SET label = 'ok'", "sổ không khớp với nhật ký"),
        ("DELETE FROM decisions", "sổ không khớp với nhật ký"),
    ],
)
def test_tampering_is_found(tmp_path, sql, problem):
    ledger = make_ledger(tmp_path)
    ledger.decide([choose(ledger)], "Lan")
    ledger.undo(REF, "Lan", "bấm nhầm")
    ledger.decide([choose(ledger)], "Lan")
    db = sqlite3.connect(ledger.path)
    if "audit" in sql:
        with pytest.raises(sqlite3.DatabaseError, match="chỉ được ghi thêm"):
            db.execute(sql)
        db.executescript("DROP TRIGGER audit_no_update; DROP TRIGGER audit_no_delete;")
    db.execute(sql)
    db.commit()
    db.close()
    assert problem in " ".join(ledger.verify())


def test_any_change_inside_an_approved_batch_is_found(tmp_path):
    """Người duyệt chỉ thấy tổng của lô, nên sổ phải canh cả những giao dịch họ không thấy."""
    rows = [replace(PAY, txn_id=f"GW{i}", ref=f"DHABCDEFG{i}") for i in range(3)]
    orders = [replace(GATE, ref=row.ref) for row in rows]

    def open_with(settlement):
        book = Book(match(orders, settlement, [PAYOUT]), tmp_path / "names-x.jsonl")
        return Ledger(book, tmp_path / "ledger.db")

    ledger = open_with(rows)
    proposal = ledger.book.propose(BATCH)
    ledger.decide([choose(ledger, BATCH, proposal.label, "")], "Lan")
    assert open_with(rows[::-1]).verify() == []  # đổi thứ tự dòng thì không sao
    moved = [replace(rows[0], fee=12_000, net=488_000), replace(rows[1], fee=10_000, net=490_000)]
    assert "số liệu gốc đã đổi" in open_with([*moved, rows[2]]).verify()[0]


def test_a_linked_line_that_changes_is_found(tmp_path):
    """Dòng ghi gần đúng mã thì được gắn dù khác số tiền, nên sổ cũng phải canh cả dòng đó."""
    short = replace(PAID, amount=480_000, memo="CTT DHABCDEFGK")

    def open_with(*bank):
        book = Book(match([ORDER], [], [replace(PAYOUT, memo="LAI"), *bank]), tmp_path / "x")
        return Ledger(book, tmp_path / "ledger.db")

    ledger = open_with(short)
    ledger.decide([choose(ledger, label="amount_mismatch+wrong_ref", bank_id="FT1")], "Lan")
    assert ledger.verify() == []
    for bank in ([], [replace(short, amount=470_000)]):
        assert "số liệu gốc đã đổi" in open_with(*bank).verify()[0]


def test_source_data_changed_after_approval_is_found(tmp_path):
    ledger = make_ledger(tmp_path)
    ledger.decide([choose(ledger)], "Lan")
    (tmp_path / "names-x.jsonl").unlink()
    changed = make_ledger(tmp_path, "C AN CK TIEN AO")
    assert changed.verify() == [f"{REF}: số liệu gốc đã đổi sau khi duyệt."]
