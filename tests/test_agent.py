import asyncio
import io
import json
import sys
import urllib.error
from http.client import IncompleteRead

import pytest
from mcp import Client, StdioServerParameters
from test_proposals import make_book
from test_recon import REF

from recon import __main__ as cli
from recon import gemini
from recon.agent import MAX_TURNS, declaration, read_names
from recon.generate import Generator
from recon.models import UNKNOWN, WRONG_REF
from recon.proposals import Reading
from recon.server import build_server


def submit(**names):
    readings = [
        {"line_id": k, "names": [v] if v else [], "payee": v, "suspicious": False}
        for k, v in names.items()
    ]
    call = {"id": "c1", "name": "submit_names", "args": {"readings": readings}}
    return {"role": "model", "parts": [{"functionCall": call}]}


def drive(book, *replies):
    """Chạy agent với mô hình giả trả lời theo kịch bản; hết kịch bản thì lặp câu cuối."""
    seen = []

    def llm(system, contents, tools):
        seen.append(json.loads(json.dumps(contents)))
        return replies[min(len(seen), len(replies)) - 1], {"promptTokenCount": 10}

    return asyncio.run(read_names(book, llm, report=lambda text: None)), seen


def test_agent_reads_a_batch_and_code_concludes(tmp_path):
    book = make_book(tmp_path, "C AN CK TIEN AO", "C VY CK TIEN AO")
    usage, seen = drive(book, submit(FT0="AN", FT1="VY"))
    assert (usage.lines, usage.calls, usage.rejected, usage.tokens_in) == (2, 1, 0, 10)
    assert (book.propose(REF).label, book.propose(REF).bank_id) == (WRONG_REF, "FT0")
    # Mô hình không được biết tên khách, để không bị gợi ý câu trả lời.
    assert "Nguyễn" not in json.dumps(seen, ensure_ascii=False)


def test_rejected_names_are_asked_again(tmp_path):
    book = make_book(tmp_path, "HOANG T. AN CK", "C VY CK")
    usage, seen = drive(book, submit(FT0="AN", FT1="VY"), submit(FT0="HOANG T. AN"))
    assert (usage.calls, usage.rejected, usage.unreadable) == (2, 1, 0)
    answer, ask = seen[1][-1]["parts"]
    assert answer["functionResponse"]["id"] == "c1"
    assert "chữ 'T' đứng cạnh" in answer["functionResponse"]["response"]["result"]
    assert "FT0" in ask["text"] and "FT1" not in ask["text"]
    assert {i: r.payee for i, r in book.readings.items()} == {"FT0": "HOANG T. AN", "FT1": "VY"}


@pytest.mark.parametrize(
    "reply",
    [
        submit(FT0="BO QUA"),
        submit(),
        {"role": "model", "parts": [{"text": "Để tôi nghĩ"}]},
        {"role": "model", "parts": [{"functionCall": {"name": "approve_all", "args": {}}}]},
        {"role": "model", "parts": [{"functionCall": {"name": "submit_names", "args": {"x": 1}}}]},
    ],
)
def test_line_that_cannot_be_read_goes_to_a_person(tmp_path, reply):
    book = make_book(tmp_path, "C AN CK")
    usage, _ = drive(book, reply)
    assert (usage.calls, usage.unreadable) == (MAX_TURNS, 1)
    assert book.readings["FT0"].payee == ""
    assert book.propose(REF).label == UNKNOWN


def test_server_only_offers_reading_and_submitting(tmp_path):
    async def tools():
        async with Client(build_server(make_book(tmp_path, "C AN CK"))) as client:
            case = await client.call_tool("get_case", {"ref": REF})
            missing = await client.call_tool("get_case", {"ref": "DHKHACXXXX"})
            assert json.loads(case.content[0].text)["possible_bank"][0]["line_id"] == "FT0"
            assert missing.is_error
            return {t.name: declaration(t) for t in (await client.list_tools()).tools}

    found = asyncio.run(tools())
    assert found.keys() == {"get_case", "unread_lines", "submit_names"}
    schema = found["submit_names"]["parameters"]
    assert "$ref" not in json.dumps(schema)  # Gemini không hiểu $ref
    item = schema["properties"]["readings"]["items"]
    assert item["type"] == "object"
    assert item["required"] == list(Reading.model_fields) == sorted(Reading.model_fields)


def test_server_runs_as_a_separate_process(tmp_path):
    Generator(2000, 1).run().save(tmp_path)
    args = ["-m", "recon.server", "--data", str(tmp_path)]

    async def main():
        async with Client(StdioServerParameters(command=sys.executable, args=args)) as client:
            return json.loads((await client.call_tool("unread_lines", {})).content[0].text)

    found = asyncio.run(main())
    assert 0 < len(found["lines"]) <= found["remaining"]
    assert not list(tmp_path.glob("*.jsonl"))


def test_command_line_from_data_to_score(tmp_path, monkeypatch, capsys):
    class NoQuota:
        model = "gia"

        def __call__(self, system, contents, tools):
            raise gemini.LLMError("đã hết quota trong ngày")

    class EmptyReader:
        model = "gia"

        def __call__(self, system, contents, tools):
            lines = json.loads(contents[0]["parts"][0]["text"].partition("\n")[2])["lines"]
            return submit(**{line["line_id"]: "" for line in lines}), {}

    def recon(*args):
        monkeypatch.setattr(sys, "argv", ["recon", *args, "--data", str(tmp_path)])
        cli.main()
        return capsys.readouterr().out

    monkeypatch.setattr(sys.stdout, "reconfigure", lambda **_: None, raising=False)
    monkeypatch.setattr(sys.stderr, "reconfigure", lambda **_: None, raising=False)
    recon("generate", "--n", "2000")
    monkeypatch.setattr(cli, "Gemini", NoQuota)
    with pytest.raises(SystemExit, match="hết quota trong ngày\nChạy lại lệnh này"):
        recon("agent")
    monkeypatch.setattr(cli, "Gemini", EmptyReader)
    assert '"model": "gia"' in recon("agent")
    assert "Không còn dòng nào" in recon("agent")
    out = recon("run", "--errors")
    assert "## Chỉ luật" in out and "## Luật và agent gia" in out
    assert "kết luận unknown" in out and "'payee': ''" in out
    assert "0 quyết định" in recon("verify")
    with pytest.raises(SystemExit, match="đang có kết quả đọc hoặc sổ duyệt"):
        recon("generate")


def fake_gemini(monkeypatch, *outcomes):
    calls = []

    def urlopen(request, timeout):
        calls.append(request)
        outcome = outcomes[len(calls) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        if isinstance(outcome, tuple):
            code, detail = outcome
            raise urllib.error.HTTPError("url", code, "lỗi", {}, io.BytesIO(detail.encode()))
        return io.BytesIO(json.dumps(outcome).encode())

    monkeypatch.setenv("GEMINI_API_KEY", "khoa-bi-mat")
    monkeypatch.setattr(gemini, "load_env", lambda: None)
    monkeypatch.setattr(gemini.time, "sleep", lambda s: None)
    monkeypatch.setattr(gemini.urllib.request, "urlopen", urlopen)
    return gemini.Gemini(), calls


def test_gemini_retries_when_busy_or_cut_off(monkeypatch):
    good = {"candidates": [{"content": {"role": "model", "parts": []}}], "usageMetadata": {"a": 1}}
    problems = [(429, "PerMinute"), (503, ""), IncompleteRead(b"{"), ConnectionResetError()]
    llm, calls = fake_gemini(monkeypatch, *problems, good)
    assert llm("s", [], []) == (good["candidates"][0]["content"], {"a": 1})
    assert len(calls) == 5


@pytest.mark.parametrize(
    ("outcome", "message"),
    [
        ((403, "sai khóa"), "HTTP 403"),
        ((429, "GenerateRequestsPerDayPerProjectPerModel-FreeTier"), "hết quota trong ngày"),
        ({"candidates": [{"finishReason": "SAFETY"}]}, "không trả nội dung"),
    ],
)
def test_gemini_stops_at_once_when_retrying_is_useless(monkeypatch, outcome, message):
    llm, calls = fake_gemini(monkeypatch, outcome)
    with pytest.raises(gemini.LLMError, match=message) as error:
        llm("s", [], [])
    assert len(calls) == 1
    assert "khoa-bi-mat" not in str(error.value)


def test_env_file(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "cu")
    path = tmp_path / ".env"
    path.write_text('\ufeff# GEMINI_MODEL=x\nGEMINI_API_KEY = "moi"\n', encoding="utf-8")
    gemini.load_env(path)
    assert gemini.os.environ["GEMINI_API_KEY"] == "moi"
