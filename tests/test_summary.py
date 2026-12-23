import random
from dataclasses import replace

import pytest
from test_ledger import choose, make_ledger
from test_recon import BATCH, D2, D4, GATE, ORDER, PAID, PAY, PAYOUT, REF, REFUND, match

from recon.generate import Generator
from recon.ledger import Decision, Ledger
from recon.models import Carried
from recon.proposals import Book
from recon.summary import Summary, gaps


def explained(summary, decisions=None):
    """Từng dòng của bảng, sau khi đã kiểm là cộng lại đúng bằng tổng sao kê."""
    report = summary.report(decisions or {})
    assert report["total"] == report["statement"]
    return {key: (count, amount) for key, count, amount in report["rows"]}


@pytest.mark.parametrize("seed", range(5))
def test_every_dong_is_explained(seed, tmp_path):
    """Bảng cộng từng case, còn tổng sao kê cộng thẳng từ file: thiếu hay đếm trùng là lệch ngay."""
    g = Generator(3000, seed).run()
    book = Book(g.result(), tmp_path / "names-x.jsonl")
    summary, rng = Summary(book), random.Random(seed)
    explained(summary)
    decisions, used = {}, {""}
    for ref in book.cases:  # người duyệt chọn gì cũng không được làm mất tiền khỏi bảng
        by_hand = ((book.linking(ref, i), i) for i in rng.sample(sorted(book.result.by_id), 9))
        label, bank_id = rng.choice([*book.options(ref), *(c for c in by_hand if c[0])])
        if rng.random() < 0.6 and (not bank_id or bank_id not in used):
            used.add(bank_id)
            decisions[ref] = Decision(ref, label, bank_id)
    explained(summary, decisions)


def book_of(tmp_path, order, settlement=(), bank=()):
    return Book(match([order], list(settlement), list(bank)), tmp_path / "names-x.jsonl")


@pytest.mark.parametrize(
    ("order", "settlement", "bank", "label", "expected"),
    [
        (GATE, [replace(PAY, fee=16_000, net=484_000)], [], "fee_mismatch", -5_000),
        (GATE, [PAY, replace(PAY, txn_id="GW2")], [], "duplicate", 500_000),
        (GATE, [PAY, REFUND], [], "refund_unrecorded", -500_000),
        (GATE, [], [], "missing_record", -500_000),
        (replace(GATE, status="refunded"), [PAY], [], "refund_missing", 500_000),
        (ORDER, [], [replace(PAID, amount=480_000)], "amount_mismatch", -20_000),
    ],
)
def test_money_held_by_each_kind(tmp_path, order, settlement, bank, label, expected):
    book = book_of(tmp_path, order, settlement, bank)
    assert book.propose(REF).label == label
    assert gaps(book.cases[REF], label) == {label: expected}


def test_two_problems_are_split(tmp_path):
    book = book_of(tmp_path, GATE, [replace(PAY, fee=16_000, net=484_000), REFUND])
    found = gaps(book.cases[REF], book.propose(REF).label)
    assert found == {"fee_mismatch": -5_000, "refund_unrecorded": -500_000}


def test_a_short_batch_and_strange_rows_still_add_up(tmp_path):
    short, odd = replace(PAYOUT, amount=PAYOUT.amount - 5_500), replace(PAY, net=PAY.net - 7)
    for rows in ([PAY], [odd]):  # cổng ghi số thực nhận không bằng số thu trừ phí
        explained(Summary(book_of(tmp_path, GATE, rows, [short])))


def test_a_fee_taken_from_the_batch_has_its_own_row(tmp_path):
    fee = replace(PAY, txn_id="PHI", ref="PHI", type="fee", gross=0, fee=55_000, net=-55_000)
    paid = replace(PAYOUT, amount=PAYOUT.amount - 55_000)
    book = book_of(tmp_path, GATE, [PAY, fee], [paid])
    assert not book.cases  # lô về đủ, và khoản phí không bị báo là giao dịch thiếu đơn
    assert explained(Summary(book))["charges"] == (1, -55_000)
    waiting = match([], [], [paid], carried=Carried([], [PAY, fee]))  # lô chờ từ kỳ trước
    found = explained(Summary(Book(waiting, tmp_path / "names-x.jsonl")))
    assert found["carried"] == (1, paid.amount) and "charges" not in found
    late = replace(fee, txn_id=PAY.txn_id, paid=D2)  # phí của kỳ này, ghi chung mã với khoản cũ
    waiting = match([], [late], [paid], carried=Carried([], [PAY]))
    found = explained(Summary(Book(waiting, tmp_path / "names-x.jsonl")))
    assert (found["carried"], found["charges"]) == ((1, PAYOUT.amount), (1, -55_000))


def test_a_late_and_short_payout_linked_by_hand(tmp_path):
    """Lô về trễ, thiếu tiền mà không ghi mã lô thì chỉ người duyệt mới gắn được."""
    line = replace(PAYOUT, booked=D4, amount=PAYOUT.amount - 5_500, memo="CONG CHUYEN TIEN")
    ledger = Ledger(book_of(tmp_path, GATE, [PAY], [line]), tmp_path / "ledger.db")
    label = ledger.book.linking(BATCH, line.line_id)
    ledger.decide([choose(ledger, BATCH, label, line.line_id, "đã hỏi cổng")], "Lan")
    found = explained(Summary(ledger.book), ledger.decisions())
    assert (found["batch_mismatch"], found["wrong_ref"]) == ((1, -5_500), (1, 0))


def test_money_moves_to_the_order_only_after_approval(tmp_path):
    ledger = make_ledger(tmp_path, "C AN CK", "LAI TIEN GUI", names=("AN", ""))
    summary = Summary(ledger.book)
    # Dòng thứ hai không ghi tên ai nên đơn vẫn được đề xuất gắn dòng thứ nhất.
    assert explained(summary)["wrong_ref"] == (1, -500_000)
    assert explained(summary)["came"] == (2, 1_000_000)
    assert [b.line_id for b in summary.unclaimed({})] == ["FT1"]
    ledger.decide([choose(ledger)], "Lan")
    assert explained(summary, ledger.decisions())["wrong_ref"] == (1, 0)
    assert explained(summary, ledger.decisions())["came"] == (1, 500_000)
