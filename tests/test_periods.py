"""Khoản cuối tháng trước mà tháng này tiền mới về thì phải được nhận ra, và chỉ tính một lần."""

import sys
from dataclasses import replace
from datetime import date

import pytest
from test_ledger import choose
from test_proposals import read
from test_recon import BATCH, GATE, NOTHING, ORDER, PAID, PAY, PAYOUT, REF, labels, match, well_read
from test_summary import explained
from test_web import browser

from recon import __main__ as cli
from recon.generate import Generator, periods
from recon.ledger import Ledger
from recon.models import (
    AMOUNT_MISMATCH,
    BATCH_MISMATCH,
    MISSING_RECORD,
    OK,
    TIMING,
    UNKNOWN,
    WRONG_REF,
    BankLine,
    Carried,
    Order,
    Settlement,
    write_csv,
)
from recon.proposals import Book
from recon.server import load_book
from recon.summary import Summary

LAST, FIRST, END = date(2026, 11, 30), date(2026, 12, 1), date(2026, 12, 31)
LATE = replace(ORDER, created=LAST)
LATE_PAY = replace(PAY, ref="DHGATEGATE", paid=LAST, payout=FIRST)
WAITING = Carried([LATE], [LATE_PAY])
ARRIVED = [replace(PAID, booked=FIRST), replace(PAYOUT, booked=FIRST)]


def open_ledger(tmp_path, *data, **more):
    return Ledger(Book(match(*data, **more), tmp_path / "names-x.jsonl"), tmp_path / "x.db")


@pytest.mark.parametrize(
    ("bank", "expected"),
    [
        (ARRIVED, {REF: OK, BATCH: OK}),
        ([], {REF: MISSING_RECORD, BATCH: MISSING_RECORD}),
        (
            [replace(ARRIVED[0], amount=480_000), replace(ARRIVED[1], amount=488_000)],
            {REF: AMOUNT_MISMATCH, BATCH: BATCH_MISMATCH},
        ),
        ([replace(ARRIVED[0], memo="C AN CK"), ARRIVED[1]], {REF: UNKNOWN, BATCH: OK}),
    ],
)
def test_what_was_waiting_is_settled_in_the_next_period(tmp_path, bank, expected):
    orders = [LATE, replace(GATE, ref=LATE_PAY.ref, created=LAST)]
    ledger = open_ledger(tmp_path, orders, [LATE_PAY], [])
    assert ledger.waiting() == WAITING
    # Đơn trả qua cổng đã khớp ở kỳ trước nên không xuất hiện lại, chỉ còn lô tiền của nó.
    assert labels([], [], bank, cutoff=END, carried=WAITING) == expected


def test_a_batch_may_hold_payments_of_two_periods():
    now = replace(PAY, txn_id="GW9", ref=REF, paid=FIRST, payout=FIRST)
    line = replace(PAYOUT, booked=FIRST, amount=LATE_PAY.net + now.net)
    data = [replace(GATE, created=FIRST)], [now], [line]
    assert labels(*data, cutoff=END, carried=Carried([], [LATE_PAY])) == {REF: OK, BATCH: OK}


def test_the_page_tells_which_orders_were_waiting(tmp_path):
    client = browser(open_ledger(tmp_path, [], [], [ARRIVED[1]], cutoff=END, carried=WAITING))
    found = client.get("/api/cases", params={"group": MISSING_RECORD}).json()
    assert (found["cutoff"], [r["carried"] for r in found["rows"]]) == ("2026-12-31", [True])
    rows = client.get("/api/summary").json()["rows"]
    assert ["carried", 2, ORDER.amount + LATE_PAY.net] in rows


def test_a_decision_beats_the_proposal(tmp_path):
    line = replace(PAID, line_id="FT0", booked=LAST, memo="C AN CK")
    ledger = open_ledger(tmp_path, [LATE], [], [line])
    assert ledger.waiting() == NOTHING  # chưa đọc tên thì chưa biết có phải chờ tiếp không
    ledger.decide([choose(ledger, label=TIMING, bank_id="", note="khách hẹn mai chuyển")], "Lan")
    assert ledger.waiting() == Carried([LATE], [])
    ledger.undo(REF, "Lan", "nhầm")
    read(ledger.book, "FT0", "AN")
    ledger.decide([choose(ledger, label=WRONG_REF)], "Lan")
    assert ledger.waiting() == NOTHING


@pytest.mark.parametrize("seed", range(4))
def test_periods_hand_over_exactly_what_is_waiting(seed, tmp_path):
    """Ba tháng liền: khoản chờ của tháng này, tính từ dữ liệu, đúng bằng đáp án của bộ sinh."""
    late, amount = NOTHING, 0
    for g in periods(2000, seed, 3):
        assert (set(g.carried.orders), set(g.carried.settlement)) == (
            set(late.orders),
            set(late.settlement),
        )
        book = well_read(g, tmp_path)
        answers = {t.ref: t.label for t in g.truth}
        assert {p.ref: p.label for p in book.proposals()} == {
            ref: label for ref, label in answers.items() if label != OK
        }
        rows = explained(Summary(book))
        count = len(late.orders) + len(late.batches)
        assert rows.get("carried", (0, 0)) == (count, amount)
        late = Ledger(book, tmp_path / f"{g.start}.db").waiting()
        amount = -rows[TIMING][1]


def test_the_last_line_of_the_statement_is_the_cutoff(tmp_path):
    for g in periods(300, 1, 2):
        g.save(tmp_path)
        assert load_book(tmp_path, "x").result.cutoff == g.cutoff


@pytest.mark.parametrize(("name", "row"), [("orders", Order), ("settlement", Settlement)])
def test_last_months_file_left_in_place_is_rejected(tmp_path, name, row):
    first, second = periods(2000, 0, 2)
    second.save(tmp_path)
    write_csv(tmp_path / f"{name}.csv", getattr(first, name), row)
    with pytest.raises(ValueError, match="vừa được chuyển từ kỳ trước sang"):
        load_book(tmp_path, "x")


def test_an_empty_statement_is_rejected(tmp_path):
    Generator(50, 0).run().save(tmp_path)
    write_csv(tmp_path / "bank.csv", [], BankLine)
    with pytest.raises(ValueError, match="không có dòng nào"):
        load_book(tmp_path, "x")


def test_command_line_over_two_periods(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys.stdout, "reconfigure", lambda **_: None, raising=False)
    monkeypatch.setattr(sys.stderr, "reconfigure", lambda **_: None, raising=False)

    def recon(*args):
        monkeypatch.setattr(sys, "argv", ["recon", *args])
        cli.main()
        return capsys.readouterr().out

    november, december = tmp_path / "2026-11", tmp_path / "2026-12"
    recon("generate", "--n", "2000", "--periods", "2", "--data", str(tmp_path))
    made = Carried.load(december)
    said = recon("carry", "--data", str(november), "--to", str(december))
    found = Carried.load(december)
    assert f"Đã chuyển {len(found.orders)} đơn và 2 lô tiền" in said and "chưa duyệt" in said
    assert set(found.settlement) == set(made.settlement)
    assert set(found.orders) < set(made.orders)  # chưa đọc tên nên còn đơn chưa rõ kết luận
    assert "Khớp nhầm: 0" in recon("run", "--data", str(november))
    with pytest.raises(SystemExit, match="hãy dùng thư mục khác"):
        recon("generate", "--periods", "2", "--data", str(tmp_path))  # đã có sổ duyệt tháng 11
