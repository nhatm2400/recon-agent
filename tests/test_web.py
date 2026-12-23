import csv
from dataclasses import replace
from datetime import timedelta

import pytest
from starlette.testclient import TestClient
from test_ledger import make_ledger
from test_proposals import OTHER_ORDER
from test_recon import BATCH, D4, GATE, ORDER, PAID, PAY, PAYOUT, REF, REFUND, match

from recon.ledger import Ledger
from recon.models import ACTIONS, FEE_MISMATCH, MISSING_RECORD, WRONG_REF
from recon.proposals import Book
from recon.web import PAGE, build_app


def browser(ledger):
    return TestClient(build_app(ledger), base_url="http://localhost")


@pytest.fixture
def client(tmp_path):
    return browser(make_ledger(tmp_path))


def gateway(tmp_path, orders, *more, **change):
    """Trang duyệt cho các đơn trả qua cổng, mỗi đơn một giao dịch bị sửa theo `change`."""
    rows = [replace(PAY, txn_id=f"GW{o.ref}", ref=o.ref, **change) for o in orders]
    book = Book(match(orders, [*rows, *more], []), tmp_path / "names-x.jsonl")
    return browser(Ledger(book, tmp_path / "ledger.db"))


def pick(client, ref=REF, **change):
    case = client.get(f"/api/cases/{ref}").json()
    return {k: case[k] for k in ("ref", "label", "bank_id", "digest")} | change


def decide(client, *choices, actor="Lan", **kwargs):
    return client.post("/api/decide", json={"actor": actor, "choices": choices}, **kwargs)


def test_a_case_is_shown_approved_and_undone(client):
    found = client.get("/api/cases", params={"group": WRONG_REF}).json()
    assert (found["groups"][WRONG_REF], found["done"]) == (1, 0)
    assert (found["rows"][0]["ref"], found["rows"][0]["by_model"]) == (REF, True)
    line = client.get(f"/api/cases/{REF}").json()["facts"]["possible_bank"][0]
    assert (line["reading"]["payee"], line["linked_to"]) == ("AN", "")

    assert decide(client, pick(client)).json() == {"saved": 1}
    case = client.get(f"/api/cases/{REF}").json()
    assert (case["decision"]["actor"], case["facts"]["possible_bank"][0]["linked_to"]) == (
        "Lan",
        REF,
    )
    assert client.get("/api/cases", params={"group": "done"}).json()["done"] == 1
    assert client.post("/api/undo", json={"actor": "Lan", "ref": REF, "note": "nhầm"}).is_success
    audit = client.get("/api/audit").json()
    assert (audit["problems"], [x["event"] for x in audit["lines"]]) == ([], ["undo", "approve"])


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"digest": "cu"}, "đã đổi từ lúc bạn mở"),
        ({"label": MISSING_RECORD, "bank_id": ""}, "phải ghi lý do"),
    ],
)
def test_refusals_reach_the_person_as_text(client, change, message):
    answer = decide(client, pick(client, **change))
    assert (answer.status_code, message in answer.json()["error"]) == (409, True)


def test_requests_from_other_sites_or_malformed_are_rejected(client):
    good = pick(client)
    body = '{"actor": "Lan", "choices": []}'
    # Form của trang khác chỉ gửi được các kiểu nội dung này.
    for kind in ("text/plain", "application/x-www-form-urlencoded"):
        answer = client.post("/api/decide", content=body, headers={"content-type": kind})
        assert answer.status_code == 415
    assert client.get("/", headers={"host": "trang-la.example"}).status_code == 400
    assert decide(client, good | {"label": ["x"]}).status_code == 400
    assert client.post("/api/decide", json=[1]).status_code == 400
    assert (
        client.post(
            "/api/decide", content="{", headers={"content-type": "application/json"}
        ).status_code
        == 400
    )
    assert decide(client, good | {"note": "x" * 1_000_000}).status_code == 413
    assert decide(client, good, actor=" ").status_code == 409
    assert client.get("/api/cases/DHKHACXXXX").status_code == 404
    assert client.get("/api/cases").json()["done"] == 0


def test_only_rule_based_proposals_can_be_approved_in_bulk(tmp_path):
    orders = [replace(GATE, ref=ref) for ref in (REF, "DHXXXXXXXX", "DHYYYYYYYY")]
    client = gateway(tmp_path, orders, fee=16_000, net=484_000)
    assert decide(client, *(pick(client, o.ref) for o in orders)).json() == {"saved": 3}

    (tmp_path / "x").mkdir()
    both = {"orders": (ORDER, OTHER_ORDER)}
    client = browser(make_ledger(tmp_path / "x", "C VY CK", names=("VY",), **both))
    answer = decide(client, pick(client), pick(client, OTHER_ORDER.ref))
    assert "phải duyệt từng đơn" in answer.json()["error"]


def test_a_whole_group_is_approved_only_as_it_was_seen(tmp_path):
    orders = [replace(GATE, ref=ref) for ref in (REF, "DHXXXXXXXX", "DHYYYYYYYY")]
    client = gateway(tmp_path, orders, fee=16_000, net=484_000)

    def approve(sure):
        return client.post(
            "/api/decide-group",
            json={"actor": "Lan", "group": FEE_MISMATCH, "seal": sure["seal"]},
        )

    query = {"group": FEE_MISMATCH, "take": 2}
    seen = client.get("/api/cases", params=query).json()
    assert (len(seen["rows"]), seen["total"]) == (2, 3)  # chỉ hiện 2 mục nhưng dấu tính cả nhóm
    assert (seen["sure"]["count"], seen["sure"]["amount"]) == (3, 1_500_000)
    decide(client, pick(client))
    assert "đã đổi từ lúc bạn mở" in approve(seen["sure"]).json()["error"]
    again = client.get("/api/cases", params=query).json()
    assert approve(again["sure"]).json() == {"saved": 2}
    assert client.get("/api/cases", params=query).json()["done"] == 3
    assert approve(again["sure"]).status_code == 409  # nhóm đã hết, bấm lại không ghi gì


def test_proposals_based_on_the_model_are_left_out_of_a_group(client):
    found = client.get("/api/cases", params={"group": WRONG_REF}).json()
    assert (found["total"], found["sure"]["count"]) == (1, 0)
    answer = {"actor": "Lan", "group": WRONG_REF, "seal": found["sure"]["seal"]}
    assert client.post("/api/decide-group", json=answer).status_code == 409


@pytest.mark.parametrize(
    ("orders", "bank", "gone"),
    [
        ([ORDER], [PAID], True),  # xuất lại sao kê thì đơn khớp sạch
        ([replace(ORDER, customer="Lê Vy")], [replace(PAID, memo="C AN CK")], False),
    ],
)
def test_a_decision_on_old_data_must_be_made_again(tmp_path, orders, bank, gone):
    ledger = make_ledger(tmp_path)
    decide(browser(ledger), pick(browser(ledger)))
    book = Book(match(orders, [], bank), tmp_path / "names-y.jsonl")
    client = browser(Ledger(book, tmp_path / "ledger.db"))

    found = client.get("/api/cases", params={"group": "changed"}).json()
    assert (found["changed"], found["done"], found["rows"][0]["ref"]) == (1, 0, REF)
    assert client.get(f"/api/cases/{REF}").json()["decision"]["actor"] == "Lan"
    totals = client.get("/api/summary").json()
    assert totals["total"] == totals["statement"] == 500_000
    assert len(client.get("/api/export.csv").text.splitlines()) == 1  # chỉ có dòng tiêu đề
    assert client.post("/api/undo", json={"actor": "Lan", "ref": REF, "note": "cũ"}).is_success
    found = client.get("/api/cases", params={"group": "changed"}).json()
    assert (found["changed"], sum(found["groups"].values())) == (0, 0 if gone else 1)


def test_summary_and_money_nobody_claims(tmp_path):
    client = browser(make_ledger(tmp_path, "C AN CK", "=1+1", names=("AN", "")))
    found = client.get("/api/summary").json()
    assert found["total"] == found["statement"] == 1_000_000
    assert found["unclaimed"] == {"count": 1, "amount": 500_000}
    text = client.get("/api/unclaimed.csv").content.decode("utf-8-sig")
    [row] = csv.DictReader(text.splitlines())
    assert (row["ma_dong"], row["noi_dung"]) == ("FT1", "'=1+1")


def test_a_person_finds_and_links_a_line_from_the_whole_statement(tmp_path):
    late = replace(PAID, booked=D4, memo="Minh ck tien ao")
    more = [
        replace(late, line_id="FT8", booked=D4 + timedelta(days=9), memo="CK"),
        replace(late, line_id="FT9", amount=480_000, memo="Vy ck tien ao"),
        replace(late, line_id="OUT", amount=-500_000),
        replace(late, line_id="CO", memo=f"{OTHER_ORDER.ref} ck"),  # đã rõ là của đơn khác
    ]
    rows = [ORDER, OTHER_ORDER, replace(ORDER, ref="DHXXXXXXXX")]
    book = Book(match(rows, [], [late, *more]), tmp_path / "names-x.jsonl")
    client = browser(Ledger(book, tmp_path / "ledger.db"))

    def find(text, ref=REF):
        return client.get(f"/api/lines/{ref}", params={"q": text}).json()["rows"]

    for text, ids in (
        ("", ["FT1", "FT8"]),  # đúng số tiền, ngày gần nhất trước
        ("ao", ["FT1", "FT9"]),
        ("480.000 đ", ["FT9"]),
        ("ft9", ["FT9"]),
        ("Lan", []),
    ):
        assert [line["line_id"] for line in find(text)] == ids
    assert find("", OTHER_ORDER.ref) == []  # đơn này đã có tiền
    assert client.get("/api/lines/DHKHACXXXX").status_code == 404

    [line] = find("vy")
    assert (line["label"], line["claimed_by"]) == ("amount_mismatch+wrong_ref", "")
    choice = {"ref": REF, "note": "đã gọi"} | {k: line[k] for k in ("label", "bank_id", "digest")}
    assert decide(client, choice).json() == {"saved": 1}
    shown = client.get(f"/api/cases/{REF}").json()["facts"]["possible_bank"]
    assert [(b["line_id"], b["linked_to"]) for b in shown] == [("FT9", REF)]
    assert find("vy", "DHXXXXXXXX")[0]["linked_to"] == REF
    totals = client.get("/api/summary").json()
    assert totals["total"] == totals["statement"]


def test_batches_and_orders_inside_them(tmp_path):
    """Lô thiếu đúng một giao dịch thì chỉ ra giao dịch đó; đơn thì cho biết lô của nó ra sao."""
    other = replace(GATE, ref="DHXXXXXXXX", amount=100_000)
    back = replace(REFUND, gross=-1_000, net=-1_000)
    small = replace(PAY, txn_id="GW3", ref=other.ref, gross=100_000, fee=2_200, net=97_800)
    result = match([GATE, other], [PAY, back, small], [replace(PAYOUT, amount=488_000)])
    client = browser(Ledger(Book(result, tmp_path / "names-x.jsonl"), tmp_path / "ledger.db"))
    batch = client.get(f"/api/cases/{BATCH}").json()
    assert (batch["batch"]["count"], batch["amount"]) == (3, 585_800)
    assert "thiếu 97.800 đ. Đúng bằng giao dịch GW3 của đơn DHXXXXXXXX" in batch["reason"]
    assert [s["txn_id"] for s in batch["facts"]["settlement"]] == ["GW3"]
    order = client.get(f"/api/cases/{REF}").json()
    [found] = order["batches"]
    assert (found["ref"], found["bad"], found["booked"]) == (BATCH, True, "2026-11-11")
    assert [s["agreed"] for s in order["facts"]["settlement"]] == [11_000, 0]


def test_orders_with_two_problems_have_their_own_group(tmp_path):
    client = gateway(tmp_path, [GATE], REFUND, fee=16_000, net=484_000)
    found = client.get("/api/cases", params={"group": "several"}).json()
    assert (found["total"], found["rows"][0]["label"]) == (1, "fee_mismatch+refund_unrecorded")
    option = client.get(f"/api/cases/{REF}").json()["options"][0]
    assert option["actions"] == [ACTIONS["fee_mismatch"], ACTIONS["refund_unrecorded"]]


def test_search_and_export(tmp_path):
    order = replace(ORDER, customer="=HYPERLINK(A1)An")
    client = browser(make_ledger(tmp_path, orders=(order,)))
    texts = ("hyperlink", 1), (REF[:6].lower(), 1), ("500000", 1), ("500.000 đ", 1), ("Vy", 0)
    for text, count in texts:
        assert client.get("/api/cases", params={"q": text}).json()["total"] == count
    decide(client, pick(client, note="đã gọi"))
    text = client.get("/api/export.csv").content.decode("utf-8-sig")
    [row] = csv.DictReader(text.splitlines())
    assert (row["ma_don"], row["khach"]) == (REF, "'=HYPERLINK(A1)An")
    assert (row["nguoi_duyet"], row["ghi_chu"]) == ("Lan", "đã gọi")


def test_page_has_no_inline_code_and_never_builds_html_from_data(client):
    page = client.get("/")
    assert "default-src 'self'" in page.headers["content-security-policy"]
    assert "style=" not in page.text and "<script>" not in page.text
    for name in ("app.js", "style.css"):
        assert client.get(f"/page/{name}").is_success
    code = (PAGE / "app.js").read_text(encoding="utf-8")
    assert not any(word in code for word in ("innerHTML", "outerHTML", "insertAdjacentHTML"))
