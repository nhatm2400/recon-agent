"""Giao diện duyệt chạy trên máy: một trang web và vài địa chỉ JSON. Sổ duyệt kiểm mọi lần ghi."""

import csv
import io
import json
from dataclasses import asdict
from pathlib import Path

from pydantic import TypeAdapter, ValidationError
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from .ledger import Choice, Ledger, Refused
from .models import KINDS, OK, UNKNOWN, actions_for, bank_name, contract_fee

PAGE = Path(__file__).parent / "page"
PAGE_SIZE = 50
SEVERAL = "several"  # đơn có nhiều lỗi
GROUPS = (UNKNOWN, SEVERAL, *reversed(KINDS))
CHOICES = TypeAdapter(list[Choice])
COLUMNS = "ma_don khach so_tien ket_luan viec_can_lam dong_tien nguoi_duyet luc ghi_chu".split()


class Json(JSONResponse):
    def render(self, content) -> bytes:
        return json.dumps(content, ensure_ascii=False, default=str).encode()


async def body(request: Request) -> dict:
    # Trang web khác không gửi được kiểu nội dung này sang đây, nên không bấm duyệt thay được.
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        raise HTTPException(415, "chỉ nhận JSON")
    try:
        data = await request.json()
    except ValueError as e:
        raise HTTPException(400, "JSON hỏng") from e
    if not isinstance(data, dict) or not isinstance(data.get("actor"), str):
        raise HTTPException(400, "thiếu tên người duyệt")
    return data


def safe_cell(value: str) -> str:
    """Excel coi ô bắt đầu bằng các ký tự này là công thức."""
    return f"'{value}" if value[:1] in tuple("=+-@\t\r") else value


def build_app(ledger: Ledger, hosts: tuple[str, ...] = ("127.0.0.1", "localhost")) -> Starlette:
    book = ledger.book
    proposals = {p.ref: p for p in book.proposals()}
    claimed = {p.bank_id: p.ref for p in proposals.values() if p.bank_id}
    batches = {c.ref: c for c in (*book.result.matched, *book.result.cases) if c.is_batch}

    def amount(ref: str) -> int:
        case = book.cases[ref]
        if case.is_batch:
            return book.batch_total(case)["net"]
        return case.order.amount if case.order else case.settlement[0].gross

    def batch_of(ref: str) -> dict:
        """Lô tiền chứa giao dịch của một đơn: đã về ngân hàng chưa, có lệch không."""
        case = batches[ref]
        booked = case.bank[0].booked if case.bank else None
        return {"ref": ref, **book.batch_total(case), "booked": booked, "bad": ref in book.cases}

    def by_model(ref: str) -> bool:
        """Đề xuất này có dựa vào tên mô hình đọc được không, hay luật đã đủ."""
        return book.rules[ref].label == UNKNOWN

    # Khoản lớn xếp trước.
    order = sorted(proposals, key=lambda ref: (-amount(ref), ref))
    search = {
        ref: f"{ref} {bank_name(c.order.customer) if c.order else ''} {amount(ref)}"
        for ref, c in book.cases.items()
    }

    def row(ref: str, decision) -> dict:
        case = book.cases[ref]
        return {
            **asdict(proposals[ref]),
            "customer": case.order.customer if case.order else "",
            "batch": book.batch_total(case) if case.is_batch else None,
            "amount": amount(ref),
            "by_model": by_model(ref),
            "digest": ledger.digest(ref),
            "decision": decision and asdict(decision),
        }

    def cases(request: Request) -> Response:
        decisions = ledger.decisions()
        group, find = request.query_params.get("group", ""), request.query_params.get("q", "")
        waiting = {label: [] for label in GROUPS}
        for ref in order:
            if ref not in decisions:
                label = proposals[ref].label
                waiting[SEVERAL if "+" in label else label].append(ref)
        done = sorted(decisions, key=lambda ref: decisions[ref].at, reverse=True)
        refs = done if group == "done" else waiting.get(group, [])
        if find := bank_name(find).strip():
            refs = [ref for ref in order if find in search[ref]]
        return Json(
            {
                "groups": {label: len(found) for label, found in waiting.items()},
                "done": len(done),
                "total": len(refs),
                "rows": [row(ref, decisions.get(ref)) for ref in refs[:PAGE_SIZE]],
            }
        )

    def case(request: Request) -> Response:
        ref = request.path_params["ref"]
        if ref not in book.cases:
            raise HTTPException(404, f"{ref} không phải đơn hay lô đang bị lệch")
        decisions = ledger.decisions()
        linked = {d.bank_id: d.ref for d in decisions.values() if d.bank_id}
        facts = book.facts(ref)
        for line in facts["possible_bank"]:
            line_id = line["line_id"]
            reading = book.readings.get(line_id)
            line["reading"] = reading and reading.model_dump()
            line["linked_to"] = linked.get(line_id, "")
            line["claimed_by"] = claimed.get(line_id, "")
        for s in facts["settlement"]:
            s["agreed"] = contract_fee(s["gross"], s["channel"]) if s["type"] == "payment" else 0
        ours = {} if facts["batch"] else {s["batch_id"]: None for s in facts["settlement"]}
        return Json(
            {
                **row(ref, decisions.get(ref)),
                "facts": facts,
                "batches": [batch_of(batch) for batch in ours],
                "options": [
                    {"label": label, "bank_id": bank_id, "actions": actions_for(label)}
                    for label, bank_id in book.options(ref)
                ],
            }
        )

    async def decide(request: Request) -> Response:
        data = await body(request)
        try:
            choices = CHOICES.validate_python(data.get("choices"))
        except ValidationError as e:
            raise HTTPException(400, "danh sách duyệt không đúng dạng") from e
        if len(choices) > 1 and any(c.ref in book.cases and by_model(c.ref) for c in choices):
            raise Refused("Đề xuất dựa vào mô hình đọc thì phải duyệt từng đơn.")
        saved = await run_in_threadpool(ledger.decide, choices, data["actor"])
        return Json({"saved": len(saved)})

    async def undo(request: Request) -> Response:
        data = await body(request)
        ref, note = str(data.get("ref", "")), str(data.get("note", ""))
        await run_in_threadpool(ledger.undo, ref, data["actor"], note)
        return Json({"saved": 1})

    def audit(request: Request) -> Response:
        lines = ledger.audit()
        keys = ("seq", "at", "actor", "event", "ref", "detail")
        latest = [dict(zip(keys, line, strict=False)) for line in reversed(lines[-200:])]
        for line in latest:
            line["detail"] = json.loads(line["detail"])
        return Json({"total": len(lines), "problems": ledger.verify(), "lines": latest})

    def export(request: Request) -> Response:
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(COLUMNS)
        for d in ledger.decisions().values():
            found = book.cases[d.ref].order
            action = "Không phải lỗi" if d.label == OK else ". ".join(actions_for(d.label))
            customer = found.customer if found else ""
            cells = (d.ref, customer, str(amount(d.ref)), d.label, action, d.bank_id)
            writer.writerow(map(safe_cell, (*cells, d.actor, d.at, d.note)))
        headers = {"Content-Disposition": 'attachment; filename="da-duyet.csv"'}
        return Response("\ufeff" + out.getvalue(), media_type="text/csv", headers=headers)

    def index(request: Request) -> Response:
        policy = "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
        return FileResponse(PAGE / "index.html", headers={"Content-Security-Policy": policy})

    def refused(request: Request, error: Exception) -> Response:
        return Json({"error": str(error)}, 409)

    def failed(request: Request, error: Exception) -> Response:
        return Json({"error": error.detail}, error.status_code)

    return Starlette(
        routes=[
            Route("/", index),
            Route("/api/cases", cases),
            Route("/api/cases/{ref}", case),
            Route("/api/decide", decide, methods=["POST"]),
            Route("/api/undo", undo, methods=["POST"]),
            Route("/api/audit", audit),
            Route("/api/export.csv", export),
            Mount("/page", StaticFiles(directory=PAGE)),
        ],
        middleware=[Middleware(TrustedHostMiddleware, allowed_hosts=list(hosts))],
        exception_handlers={Refused: refused, HTTPException: failed},
    )
