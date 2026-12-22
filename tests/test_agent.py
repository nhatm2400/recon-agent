import asyncio
import io
import json
import urllib.error

import pytest
from mcp import Client
from test_recon import BANK, D2, ORDER, PAY, REF, REFUND

from recon import gemini
from recon.agent import MAX_TURNS, investigate
from recon.match import reconcile
from recon.models import DUPLICATE, MISSING_RECORD, TIMING, UNKNOWN, WRONG_REF, BankLine
from recon.proposals import ProposalBook
from recon.server import build_server

OURS = BankLine("FT5", D2, 489_000, "C AN CK TIEN DON HANG")
OTHER_AMOUNT = BankLine("FT6", D2, 490_000, "C AN CK TIEN DON HANG")


def make_book(tmp_path, orders=(ORDER,), settlement=(PAY,), bank=(OURS, OTHER_AMOUNT)):
    result = reconcile(list(orders), list(settlement), list(bank))
    return ProposalBook(result, tmp_path / "proposals.jsonl")


def step(name, **args):
    return {"role": "model", "parts": [{"functionCall": {"id": "c1", "name": name, "args": args}}]}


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
        step("propose", ref=REF, label=WRONG_REF, bank_id="FT5", reason="Tên AN, đúng ngày, tiền"),
    )
    assert (trace.turns, trace.rejected, trace.tokens_in) == (2, 0, 20)
    assert book.saved[REF].bank_id == "FT5"
    answer = seen[1][-1]["parts"][0]["functionResponse"]
    assert answer["id"] == "c1"
    found = json.loads(answer["response"]["result"])
    assert [line["line_id"] for line in found["lines"]] == ["FT5"]


def test_wrong_proposals_are_refused_and_nothing_is_saved(tmp_path):
    book = make_book(tmp_path)
    trace, seen = drive(
        book,
        step("propose", ref=REF, label=WRONG_REF, bank_id="FT6", reason="sai số tiền"),
        step("propose", ref=REF, label=WRONG_REF, bank_id="FT_BIA", reason="dòng không có thật"),
        step("propose", ref="DHKHACXXXX", label=UNKNOWN, reason="mã đơn khác"),
        step("approve_all"),
        step("propose", ref=REF, label=MISSING_RECORD, reason="không có tiền về"),
    )
    assert trace.rejected == 3
    assert "error" in seen[4][-1]["parts"][0]["functionResponse"]["response"]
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
            book.check(REF, label, "", "lý do")
    refunded = make_book(tmp_path, settlement=(PAY, REFUND), bank=(BANK,))
    refunded.check(REF, "refund_unrecorded", "", "lý do")


def test_one_bank_line_cannot_be_given_to_two_orders(tmp_path):
    from dataclasses import replace

    other = "DHZZZZZZZZ"
    orders = (ORDER, replace(ORDER, ref=other))
    settlement = (PAY, replace(PAY, txn_id="GW2", ref=other))
    book = make_book(tmp_path, orders, settlement)
    book.add(REF, WRONG_REF, "FT5", "lý do")
    with pytest.raises(ValueError, match="đã được đề xuất cho"):
        book.add(other, WRONG_REF, "FT5", "lý do")
    with pytest.raises(ValueError, match="đã có đề xuất"):
        book.add(REF, UNKNOWN, "", "lý do")
    # Mở lại từ file thì vẫn nhớ.
    assert make_book(tmp_path, orders, settlement).saved == book.saved
    with pytest.raises(ValueError, match="bộ dữ liệu khác"):
        make_book(tmp_path, orders=(), settlement=())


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
