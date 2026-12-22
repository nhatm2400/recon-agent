from dataclasses import replace
from datetime import date

import pytest

from recon.baseline import Prediction, by_names, by_rules, looks_like
from recon.generate import Generator, from_memos
from recon.match import reconcile
from recon.memos import Memo
from recon.models import (
    DUPLICATE,
    FEE_MISMATCH,
    KINDS,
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
    bank_name,
    read_csv,
    write_csv,
)
from recon.proposals import Book, Reading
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
    return by_rules(result)[0].label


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
        ([ORDER], [PAY], [replace(BANK, memo="VY CK.CT tu 99 NGUYEN VAN AN toi 1")], UNKNOWN),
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


def test_a_near_miss_reference_beats_a_matching_name():
    lines = [
        replace(BANK, memo="CTT DHABCDEFGK"),
        replace(BANK, line_id="FT2", memo="NGUYEN VAN AN"),
    ]
    assert by_rules(reconcile([ORDER], [PAY], lines))[0].bank_id == "FT1"


def test_two_orders_never_share_a_payment():
    twin = replace(ORDER, ref="DHABCDEFGJ")
    settlement = [PAY, replace(PAY, txn_id="GW2", ref=twin.ref)]
    result = reconcile([ORDER, twin], settlement, [replace(BANK, memo="CTT DHABCDEFGK")])
    assert [p.label for p in by_rules(result)] == [UNKNOWN, UNKNOWN]


def test_name_rule_falls_for_goods_that_look_like_names():
    """Đối thủ của agent: đọc được tên rõ, nhưng tưởng "giay nam" là tiền của khách tên Nam."""
    for memo, label in (("C AN CK", WRONG_REF), ("AN HOANG CK", MISSING_RECORD)):
        assert by_names(reconcile([ORDER], [PAY], [replace(BANK, memo=memo)]))[0].label == label
    nam = replace(ORDER, customer="Lê Văn Nam")
    fooled = by_names(reconcile([nam], [PAY], [replace(BANK, memo="VY CK GIAY NAM")]))
    assert fooled[0].bank_id == "FT1"


def test_memo_fits_only_customers_who_match_the_shown_parts():
    memo = Memo("TRAN T. HOA MUA HANG", "Trần Thị Hoa", "ho d ten")
    assert memo.fits("Trần Thanh Hoa")
    assert not memo.fits("Trần Minh Hoa")
    assert not Memo("TT DON HANG", "Trần Thị Hoa", "").fits("Trần Thị Hoa")
    assert Memo("VO HOA CK", "Võ Thị Hoa", "ho ten").unclear("Trần Minh Hoa")
    known = Memo("HOA CK", "Trần Thị Hoa", "ten", holder="TRAN THI HOA")
    assert known.fits("Trần Thị Hoa") and not known.fits("Lê Thị Hoa")
    assert not known.unclear("Lê Thị Hoa")
    assert Memo("SON CHUYEN HO C HOA", "Trần Thị Hoa", "ten", helper="SON").unclear("Lê Văn Sơn")


def perfect(line_id, memo):
    """Kết quả của người đọc đúng."""
    ho, dem, ten = bank_name(memo.person).split()
    forms = {
        "": [""],
        "ten": [ten],
        "ho ten": [f"{ho} {ten}", f"{ten} {ho}"],
        "dem ten": [f"{dem} {ten}"],
        "ho d ten": [f"{ho} {dem[0]}. {ten}", f"{ho} {dem[0]} {ten}"],
        "h d ten": [f"{ho[0]}{dem[0]} {ten}"],
        "ho dem ten": [f"{ho}{dem}{ten}", f"{ho} {dem} {ten}"],
    }[memo.shows]
    name = next(f for f in forms if f in bank_name(memo.text))
    names = [n for n in (memo.helper, name) if n]
    return Reading(line_id=line_id, names=names, payee=name, suspicious=False)


@pytest.mark.parametrize("seed", range(10))
def test_generated_data_and_answers_agree_with_the_code(seed, tmp_path):
    g = Generator(2000, seed).run()
    result = reconcile(g.orders, g.settlement, g.bank)
    s = score(result, by_rules(result), g.truth)
    assert (s["false_matches"], s["false_alarms"], s["wrong_links"]) == ([], [], [])
    assert s["matched"] == sum(t.label == OK for t in g.truth)
    assert all(s["groups"][kind][1] > 0 for kind in KINDS)

    # Đọc đúng mọi tên thì phải đúng hết: đáp án không đòi hỏi điều dữ liệu không cho biết.
    book = Book(result, tmp_path / "names-x.jsonl")
    memos = {i: memo for lines in g.vague.values() for i, memo in lines.items()}
    assert not any(book.submit(perfect(i, memos[i])) for i in book.lines)
    s = score(result, [Prediction(p.ref, p.label, p.bank_id) for p in book.proposals()], g.truth)
    assert (s["wrong"], s["needless"]) == (0, 0)


def test_hand_written_memos_become_a_data_set(tmp_path):
    path = tmp_path / "memos.csv"
    path.write_text("customer,memo,name,answer\nLê Thị Mơ,Mo ck,MO,wrong_ref\n", encoding="utf-8")
    g = from_memos(path)
    result = reconcile(g.orders, g.settlement, g.bank)
    assert [b.memo for b in result.by_money[result.cases[0].due]] == ["Mo ck"]
    assert g.truth[0].bank_ids == (g.bank[0].line_id,)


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
