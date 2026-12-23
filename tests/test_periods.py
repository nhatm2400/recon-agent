"""Khoản cuối tháng trước mà tháng này tiền mới về thì phải được nhận ra, và chỉ tính một lần."""

import sys
from dataclasses import replace
from datetime import date, timedelta

import pytest
from test_ledger import choose
from test_proposals import read
from test_recon import (
    BACK,
    BATCH,
    D1,
    D2,
    D3,
    D4,
    GATE,
    NOTHING,
    ORDER,
    PAID,
    PAY,
    PAYOUT,
    REF,
    REFUND,
    REFUNDED,
    labels,
    match,
    well_read,
)
from test_summary import explained
from test_web import browser

from recon import __main__ as cli
from recon.generate import Generator, periods
from recon.ledger import Ledger
from recon.models import (
    AMOUNT_MISMATCH,
    BATCH_MISMATCH,
    DUPLICATE,
    MISSING_RECORD,
    OK,
    REFUND_MISSING,
    REFUND_UNRECORDED,
    TIMING,
    UNKNOWN,
    WRONG_REF,
    BankLine,
    Carried,
    Order,
    PastOrder,
    Settlement,
    write_csv,
)
from recon.proposals import Book
from recon.server import load_book
from recon.summary import Summary

LAST, FIRST, END = date(2026, 11, 30), date(2026, 12, 1), date(2026, 12, 31)
LATE = replace(ORDER, created=LAST)
LATE_PAY = replace(PAY, ref="DHGATEGATE", paid=LAST, payout=FIRST)
GATE_PAID = replace(GATE, ref=LATE_PAY.ref, created=LAST)
WAITING = Carried([LATE], [LATE_PAY], [PastOrder.of(GATE_PAID, 500_000)])
ARRIVED = [replace(PAID, booked=FIRST), replace(PAYOUT, booked=FIRST)]


def open_ledger(tmp_path, *data, **more):
    return Ledger(Book(match(*data, **more), tmp_path / "names-x.jsonl"), tmp_path / "x.db")


def handed_over(ledger):
    return replace(ledger.waiting(), seen=set())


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
    ledger = open_ledger(tmp_path, [LATE, GATE_PAID], [LATE_PAY], [])
    assert handed_over(ledger) == WAITING
    # Đơn trả qua cổng đã khớp ở kỳ trước nên không xuất hiện lại, chỉ còn lô tiền của nó.
    assert labels([], [], bank, cutoff=END, carried=WAITING) == expected


def test_a_batch_may_hold_payments_of_two_periods():
    now = replace(PAY, txn_id="GW9", ref=REF, paid=FIRST, payout=FIRST)
    line = replace(PAYOUT, booked=FIRST, amount=LATE_PAY.net + now.net)
    data = [replace(GATE, created=FIRST)], [now], [line]
    assert labels(*data, cutoff=END, carried=Carried([], [LATE_PAY])) == {REF: OK, BATCH: OK}


@pytest.mark.parametrize(
    ("order", "received", "data", "expected", "due"),
    [
        (ORDER, 500_000, ([], []), {}, 0),  # đã xong và không có gì mới
        (ORDER, 480_000, ([], []), {}, 0),  # khách trả thiếu thì đã báo ở kỳ trước
        (ORDER, 500_000, ([], [BACK]), {REF: REFUND_UNRECORDED}, 0),
        (ORDER, 480_000, ([], [replace(BACK, amount=-480_000)]), {REF: REFUND_UNRECORDED}, 0),
        (ORDER, 0, ([], [BACK]), {REF: MISSING_RECORD}, 0),
        # Còn nợ khách thì phải thấy khoản hoàn, chưa thấy thì báo lại.
        (replace(ORDER, **REFUNDED), 500_000, ([], [BACK]), {REF: OK}, -500_000),
        (replace(ORDER, **REFUNDED), 500_000, ([], []), {REF: REFUND_MISSING}, -500_000),
        (ORDER, 1_000_000, ([], [BACK]), {REF: OK}, -500_000),
        (ORDER, 1_000_000, ([], []), {REF: AMOUNT_MISMATCH}, -500_000),
        # Đơn trả qua cổng cũng vậy.
        (GATE, 500_000, ([REFUND], []), {REF: REFUND_UNRECORDED, BATCH: MISSING_RECORD}, 0),
        (GATE, 500_000, ([PAY], [PAYOUT]), {REF: DUPLICATE, BATCH: OK}, 0),
        (GATE, 0, ([PAY], [PAYOUT]), {REF: OK, BATCH: OK}, 500_000),
    ],
)
def test_an_order_of_last_month_is_still_known(tmp_path, order, received, data, expected, due):
    past = Carried([], [], [PastOrder.of(order, received)])
    assert labels([], *data, carried=past) == expected
    rows = explained(Summary(open_ledger(tmp_path, [], *data, carried=past).book))
    assert (rows["orders"], rows.get("past", (0, 0))[1]) == ((0, 0), due)
    if expected.get(REF) == REFUND_UNRECORDED:
        assert rows[REFUND_UNRECORDED] == (1, -received)


def test_an_old_order_in_this_months_file_has_the_new_status():
    """Khách trả hàng: đơn đổi sang đã hoàn tiền và có mặt lại trong file xuất của kỳ này."""
    past, now = Carried([], [], [PastOrder.of(ORDER, 500_000)]), [replace(ORDER, **REFUNDED)]
    assert labels(now, [], [BACK], carried=past) == {REF: OK}
    assert labels(now, [], [], carried=past) == {REF: REFUND_MISSING}
    assert labels([ORDER], [], [], carried=past) == {}
    assert labels([LATE], [], [ARRIVED[0]], cutoff=END, carried=WAITING)[REF] == OK


def test_reviewed_orders_are_carried_with_the_money_received(tmp_path):
    old = {"created": LAST - timedelta(days=90)}
    orders = [
        ORDER,
        replace(GATE, ref=LATE_PAY.ref, **REFUNDED),
        replace(LATE, ref="DHLATELATE"),
        replace(ORDER, ref="DHOLDOLDOL", **old),
        replace(GATE, ref="DHOLDDEBTS", **old, **REFUNDED),
    ]
    rows = [LATE_PAY, replace(LATE_PAY, txn_id="GW9", ref="DHOLDDEBTS")]
    ledger = open_ledger(tmp_path, orders, rows, [PAID, replace(PAID, line_id="FT8")])
    # Trả hai lần, và đơn hủy mà chưa hoàn: kỳ sau phải kiểm xem đã trả lại khách chưa.
    debts = {REF: (1_000_000, 500_000)}
    debts |= dict.fromkeys((LATE_PAY.ref, "DHOLDDEBTS"), (500_000, 500_000))
    assert {o.ref: (o.received, o.owed) for o in ledger.waiting().past} == debts
    ledger.decide([choose(ledger, LATE_PAY.ref, OK, "", "đã trả tiền mặt")], "Lan")
    owed = {o.ref: o.owed for o in ledger.waiting().past}
    assert owed == {REF: 500_000, LATE_PAY.ref: 0, "DHOLDDEBTS": 500_000}


def test_the_page_tells_which_orders_were_waiting(tmp_path):
    client = browser(open_ledger(tmp_path, [], [], [ARRIVED[1]], cutoff=END, carried=WAITING))
    found = client.get("/api/cases", params={"group": MISSING_RECORD}).json()
    assert (found["cutoff"], [r["carried"] for r in found["rows"]]) == ("2026-12-31", [True])
    rows = client.get("/api/summary").json()["rows"]
    assert ["carried", 2, ORDER.amount + LATE_PAY.net] in rows


def test_a_decision_beats_the_proposal(tmp_path):
    line = replace(PAID, line_id="FT0", booked=LAST, memo="C AN CK")
    ledger = open_ledger(tmp_path, [LATE], [], [line])
    unclear = Carried([], [], [PastOrder.of(LATE, 0)])
    assert handed_over(ledger) == unclear  # chưa đọc tên thì chưa biết có phải chờ tiếp không
    ledger.decide([choose(ledger, label=TIMING, bank_id="", note="khách hẹn mai chuyển")], "Lan")
    assert handed_over(ledger) == Carried([LATE], [])
    ledger.undo(REF, "Lan", "nhầm")
    read(ledger.book, "FT0", "AN")
    ledger.decide([choose(ledger, label=WRONG_REF)], "Lan")
    assert handed_over(ledger) == Carried([], [], [PastOrder.of(LATE, 500_000)])


@pytest.mark.parametrize("seed", range(4))
def test_periods_hand_over_exactly_what_is_waiting(seed, tmp_path):
    """Ba tháng liền: khoản chờ của tháng này, tính từ dữ liệu, đúng bằng đáp án của bộ sinh."""
    late, amount = NOTHING, 0
    for g in periods(2000, seed, 3):
        for rows in ("orders", "settlement", "past", "seen"):
            assert set(getattr(g.carried, rows)) == set(getattr(late, rows))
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


def test_an_order_past_the_end_of_the_gateway_file_waits_one_period(tmp_path):
    late, early = (replace(GATE, ref=ref, created=day) for ref, day in (("DHL", D2), ("DHE", D1)))
    rows = [PAY, replace(PAY, txn_id="GW7", paid=D2, payout=D3, batch_id="LOX", ref="DHX")]
    ledger = open_ledger(tmp_path, [late, early], rows, [])
    found = {p.ref: (p.label, p.reason) for p in ledger.book.proposals()}
    assert found["DHL"][0] == TIMING and "đến 11/11" in found["DHL"][1]
    assert found["DHE"][0] == MISSING_RECORD
    assert ledger.waiting().orders == [late]
    after = replace(PAY, txn_id="GW8", paid=D4, payout=D4, batch_id="LOY", ref="DHY")
    assert labels([], [after], [], carried=ledger.waiting())["DHL"] == MISSING_RECORD


@pytest.mark.parametrize("seed", range(3))
def test_a_gateway_may_export_its_file_by_payout_date(seed, tmp_path):
    """Giao dịch ngày 30/11 chuyển tiền ngày 1/12 thì nằm trong file tháng 12."""
    first, second = periods(2000, seed, 2)
    moved = [s for s in first.settlement if s.payout > first.cutoff]
    first.settlement = [s for s in first.settlement if s.payout <= first.cutoff]
    second.settlement += moved
    book, batches = well_read(first, tmp_path), {s.batch_id for s in moved}
    expected = {t.ref: t.label for t in first.truth if t.label != OK and t.ref not in batches}
    expected |= {s.ref: TIMING for s in moved}
    assert {p.ref: p.label for p in book.proposals()} == expected
    second.carried = Ledger(book, tmp_path / "x.db").waiting()
    found = {p.ref: p.label for p in well_read(second, tmp_path).proposals()}
    assert found == {t.ref: t.label for t in second.truth if t.label != OK}


def test_the_last_line_of_the_statement_is_the_cutoff(tmp_path):
    for g in periods(300, 1, 2):
        g.save(tmp_path)
        assert load_book(tmp_path, "x").result.cutoff == g.cutoff


@pytest.mark.parametrize("seed", range(2))
def test_rows_exported_again_are_not_counted_twice(seed, tmp_path, capsys):
    """Sao kê và file của cổng tháng 12 được xuất từ ngày 29/11."""
    first, second = periods(2000, seed, 2)
    second.save(tmp_path)
    paid = [s for s in first.settlement if s.paid >= date(2026, 11, 29)]
    lines = [b for b in first.bank if b.booked >= date(2026, 11, 29)]
    write_csv(tmp_path / "settlement.csv", paid + second.settlement, Settlement)
    write_csv(tmp_path / "bank.csv", lines + second.bank, BankLine)
    book = load_book(tmp_path, "x")
    assert f"Bỏ {len(paid) + len(lines)} dòng đã tính" in capsys.readouterr().err
    assert paid and lines and book.result.total == sum(b.amount for b in second.bank)
    book.readings = well_read(second, tmp_path).readings
    found = {p.ref: p.label for p in book.proposals()}
    assert found == {t.ref: t.label for t in second.truth if t.label != OK}


def test_counted_rows_are_remembered_for_90_days(tmp_path):
    """Có người lần nào cũng xuất 30 ngày gần nhất, nên file có dòng của vài kỳ trước."""
    dates = [END - timedelta(days=n) for n in (0, 90, 91)]
    today, old, older = (replace(PAID, booked=day) for day in dates)
    carried = Carried([], [], seen={old.key, older.key})
    ledger = open_ledger(tmp_path, [], [], [today], cutoff=END, carried=carried)
    assert ledger.waiting().seen == {today.key, old.key}


@pytest.mark.parametrize(
    ("name", "row"), [("orders", Order), ("settlement", Settlement), ("bank", BankLine)]
)
def test_last_months_file_left_in_place_is_rejected(tmp_path, name, row):
    first, second = periods(2000, 0, 2)
    second.save(tmp_path)
    write_csv(tmp_path / f"{name}.csv", getattr(first, name), row)
    with pytest.raises(ValueError, match=f"{name}.csv chỉ có dòng của kỳ trước"):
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
    assert made.refs == found.refs and f"Kèm {len(found.past)} đơn khác" in said
    assert set(found.orders) < set(made.orders)  # chưa đọc tên nên còn đơn chưa rõ kết luận
    assert "Khớp nhầm: 0" in recon("run", "--data", str(november))
    with pytest.raises(SystemExit, match="hãy dùng thư mục khác"):
        recon("generate", "--periods", "2", "--data", str(tmp_path))  # đã có sổ duyệt tháng 11
