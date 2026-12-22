from dataclasses import replace
from datetime import date

import pytest

from recon.baseline import Prediction, classify, looks_like
from recon.generate import Generator
from recon.match import reconcile
from recon.models import (
    DUPLICATE,
    FEE_MISMATCH,
    MISSING_RECORD,
    OK,
    REFUND_UNRECORDED,
    TIMING,
    UNKNOWN,
    WRONG_REF,
    BankLine,
    Order,
    Settlement,
    Truth,
    read_csv,
    write_csv,
)
from recon.score import score

REF = "DHABCDEFGH"
D1, D2, D3 = date(2026, 11, 10), date(2026, 11, 11), date(2026, 11, 12)
ORDER = Order(REF, D1, "Nguyễn Văn An", 500_000, "paid")
PAY = Settlement("GW1", REF, "payment", D1, 500_000, 11_000, 489_000, D2)
REFUND = Settlement("GW2", REF, "refund", D2, -500_000, 0, -500_000, D3)
BANK = BankLine("FT1", D2, 489_000, f"CTT {REF} THANH TOAN")
BANK_REFUND = BankLine("FT2", D3, -500_000, f"CTT {REF} HOAN TIEN")


def label(orders, settlement, bank):
    result = reconcile(orders, settlement, bank)
    if result.matched:
        assert not result.cases
        return OK
    return classify(result.cases[0], result.unlinked).label


def test_clean_payment_and_recorded_refund_match():
    assert label([ORDER], [PAY], [BANK]) == OK
    refunded = replace(ORDER, status="refunded")
    assert label([refunded], [PAY, REFUND], [BANK, BANK_REFUND]) == OK


@pytest.mark.parametrize(
    ("orders", "settlement", "bank", "expected"),
    [
        (
            [ORDER],
            [replace(PAY, fee=16_000, net=484_000)],
            [replace(BANK, amount=484_000)],
            FEE_MISMATCH,
        ),
        ([ORDER], [replace(PAY, payout=date(2026, 12, 1))], [], TIMING),
        (
            [ORDER],
            [PAY, replace(PAY, txn_id="GW9")],
            [BANK, replace(BANK, line_id="FT9")],
            DUPLICATE,
        ),
        ([ORDER], [PAY, REFUND], [BANK, BANK_REFUND], REFUND_UNRECORDED),
        ([ORDER], [], [], MISSING_RECORD),
        ([ORDER], [PAY], [], MISSING_RECORD),
        ([], [PAY], [BANK], MISSING_RECORD),
        ([ORDER], [PAY], [replace(BANK, memo="CTT DHABCDEFGK")], WRONG_REF),
        ([ORDER], [PAY], [replace(BANK, memo="CTT DH ABCD.EFGH")], WRONG_REF),
        ([ORDER], [PAY], [replace(BANK, memo="NGUYEN VAN AN CK")], WRONG_REF),
        ([ORDER], [PAY], [replace(BANK, memo="C AN CK TIEN DON HANG")], UNKNOWN),
    ],
)
def test_each_kind_of_discrepancy(orders, settlement, bank, expected):
    assert label(orders, settlement, bank) == expected


@pytest.mark.parametrize(
    ("settlement", "bank"),
    [
        (PAY, replace(BANK, amount=488_999)),  # ngân hàng thiếu 1 đồng
        (PAY, replace(BANK, booked=D3)),  # về trễ một ngày
        (replace(PAY, gross=499_999), BANK),  # cổng ghi khác đơn hàng
        (replace(PAY, net=489_001), replace(BANK, amount=489_001)),  # net không bằng gross - phí
        (PAY, replace(BANK, memo="CTT THANH TOAN")),  # đúng tiền nhưng không có mã
        (PAY, replace(BANK, memo=f"{REF} DHZZZZZZZZ")),
    ],
)
def test_one_wrong_detail_is_enough_to_refuse_a_match(settlement, bank):
    known = Settlement("GW8", "DHZZZZZZZZ", "payment", D1, 1, 0, 1, D2)
    assert reconcile([ORDER], [settlement, known], [bank]).matched == []


def test_looks_like_allows_one_typo_only():
    assert looks_like(REF, "CTT DHABCDEFGK X")
    assert not looks_like(REF, "CTT DHABCDEFKK X")


@pytest.mark.parametrize("seed", range(10))
def test_generated_data_never_gives_a_false_match(seed):
    g = Generator(2000, seed).run()
    result = reconcile(g.orders, g.settlement, g.bank)
    s = score(result, [classify(c, result.unlinked) for c in result.cases], g.truth)
    assert s["false_matches"] == []
    assert s["false_alarms"] == []
    assert s["matched"] == sum(t.label == OK for t in g.truth)
    assert all(total > 0 for _, total in s["groups"].values())


def test_score_catches_bad_results():
    result = reconcile([ORDER], [PAY], [BANK])
    assert score(result, [], [Truth(REF, FEE_MISMATCH, False, ("FT1",))])["false_matches"] == [REF]
    assert score(result, [], [Truth(REF, OK, False, ("FT7",))])["false_matches"] == [REF]

    result = reconcile([ORDER], [PAY], [])
    truth = [Truth(REF, WRONG_REF, False, ("FT1",))]
    right, wrong = Prediction(REF, WRONG_REF, "FT1"), Prediction(REF, WRONG_REF, "FT7")
    assert score(result, [right], truth)["groups"]["all"] == (1, 1)
    assert score(result, [wrong], truth)["groups"]["all"] == (0, 1)
    assert score(result, [], truth)["wrong"] == 1
    assert score(result, [right], truth)["wrong_links"] == []
    assert score(result, [wrong], truth)["wrong_links"] == [REF]


def test_same_seed_same_files_and_round_trip(tmp_path):
    a, b = Generator(300, 1).run(), Generator(300, 1).run()
    a.save(tmp_path)
    assert (a.orders, a.settlement, a.bank, a.truth) == (b.orders, b.settlement, b.bank, b.truth)
    assert read_csv(tmp_path / "orders.csv", Order) == a.orders
    assert read_csv(tmp_path / "settlement.csv", Settlement) == a.settlement
    assert read_csv(tmp_path / "bank.csv", BankLine) == a.bank
    assert read_csv(tmp_path / "truth.csv", Truth) == a.truth


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("500000", "500.000", "dòng 2: giá trị không hợp lệ"),
        ("paid", "PAID?", "status phải là"),
        ("amount", "tien", "thiếu cột amount"),
    ],
)
def test_bad_files_are_rejected(tmp_path, old, new, message):
    path = tmp_path / "orders.csv"
    write_csv(path, [ORDER])
    path.write_text(path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        read_csv(path, Order)


def test_duplicate_ids_are_rejected(tmp_path):
    write_csv(tmp_path / "bank.csv", [BANK, BANK])
    with pytest.raises(ValueError, match="trùng mã FT1"):
        read_csv(tmp_path / "bank.csv", BankLine)
