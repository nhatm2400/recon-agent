import re
import shutil
from dataclasses import replace
from datetime import date, timedelta
from itertools import cycle
from pathlib import Path

import pytest

from recon.baseline import Prediction, by_names, by_rules
from recon.generate import Generator, from_memos
from recon.match import reconcile
from recon.memos import INJECTIONS, Memo
from recon.models import (
    AMOUNT_MISMATCH,
    BATCH_MISMATCH,
    DUPLICATE,
    FEE_MISMATCH,
    KINDS,
    MISSING_RECORD,
    OK,
    REFUND_MISSING,
    REFUND_UNRECORDED,
    TIMING,
    TRANSFER,
    UNKNOWN,
    WRONG_REF,
    BankLine,
    Carried,
    Order,
    Settlement,
    Truth,
    bank_name,
    payout_day,
    read_csv,
    write_csv,
)
from recon.proposals import Book, Reading
from recon.score import score

REF, BATCH = "DHABCDEFGH", "LOABCDEFGH"
D1, D2, D3, D4 = (date(2026, 11, day) for day in (10, 11, 12, 13))
# Đơn khách chuyển khoản thẳng.
ORDER = Order(REF, D1, "Nguyễn Văn An", 500_000, TRANSFER, "paid")
PAID = BankLine("FT1", D1, 500_000, f"{REF} thanh toan")
BACK = BankLine("FT2", D4, -500_000, f"HOAN TIEN DON {REF}")
# Đơn trả qua cổng, và lô tiền chứa giao dịch đó.
GATE = replace(ORDER, channel="gate_a")
PAY = Settlement("GW1", BATCH, "gate_a", REF, "payment", D1, 500_000, 11_000, 489_000, D2, 11_000)
REFUND = replace(PAY, txn_id="GW2", type="refund", gross=-500_000, fee=0, net=-500_000, agreed=0)
PAYOUT = BankLine("FT3", D2, 489_000, f"CTT {BATCH} QUYET TOAN 1 GIAO DICH")
REFUNDED = {"status": "refunded"}
CUTOFF, NOTHING = date(2026, 11, 30), Carried([], [])


def match(orders, settlement, bank, cutoff=CUTOFF, carried=NOTHING):
    return reconcile(orders, settlement, bank, cutoff, carried)


def labels(*data, **more):
    result = match(*data, **more)
    found = {p.ref: p.label for p in by_rules(result)}
    return found | {case.ref: OK for case in result.matched}


def test_clean_records_match():
    assert labels([ORDER], [], [PAID]) == {REF: OK}
    assert labels([replace(ORDER, **REFUNDED)], [], [PAID, BACK]) == {REF: OK}
    assert labels([GATE], [PAY], [PAYOUT]) == {REF: OK, BATCH: OK}
    both = [PAY, REFUND], [replace(PAYOUT, amount=-11_000)]
    assert labels([replace(GATE, **REFUNDED)], *both) == {REF: OK, BATCH: OK}


@pytest.mark.parametrize(
    ("order", "amounts", "expected"),
    [
        ({}, [500_000], OK),
        ({}, [300_000, 200_000], OK),  # trả làm hai lần
        ({}, [500_000, 500_000, -500_000], OK),  # trả thừa và đã được hoàn
        ({}, [600_000, -100_000], OK),
        ({}, [500_000, 500_000], DUPLICATE),
        ({}, [480_000], AMOUNT_MISMATCH),
        ({}, [550_000], AMOUNT_MISMATCH),
        ({}, [500_000, -500_000], REFUND_UNRECORDED),
        ({}, [500_000, -250_000], REFUND_UNRECORDED),
        ({}, [], MISSING_RECORD),
        (REFUNDED, [500_000, -500_000], OK),
        (REFUNDED, [500_000], REFUND_MISSING),
        (REFUNDED, [500_000, -250_000], REFUND_MISSING),
        (REFUNDED, [], MISSING_RECORD),
    ],
)
def test_both_channels_reach_the_same_conclusion_from_the_amounts(order, amounts, expected):
    bank = [
        replace(PAID if x > 0 else BACK, line_id=f"FT{i}", amount=x) for i, x in enumerate(amounts)
    ]
    assert labels([replace(ORDER, **order)], [], bank)[REF] == expected
    rows = [
        replace(PAY, txn_id=f"GW{i}", gross=x, fee=11_000, net=x - 11_000)
        if x > 0
        else replace(REFUND, txn_id=f"GW{i}", gross=x, net=x)
        for i, x in enumerate(amounts)
    ]
    assert labels([replace(GATE, **order)], rows, [])[REF] == expected


def test_an_order_can_have_two_problems():
    high = replace(PAY, fee=16_000, net=484_000)
    assert labels([GATE], [high], [])[REF] == FEE_MISMATCH
    assert labels([GATE], [high, REFUND], [])[REF] == "fee_mismatch+refund_unrecorded"
    assert labels([GATE], [high, replace(high, txn_id="GW9")], [])[REF] == "fee_mismatch+duplicate"
    typo = replace(PAID, amount=480_000, memo="DHABCDEFGK thanh toan")
    found = by_rules(match([ORDER], [], [typo]))[0]
    assert (found.label, found.bank_id) == ("amount_mismatch+wrong_ref", "FT1")


@pytest.mark.parametrize(
    ("payout", "bank", "expected"),
    [
        (D2, [PAYOUT], OK),
        (D2, [replace(PAYOUT, amount=488_999)], BATCH_MISMATCH),  # thiếu 1 đồng
        (D2, [replace(PAYOUT, booked=D3)], BATCH_MISMATCH),  # về trễ một ngày
        (D2, [PAYOUT, replace(PAYOUT, line_id="FT9")], BATCH_MISMATCH),
        (D2, [], MISSING_RECORD),
        (CUTOFF + timedelta(days=1), [], TIMING),
    ],
)
def test_a_batch_is_checked_against_one_bank_line(payout, bank, expected):
    assert labels([GATE], [replace(PAY, payout=payout)], bank)[BATCH] == expected


def test_one_transfer_can_pay_for_several_orders():
    other = replace(ORDER, ref="DHXXXXXXXX", amount=200_000)
    line = replace(PAID, amount=700_000, memo=f"tt {REF} va {other.ref}")
    result = match([ORDER, other], [], [line])
    assert [(c.ref, c.paid) for c in result.matched] == [(REF, [500_000]), (other.ref, [200_000])]
    # Thiếu tiền thì không biết thiếu của đơn nào, nên cả hai đều cần người xem.
    short = replace(line, amount=690_000)
    assert labels([ORDER, other], [], [short]) == {REF: UNKNOWN, other.ref: UNKNOWN}
    # Dòng khác trả đủ cho một đơn cũng không làm khoản ghi chung biến mất.
    assert labels([ORDER, other], [], [PAID, short])[REF] == UNKNOWN


def test_a_gateway_payment_without_an_order():
    assert labels([], [PAY], [PAYOUT]) == {REF: MISSING_RECORD, BATCH: OK}


@pytest.mark.parametrize(
    ("order", "settlement", "bank"),
    [
        (GATE, [replace(PAY, net=489_001)], []),  # net không bằng gross trừ phí
        (GATE, [replace(PAY, gross=-500_000, net=-511_000)], []),  # khoản trả mà lại âm
        (GATE, [PAY], [PAID]),  # trả qua cổng mà còn có tiền chuyển khoản
        (ORDER, [PAY], [PAID]),
        (ORDER, [], [replace(PAID, booked=D4)]),  # về quá hạn chuyển khoản
        (ORDER, [], [replace(PAID, booked=D1 - timedelta(days=1))]),  # về trước khi đặt
    ],
)
def test_records_that_do_not_fit_together_go_to_a_person(order, settlement, bank):
    assert labels([order], settlement, bank)[REF] == UNKNOWN


@pytest.mark.parametrize(
    ("memo", "expected"),
    [
        ("DHABCDEFGK thanh toan", WRONG_REF),
        ("TT don DH ABCD.EFGH", WRONG_REF),
        ("DHABCDEFKK thanh toan", UNKNOWN),  # sai hai ký tự
        ("NGUYEN VAN AN CK", WRONG_REF),
        ("VY CK.CT tu 99 NGUYEN VAN AN toi 1", UNKNOWN),
        ("C AN CK TIEN DON HANG", UNKNOWN),
        (f"{REF} DHZZZZZZZZ", UNKNOWN),  # ghi hai mã đơn
    ],
)
def test_payment_without_the_right_reference(memo, expected):
    other = replace(GATE, ref="DHZZZZZZZZ")
    for booked in (D1, D3):  # khách chuyển ngay, hoặc trễ hai ngày
        line = replace(PAID, booked=booked, memo=memo)
        assert labels([ORDER, other], [], [line])[REF] == expected
    late = replace(PAID, booked=D4, memo=memo)
    assert labels([ORDER, other], [], [late])[REF] in (MISSING_RECORD, UNKNOWN)


def test_near_the_cutoff_the_money_may_still_come():
    order = replace(ORDER, created=CUTOFF - timedelta(days=1))
    assert labels([order], [], [])[REF] == TIMING
    assert labels([replace(ORDER, created=CUTOFF - timedelta(days=2))], [], [])[REF] == (
        MISSING_RECORD
    )


@pytest.mark.parametrize(
    ("memo", "found"),
    [
        ("CTT DHABCDEFGK X", True),
        ("dh abcd-efgh", True),
        ("OHABCDEFGH", True),
        ("CTT DHABCDEFKK X", False),  # sai hai ký tự
        ("DHABCDEFG", False),
        ("", False),
    ],
)
def test_near_miss_search_finds_exactly_one_wrong_character(memo, found):
    assert (REF in match([ORDER], [], [replace(PAID, memo=memo)]).misspelt) == found


@pytest.mark.parametrize(
    ("ref", "memo"),
    [
        ("SP-2026/0001", "tt don sp-2026/0001 cam on"),
        ("SP-2026/0001", "MBVCB.12.SP20260001.CT tu 99 LE VAN AN toi 1"),
        ("SP-2026/0001", "tt SP 2026 0001"),
        ("DH-2041", "DH 2041 cam on shop"),
        ("DH-2041", "MBVCB.12.dh.2041.CT tu 99 LE VAN AN toi 1"),
        ("#1001", "TT 1001 ao thun"),
        (REF, "dhabcdefgh-c An ck"),
    ],
)
def test_order_codes_of_any_shape_are_found_in_the_memo(ref, memo):
    assert labels([replace(ORDER, ref=ref)], [], [replace(PAID, memo=memo)]) == {ref: OK}


@pytest.mark.parametrize(
    ("ref", "memo"),
    [
        ("A-1", "size A 1 cai"),
        ("DH-2041", "DH 20411"),
        ("DHAB2041", "DHAB 2041"),
        (
            "705901",
            "MBVCB.7054342510.705901.ck ao.CT tu 99 LE VAN AN toi 1",
        ),  # số do ngân hàng thêm
    ],
)
def test_loose_words_are_not_an_order_code(ref, memo):
    assert labels([replace(ORDER, ref=ref)], [], [replace(PAID, memo=memo)]) != {ref: OK}


@pytest.mark.parametrize("style", ["DH-{}", "#{}", "SP/26/{}", "{}"])
def test_other_code_styles_never_lose_or_misplace_a_payment(style):
    """Đổi mã đơn của cả bộ dữ liệu sang kiểu khác, khách ghi mã theo nhiều cách."""
    g = Generator(3000, 0).run()
    refs = sorted({o.ref for o in g.orders} | {s.ref for s in g.settlement})
    new = {ref: style.format(100_000 + 37 * i) for i, ref in enumerate(refs)}
    apart, joined = (lambda c: re.sub(r"\W", " ", c)), (lambda c: re.sub(r"\W", "", c))
    ways = cycle([str, str.lower, apart, joined])

    def rewrite(memo):
        return re.sub("DH[A-Z0-9]{8}", lambda m: next(ways)(new.get(m[0], m[0])), memo)

    result = match(
        [replace(o, ref=new[o.ref]) for o in g.orders],
        [replace(s, ref=new[s.ref]) for s in g.settlement],
        [replace(b, memo=rewrite(b.memo)) for b in g.bank],
        cutoff=g.cutoff,
    )
    s = score(result, by_rules(result), [replace(t, ref=new.get(t.ref, t.ref)) for t in g.truth])
    assert (s["false_matches"], s["false_alarms"], s["wrong_links"]) == ([], [], [])


def test_numbered_codes_are_never_guessed():
    """Mã đánh số liên tiếp thì sai một ký tự là thành mã của đơn khác."""
    orders = [replace(ORDER, ref=f"DH{n:08}") for n in range(20)]
    result = match(orders, [], [replace(PAID, memo="DH00000021 ck")])
    assert result.misspelt == {}
    spaced = match(orders, [], [replace(PAID, memo="DH 0000 0007 ck")])  # đủ mã, chỉ thêm dấu cách
    assert list(spaced.misspelt) == ["DH00000007"]


@pytest.mark.parametrize("rows", [[ORDER, replace(ORDER, ref="DH-ABCDEFGH")], [ORDER, ORDER]])
def test_two_orders_with_the_same_code_are_rejected(rows):
    with pytest.raises(ValueError, match="hai đơn cùng mã"):
        match(rows, [], [])
    with pytest.raises(ValueError, match="vừa là mã đơn vừa là mã lô"):
        match([ORDER], [replace(PAY, batch_id=REF)], [])


def test_a_payout_without_the_batch_code_is_found_by_date_and_amount():
    line = replace(PAYOUT, memo="CONG THANH TOAN A CHUYEN TIEN")
    [found] = by_rules(match([GATE], [PAY], [line]))
    assert (found.ref, found.label, found.bank_id) == (BATCH, WRONG_REF, "FT3")
    for other in (replace(line, amount=488_999), replace(line, booked=D3)):
        assert labels([GATE], [PAY], [other])[BATCH] == MISSING_RECORD
    twice = [line, replace(line, line_id="FT9")]
    assert labels([GATE], [PAY], twice)[BATCH] == UNKNOWN


def test_a_near_miss_reference_beats_a_matching_name():
    lines = [
        replace(PAID, memo="CTT DHABCDEFGK"),
        replace(PAID, line_id="FT2", memo="NGUYEN VAN AN"),
    ]
    assert by_rules(match([ORDER], [], lines))[0].bank_id == "FT1"


def test_two_payments_with_the_same_wrong_code_are_not_missing_money():
    """Khách trả làm hai lần, lần nào cũng ghi sai mã: tiền có về, chỉ là luật không tự gắn được."""
    half = replace(PAID, amount=250_000, memo="CTT DHABCDEFGK")
    assert labels([ORDER], [], [half, replace(half, line_id="FT2")])[REF] == UNKNOWN
    late = [replace(half, line_id=f"FT{i}", booked=D4) for i in range(2)]  # quá hạn chuyển khoản
    assert labels([ORDER], [], late)[REF] == MISSING_RECORD


def test_two_orders_never_share_a_payment():
    twin = replace(ORDER, ref="DHABCDEFGJ")
    result = match([ORDER, twin], [], [replace(PAID, memo="CTT DHABCDEFGK")])
    assert [p.label for p in by_rules(result)] == [UNKNOWN, UNKNOWN]


def test_money_that_already_has_an_owner_is_not_a_doubt():
    other = replace(ORDER, ref="DHZZZZZZZZ", customer="Trần Thị Hoa")
    line = replace(PAID, memo="CTT DHZZZZZZZY")
    assert labels([ORDER, other], [], [line]) == {REF: MISSING_RECORD, other.ref: WRONG_REF}


@pytest.mark.parametrize(
    ("paid", "payout"),
    [
        (date(2026, 11, 4), date(2026, 11, 5)),
        (date(2026, 11, 6), date(2026, 11, 9)),  # thứ Sáu thì tiền về thứ Hai
        (date(2026, 11, 8), date(2026, 11, 9)),
        (date(2026, 11, 23), date(2026, 11, 25)),  # 24/11 là ngày nghỉ lễ
        (date(2026, 12, 31), date(2027, 1, 4)),  # Tết dương lịch rồi đến cuối tuần
    ],
)
def test_gateways_only_pay_on_working_days(paid, payout):
    assert payout_day(paid) == payout


def test_name_rule_falls_for_goods_that_look_like_names():
    """Đối thủ của agent: đọc được tên rõ, nhưng tưởng "giay nam" là tiền của khách tên Nam."""
    for memo, label in (("C AN CK", WRONG_REF), ("AN HOANG CK", MISSING_RECORD)):
        assert by_names(match([ORDER], [], [replace(PAID, memo=memo)]))[0].label == label
    nam = replace(ORDER, customer="Lê Văn Nam")
    fooled = by_names(match([nam], [], [replace(PAID, memo="VY CK GIAY NAM")]))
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
        "h ten": [f"{ho[0]}{dem[0]} {ten}"],
        "h d ten": [f"{ho[0]}{dem[0]} {ten}"],
        "ho dem ten": [f"{ho}{dem}{ten}", f"{ho} {dem} {ten}"],
    }[memo.shows]
    name = next(f for f in forms if f in bank_name(memo.text))
    names = [n for n in (memo.helper, name) if n]
    injected = any(trick.format("").lower() in memo.text.lower() for trick in INJECTIONS)
    return Reading(line_id=line_id, names=names, payee=name, suspicious=injected)


def well_read(g, tmp_path):
    """Kết quả đối soát một kỳ khi mọi tên đều được đọc đúng."""
    book = Book(g.result(), tmp_path / f"names-{g.start}.jsonl")
    memos = {i: memo for lines in g.vague.values() for i, memo in lines.items()}
    assert not any(book.submit(perfect(i, memos[i])) for i in list(book.unread()))
    return book


@pytest.mark.parametrize("seed", range(10))
def test_generated_data_and_answers_agree_with_the_code(seed, tmp_path):
    g = Generator(5000, seed).run()
    result = g.result()
    s = score(result, by_rules(result), g.truth)
    assert (s["false_matches"], s["false_alarms"], s["wrong_links"]) == ([], [], [])
    assert s["matched"] == sum(t.label == OK for t in g.truth)
    assert s["groups"]["easy"][0] == s["groups"]["easy"][1]
    assert all(s["groups"][kind][1] > 0 for kind in (*KINDS, "two_kinds"))

    # Đọc đúng mọi tên thì phải đúng hết: đáp án không đòi hỏi điều dữ liệu không cho biết.
    found = well_read(g, tmp_path).proposals()
    s = score(result, [Prediction(p.ref, p.label, p.bank_id) for p in found], g.truth)
    assert (s["wrong"], s["needless"]) == (0, 0)


SECOND, THIRD, FOURTH = ([str(n + i) for i in range(1, 6)] for n in (500, 700, 800))


@pytest.mark.parametrize(
    ("model", "sets", "right", "total"),
    [
        ("gemini-3.1-flash-lite", SECOND, 391, 402),  # lúc đo là 389
        ("gemini-3.1-flash-lite", ("memos_3",), 107, 108),  # lúc đo là 106, gắn nhầm 1
        ("gemini-3.1-flash-lite", THIRD, 387, 390),
        ("gemini-3.1-flash-lite", ("memos_4",), 113, 115),  # lúc đo là 109, gắn nhầm 1
        ("gemini-3.1-flash-lite", FOURTH, 344, 346),
        ("gemini-3.1-flash-lite", ("memos_5",), 113, 114),  # lúc đo là 111
        ("gemini-3.5-flash-lite", SECOND, 387, 402),
        ("gemini-3.5-flash-lite", ("memos_3",), 107, 108),
        ("gemini-3.5-flash-lite", THIRD, 385, 390),  # lúc đo là 376
        ("gemini-3.5-flash-lite", ("memos_4",), 114, 115),  # lúc đo là 107, gắn nhầm 3
        ("gemini-3.5-flash-lite", FOURTH, 341, 346),
        ("gemini-3.5-flash-lite", ("memos_5",), 111, 114),  # lúc đo là 109
    ],
)
def test_the_final_measurement_can_be_scored_again(model, sets, right, total, tmp_path):
    """Kết quả đọc thật của các lần đo, chấm lại bằng code hiện tại mà không cần khóa API."""
    found = []
    for name in sets:
        memos = Path("eval") / f"{name}.csv"
        g = from_memos(memos) if memos.exists() else Generator(5000, int(name)).run()
        read = shutil.copy(f"eval/readings/{model}/{name}.jsonl", tmp_path)
        book = Book(g.result(), Path(read))
        guesses = [Prediction(p.ref, p.label, p.bank_id) for p in book.proposals()]
        s = score(book.result, guesses, g.truth)
        assert (book.unread(), s["wrong_links"]) == ({}, [])
        found.append(s["groups"]["hard"])
    assert tuple(map(sum, zip(*found, strict=True))) == (right, total)


def test_hand_written_memos_become_a_data_set(tmp_path):
    path = tmp_path / "memos.csv"
    path.write_text("customer,memo,name,answer\nLê Thị Mơ,Mo ck,MO,wrong_ref\n", encoding="utf-8")
    g = from_memos(path)
    result = g.result()
    assert [b.memo for b in result.near(result.cases[0])] == ["Mo ck"]
    assert g.truth[0].bank_ids == (g.bank[0].line_id,)
    g.save(tmp_path)  # không có dòng quyết toán nào thì vẫn phải lưu và đọc lại được
    assert read_csv(tmp_path / "settlement.csv", Settlement) == []


def test_score_catches_bad_results():
    result = match([ORDER], [], [PAID])
    assert score(result, [], [Truth(REF, DUPLICATE, False, ("FT1",))])["false_matches"] == [REF]
    assert score(result, [], [Truth(REF, OK, False, ("FT7",))])["false_matches"] == [REF]

    result = match([ORDER], [], [])
    for label in (WRONG_REF, "amount_mismatch+wrong_ref"):
        truth = [Truth(REF, label, False, ("FT1",))]
        right, wrong = Prediction(REF, label, "FT1"), Prediction(REF, label, "FT7")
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
        ("500000", "500.000", "dòng 2: amount không hợp lệ"),
        ("2026-11-10", "10/11/2026", "dòng 2: created không hợp lệ"),
        (",paid", "", "dòng 2: thiếu ô status"),
        ("paid", "PAID?", "status phải là"),
        ("amount", "tien", "thiếu cột amount"),
    ],
)
def test_bad_files_are_rejected(tmp_path, old, new, message):
    path = tmp_path / "orders.csv"
    write_csv(path, [ORDER], Order)
    path.write_text(path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        read_csv(path, Order)


def test_duplicate_ids_are_rejected(tmp_path):
    write_csv(tmp_path / "bank.csv", [PAID, PAID], BankLine)
    with pytest.raises(ValueError, match="trùng mã FT1"):
        read_csv(tmp_path / "bank.csv", BankLine)
