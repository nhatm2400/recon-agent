import csv
from dataclasses import replace

import pytest
from starlette.testclient import TestClient
from test_ledger import make_ledger
from test_proposals import OTHER_ORDER, OTHER_PAY
from test_recon import BANK, ORDER, PAY, REF

from recon.ledger import Ledger
from recon.match import reconcile
from recon.models import MISSING_RECORD, WRONG_REF
from recon.proposals import Book
from recon.web import PAGE, build_app


def browser(ledger):
    return TestClient(build_app(ledger), base_url="http://localhost")


@pytest.fixture
def client(tmp_path):
    return browser(make_ledger(tmp_path))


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
    assert decide(client, good, actor=" ").status_code == 409
    assert client.get("/api/cases/DHKHACXXXX").status_code == 404
    assert client.get("/api/cases").json()["done"] == 0


def test_only_rule_based_proposals_can_be_approved_in_bulk(tmp_path):
    orders = [ORDER, OTHER_ORDER, replace(ORDER, ref="DHYYYYYYYY")]
    fees = [replace(PAY, txn_id=f"GW{o.ref}", ref=o.ref, fee=16_000, net=484_000) for o in orders]
    lines = [
        replace(BANK, line_id=f"FT{o.ref}", amount=484_000, memo=f"CTT {o.ref}") for o in orders
    ]
    book = Book(reconcile(orders, fees, lines), tmp_path / "names-x.jsonl")
    client = browser(Ledger(book, tmp_path / "ledger.db"))
    assert decide(client, *(pick(client, o.ref) for o in orders)).json() == {"saved": 3}

    (tmp_path / "x").mkdir()
    both = {"orders": (ORDER, OTHER_ORDER), "settlement": (PAY, OTHER_PAY)}
    client = browser(make_ledger(tmp_path / "x", "C VY CK", names=("VY",), **both))
    answer = decide(client, pick(client), pick(client, OTHER_ORDER.ref))
    assert "phải duyệt từng đơn" in answer.json()["error"]


def test_search_and_export(tmp_path):
    order = replace(ORDER, customer="=HYPERLINK(A1)An")
    client = browser(make_ledger(tmp_path, orders=(order,)))
    for text, count in (("hyperlink", 1), (REF[:6].lower(), 1), ("500000", 1), ("Vy", 0)):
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
