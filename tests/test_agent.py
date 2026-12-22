import asyncio
import io
import json
import urllib.error
from dataclasses import replace

import pytest
from mcp import Client
from test_recon import BANK, D2, ORDER, PAY, REF, REFUND

from recon import gemini
from recon.agent import MAX_TURNS, declaration, investigate
from recon.baseline import by_rules
from recon.match import reconcile
from recon.models import (
    ACTIONS,
    DUPLICATE,
    MISSING_RECORD,
    TIMING,
    UNKNOWN,
    WRONG_REF,
    BankLine,
    write_csv,
)
from recon.proposals import ProposalBook, same_person
from recon.server import build_server, load_book

OURS = BankLine("FT5", D2, 489_000, "C AN CK TIEN DON HANG")
OTHER_AMOUNT = BankLine("FT6", D2, 490_000, "C AN CK TIEN DON HANG")


def make_book(tmp_path, orders=(ORDER,), settlement=(PAY,), bank=(OURS, OTHER_AMOUNT)):
    result = reconcile(list(orders), list(settlement), list(bank))
    return ProposalBook(result, tmp_path / "proposals.jsonl")


def step(name, **args):
    return {"role": "model", "parts": [{"functionCall": {"id": "c1", "name": name, "args": args}}]}


def propose(label, ref=REF, **payers):
    rows = [{"line_id": k, "payer": v} for k, v in payers.items()]
    return step("propose", ref=ref, payers=rows, label=label, reason="lý do")


def drive(book, *replies):
    """Chạy agent với mô hình giả trả lời theo kịch bản; hết kịch bản thì lặp câu cuối."""
    seen = []

    def llm(system, contents, tools):
        seen.append(json.loads(json.dumps(contents)))
        return replies[min(len(seen), len(replies)) - 1], {"promptTokenCount": 10}

    async def main():
        async with Client(build_server(book)) as client:
            return await investigate(client, llm, REF)

    return asyncio.run(main()), seen


def test_agent_searches_then_proposes(tmp_path):
    book = make_book(tmp_path)
    trace, seen = drive(
        book,
        step("search_unlinked_bank", booked="2026-11-11", amount=489_000),
        propose(WRONG_REF, FT5="AN"),
    )
    assert (trace.turns, trace.rejected, trace.tokens_in) == (2, 0, 20)
    assert book.saved[REF].bank_id == "FT5"
    answer = seen[1][-1]["parts"][0]["functionResponse"]
    assert answer["id"] == "c1"
    found = json.loads(answer["response"]["result"])
    assert [line["line_id"] for line in found["lines"]] == ["FT5"]


def test_wrong_proposals_are_refused_and_nothing_is_saved(tmp_path):
    book = make_book(tmp_path, bank=(replace(OURS, memo="C VY CK TIEN DON HANG"), OTHER_AMOUNT))
    trace, seen = drive(
        book,
        propose(WRONG_REF, FT5="VY"),  # tiền của người khác
        propose(WRONG_REF, FT6="AN"),  # đúng tên nhưng sai số tiền
        propose(WRONG_REF, FT5="AN"),  # tên bịa
        propose(UNKNOWN, ref="DHKHACXXXX"),  # mã đơn khác
        step("approve_all"),
        propose(MISSING_RECORD, FT5="VY"),
    )
    assert trace.rejected == 4
    assert "error" in seen[5][-1]["parts"][0]["functionResponse"]["response"]
    assert [p.label for p in book.saved.values()] == [MISSING_RECORD]


def test_agent_that_never_concludes_is_handed_to_a_person(tmp_path):
    book = make_book(tmp_path)
    trace, _ = drive(book, {"role": "model", "parts": [{"text": "Để tôi nghĩ"}]})
    assert (trace.turns, trace.gave_up) == (MAX_TURNS, True)
    assert book.saved[REF].label == UNKNOWN


def test_server_only_offers_reading_and_proposing(tmp_path):
    async def names():
        async with Client(build_server(make_book(tmp_path))) as client:
            return {t.name for t in (await client.list_tools()).tools}

    assert asyncio.run(names()) == {"get_case", "search_unlinked_bank", "propose"}


def test_labels_must_fit_the_numbers(tmp_path):
    book = make_book(tmp_path)
    for label in (TIMING, DUPLICATE, "refund_unrecorded", "fee_mismatch"):
        with pytest.raises(ValueError, match="không khớp với kết luận"):
            book.check(REF, label, "lý do", {})
    refunded = make_book(tmp_path, settlement=(PAY, REFUND), bank=(BANK,))
    assert refunded.check(REF, "refund_unrecorded", "lý do", {}) == ""


def test_payment_that_fits_two_customers_needs_a_person(tmp_path):
    other = replace(ORDER, ref="DHZZZZZZZZ", customer="Trần Thị An")
    settlement = (PAY, replace(PAY, txn_id="GW2", ref=other.ref))
    book = make_book(tmp_path, (ORDER, other), settlement)
    for ref in (REF, other.ref):  # đơn chạy trước cũng không được nhận
        with pytest.raises(ValueError, match="kết luận phải là unknown"):
            book.check(ref, WRONG_REF, "lý do", {"FT5": "AN"})
        assert book.check(ref, UNKNOWN, "lý do", {"FT5": "AN"}) == ""


def test_unknown_is_not_a_way_around_the_names(tmp_path):
    book = make_book(tmp_path)
    with pytest.raises(ValueError, match="kết luận phải là wrong_ref"):
        book.check(REF, UNKNOWN, "lý do", {"FT5": "AN"})
    assert book.check(REF, UNKNOWN, "lý do", {}) == ""


def test_saved_proposals_are_remembered(tmp_path):
    book = make_book(tmp_path)
    book.add(REF, WRONG_REF, "lý do", {"FT5": "AN"})
    with pytest.raises(ValueError, match="đã có đề xuất"):
        book.add(REF, UNKNOWN, "lý do", {})
    again = make_book(tmp_path)
    assert (again.saved, again.claimed) == (book.saved, {"FT5": REF})
    with pytest.raises(ValueError, match="bộ dữ liệu khác"):
        make_book(tmp_path, orders=(), settlement=())
    # Dòng đã đề xuất cho đơn khác thì không nhận lại được.
    fresh = make_book(tmp_path / "x")
    fresh.claimed = {"FT5": "DHZZZZZZZZ"}
    with pytest.raises(ValueError, match="kết luận phải là unknown"):
        fresh.check(REF, WRONG_REF, "lý do", {"FT5": "AN"})


def test_two_lines_of_the_same_customer_need_a_person(tmp_path):
    twin = replace(OURS, line_id="FT7", memo="NGUYEN V. AN MUA HANG")
    for claimed in ({}, {"FT7": "DHZZZZZZZZ"}):
        book = make_book(tmp_path, bank=(OURS, twin))
        book.claimed = claimed
        payers = {"FT5": "AN", "FT7": "NGUYEN V. AN"}
        with pytest.raises(ValueError, match="kết luận phải là unknown"):
            book.check(REF, WRONG_REF, "lý do", payers)
        assert book.check(REF, UNKNOWN, "lý do", payers) == ""


@pytest.mark.parametrize(
    ("customer", "payer", "expected"),
    [
        ("Vũ Thị Phúc", "VU T. PHUC", True),
        ("Vũ Thị Phúc", "PHUC VU", True),
        ("Vũ Thị Phúc", "phuc", True),
        ("Hồ Thị Hà", "C HA", True),
        # Các lỗi đo được với Gemini ở seed 11 và 12.
        ("Vũ Thị Phúc", "HOANG T. PHUC", False),
        ("Lê Ngọc Chi", "NGUYEN N. CHI", False),
        ("Phạm Quốc Vy", "AN", False),
        ("Hoàng Thị Phúc", "BINH", False),
        # Trùng họ và tên gọi nhưng khác tên đệm.
        ("Nguyễn Văn An", "NGUYEN M. AN", False),
        # Chỉ trùng họ, hoặc không có tên.
        ("Phạm Thị Hà", "PHAM", False),
        ("Phạm Thị Hà", "", False),
    ],
)
def test_same_person(customer, payer, expected):
    assert same_person(customer, payer) == expected


def test_names_must_be_copied_in_full_for_every_line(tmp_path):
    stranger = replace(OURS, memo="HOANG T. AN MUA HANG")
    book = make_book(tmp_path, bank=(stranger,))
    for payers, message in (
        ({}, "đúng các dòng: FT5"),
        ({"FT5": "AN"}, "chép thiếu chữ"),
        ({"FT5": "OANG"}, "không có trong nội dung"),
        ({"FT5": "HOANG T. AN"}, "kết luận phải là missing_record"),
        ({"FT5": ""}, "kết luận phải là missing_record"),
    ):
        with pytest.raises(ValueError, match=message):
            book.check(REF, WRONG_REF, "lý do", payers)
    # Họ đứng sau tên gọi cũng không được bỏ.
    book = make_book(tmp_path, bank=(replace(OURS, memo="AN HOANG TT DON HANG"),))
    with pytest.raises(ValueError, match="chép thiếu chữ"):
        book.check(REF, WRONG_REF, "lý do", {"FT5": "AN"})
    # "AN NGUYEN" mà chép là "NGUYEN" thì sẽ báo nhầm là tiền chưa về cho khách tên An.
    book = make_book(tmp_path, bank=(replace(OURS, memo="AN NGUYEN TT DON HANG"),))
    with pytest.raises(ValueError, match="chép thiếu chữ"):
        book.check(REF, MISSING_RECORD, "lý do", {"FT5": "NGUYEN"})


def test_agent_cannot_see_a_line_the_rules_already_linked(tmp_path):
    other = replace(ORDER, ref="DHZZZZZZZZ", customer="Lê Thị Vy")
    write_csv(tmp_path / "orders.csv", [ORDER, other])
    write_csv(tmp_path / "settlement.csv", [PAY, replace(PAY, txn_id="GW2", ref=other.ref)])
    write_csv(tmp_path / "bank.csv", [replace(OURS, memo="CTT DHZZZZZZZY")])
    book = load_book(tmp_path, "unknown")
    assert book.unlinked == {}
    # Giấu dòng đó khỏi agent không được làm luật đổi kết luận.
    assert {p.ref: p.bank_id for p in by_rules(book.result)}[other.ref] == "FT5"
    assert load_book(tmp_path, "all").unlinked.keys() == {"FT5"}


def test_old_result_files_still_open(tmp_path):
    old = {"ref": REF, "label": UNKNOWN, "bank_id": "", "reason": "r", "action": "a", "quote": "q"}
    (tmp_path / "proposals.jsonl").write_text(json.dumps(old) + "\n", encoding="utf-8")
    assert make_book(tmp_path).saved[REF].payers == {}


def test_gemini_gets_a_schema_without_refs(tmp_path):
    async def tools():
        async with Client(build_server(make_book(tmp_path))) as client:
            return {t.name: declaration(t) for t in (await client.list_tools()).tools}

    schema = asyncio.run(tools())["propose"]["parameters"]
    assert "$ref" not in json.dumps(schema)
    assert set(schema["properties"]["label"]["enum"]) == set(ACTIONS)
    assert schema["required"] == ["ref", "payers", "label", "reason"]
    item = schema["properties"]["payers"]["items"]
    assert (item["type"], item["required"]) == ("object", ["line_id", "payer"])


def fake_gemini(monkeypatch, *outcomes):
    calls = []

    def urlopen(request, timeout):
        calls.append(request)
        outcome = outcomes[len(calls) - 1]
        if isinstance(outcome, int):
            raise urllib.error.HTTPError("url", outcome, "lỗi", {}, io.BytesIO(b"chi tiet"))
        return io.BytesIO(json.dumps(outcome).encode())

    monkeypatch.setenv("GEMINI_API_KEY", "khoa-bi-mat")
    monkeypatch.setattr(gemini, "load_env", lambda: None)
    monkeypatch.setattr(gemini.time, "sleep", lambda s: None)
    monkeypatch.setattr(gemini.urllib.request, "urlopen", urlopen)
    return gemini.Gemini(), calls


def test_gemini_retries_when_busy_and_stops_on_bad_key(monkeypatch):
    good = {"candidates": [{"content": {"role": "model", "parts": []}}], "usageMetadata": {"a": 1}}
    llm, calls = fake_gemini(monkeypatch, 429, 503, good)
    assert llm("s", [], []) == (good["candidates"][0]["content"], {"a": 1})
    assert len(calls) == 3

    llm, calls = fake_gemini(monkeypatch, 403)
    with pytest.raises(gemini.LLMError, match="HTTP 403") as error:
        llm("s", [], [])
    assert len(calls) == 1
    assert "khoa-bi-mat" not in str(error.value)

    llm, _ = fake_gemini(monkeypatch, {"candidates": [{"finishReason": "SAFETY"}]})
    with pytest.raises(gemini.LLMError, match="không trả nội dung"):
        llm("s", [], [])


def test_env_file(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "cu")
    path = tmp_path / ".env"
    path.write_text('\ufeff# GEMINI_MODEL=x\nGEMINI_API_KEY = "moi"\n', encoding="utf-8")
    gemini.load_env(path)
    assert gemini.os.environ["GEMINI_API_KEY"] == "moi"
