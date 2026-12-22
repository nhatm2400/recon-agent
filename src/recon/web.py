"""Giao diện duyệt chạy trên máy: một trang web và vài địa chỉ JSON. Sổ duyệt kiểm mọi lần ghi."""

import csv
import hashlib
import io
import json
from collections.abc import Iterable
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

from .ledger import Choice, Decision, Ledger, Refused
from .models import KINDS, OK, UNKNOWN, actions_for, bank_name, contract_fee
from .summary import Summary

PAGE = Path(__file__).parent / "page"
SHOWN = 50, 1000  # số mục một lần xem: mặc định và tối đa
MAX_BODY = 1_000_000  # byte, đủ cho vài nghìn quyết định một lần gửi
SEVERAL = "several"  # đơn có nhiều lỗi
GROUPS = (UNKNOWN, SEVERAL, *reversed(KINDS))
DONE, CHANGED = "done", "changed"  # đã duyệt; đã duyệt nhưng số liệu gốc đổi sau đó
CHOICES = TypeAdapter(list[Choice])
DECIDED = "ma_don khach so_tien ket_luan viec_can_lam dong_tien nguoi_duyet luc ghi_chu".split()
UNCLAIMED = "ma_dong ngay so_tien noi_dung".split()


class Json(JSONResponse):
    def render(self, content) -> bytes:
        return json.dumps(content, ensure_ascii=False, default=str).encode()


async def body(request: Request) -> dict:
    # Trang web khác không gửi được kiểu nội dung này sang đây, nên không bấm duyệt thay được.
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        raise HTTPException(415, "chỉ nhận JSON")
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_BODY:
            raise HTTPException(413, "gửi quá nhiều dữ liệu một lần")
    try:
        data = json.loads(raw)
    except ValueError as e:
        raise HTTPException(400, "JSON hỏng") from e
    if not isinstance(data, dict) or not isinstance(data.get("actor"), str):
        raise HTTPException(400, "thiếu tên người duyệt")
    return data


def safe_cell(value: object) -> str:
    """Excel coi ô bắt đầu bằng các ký tự này là công thức."""
    text = str(value)
    return f"'{text}" if text[:1] in tuple("=+-@\t\r") else text


def csv_file(name: str, columns: list[str], rows: Iterable[Iterable]) -> Response:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(columns)
    writer.writerows(map(safe_cell, row) for row in rows)
    headers = {"Content-Disposition": f'attachment; filename="{name}"'}
    return Response("\ufeff" + out.getvalue(), media_type="text/csv", headers=headers)


def seal(choices: list[Choice]) -> str:
    """Dấu của cả nhóm: người duyệt gửi lại dấu này để chắc rằng nhóm chưa đổi từ lúc họ xem."""
    text = "\n".join(f"{c.ref} {c.label} {c.bank_id} {c.digest}" for c in choices)
    return hashlib.sha256(text.encode()).hexdigest()


def build_app(
    ledger: Ledger, hosts: tuple[str, ...] = ("127.0.0.1", "localhost"), notice: str = ""
) -> Starlette:
    book, summary = ledger.book, Summary(ledger.book)
    proposals = summary.proposed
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

    def decided() -> tuple[dict[str, Decision], dict[str, Decision]]:
        """Quyết định còn hiệu lực, và quyết định phải duyệt lại vì số liệu gốc đã đổi."""
        good, changed = {}, {}
        for ref, decision in ledger.decisions().items():
            (changed if ledger.stale(decision) else good)[ref] = decision
        return good, changed

    def row(ref: str, decision: Decision | None) -> dict:
        case = book.cases.get(ref)
        if case is None:  # duyệt xong thì dữ liệu đổi, nay đơn không còn lệch hoặc không còn nữa
            return {"ref": ref, "label": decision.label, "gone": True, "decision": asdict(decision)}
        return {
            **asdict(proposals[ref]),
            "customer": case.order.customer if case.order else "",
            "batch": book.batch_total(case) if case.is_batch else None,
            "amount": amount(ref),
            "by_model": by_model(ref),
            "digest": ledger.digest(ref),
            "decision": decision and asdict(decision),
            "changed": bool(decision) and ledger.stale(decision),
        }

    def waiting(decisions: dict) -> dict[str, list[str]]:
        """Các mục chưa duyệt, chia theo nhóm."""
        found = {label: [] for label in GROUPS}
        for ref in order:
            if ref not in decisions:
                label = proposals[ref].label
                found[SEVERAL if "+" in label else label].append(ref)
        return found

    def by_rules(refs: list[str]) -> list[Choice]:
        """Phần luật đã kết luận chắc, duyệt chung cả nhóm được."""
        sure = [proposals[ref] for ref in refs if not by_model(ref)]
        return [Choice(p.ref, p.label, p.bank_id, "", ledger.digest(p.ref)) for p in sure]

    def cases(request: Request) -> Response:
        ask, (good, changed) = request.query_params, decided()
        decisions = good | changed
        groups, group = waiting(decisions), ask.get("group", "")
        closed = {
            DONE: sorted(good, key=lambda ref: good[ref].at, reverse=True),
            CHANGED: sorted(changed),
        }
        refs, sure = closed.get(group) or groups.get(group, []), []
        if find := bank_name(ask.get("q", "")).strip():
            refs = [ref for ref in order if find in search[ref]]
        elif group in groups:
            sure = by_rules(refs)
        take = ask.get("take", "")
        shown = min(int(take), SHOWN[1]) if take.isdecimal() else SHOWN[0]
        return Json(
            {
                "groups": {label: len(found) for label, found in groups.items()},
                "done": len(good),
                "changed": len(changed),
                "notice": notice,
                "total": len(refs),
                "rows": [row(ref, decisions.get(ref)) for ref in refs[:shown]],
                "sure": {
                    "count": len(sure),
                    "amount": sum(amount(c.ref) for c in sure),
                    "seal": seal(sure),
                },
            }
        )

    def case(request: Request) -> Response:
        ref, decisions = request.path_params["ref"], ledger.decisions()
        if ref not in book.cases:
            if ref in decisions:
                return Json(row(ref, decisions[ref]))
            raise HTTPException(404, f"{ref} không phải đơn hay lô đang bị lệch")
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

    async def decide_group(request: Request) -> Response:
        data = await body(request)
        refs = waiting(ledger.decisions()).get(str(data.get("group")), [])
        choices = by_rules(refs)
        if not choices or data.get("seal") != seal(choices):
            raise Refused("Nhóm này đã đổi từ lúc bạn mở, hãy xem lại.")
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

    def totals(request: Request) -> Response:
        decisions, _ = decided()
        loose = summary.unclaimed(decisions)
        unclaimed = {"count": len(loose), "amount": sum(b.amount for b in loose)}
        return Json({**summary.report(decisions), "unclaimed": unclaimed})

    def unclaimed(request: Request) -> Response:
        lines = summary.unclaimed(decided()[0])
        rows = ((b.line_id, b.booked, b.amount, b.memo) for b in lines)
        return csv_file("tien-vao-chua-ro.csv", UNCLAIMED, rows)

    def export(request: Request) -> Response:
        rows = []
        for d in decided()[0].values():  # số liệu đã đổi thì phải duyệt lại mới được làm theo
            found = book.cases[d.ref].order
            action = "Không phải lỗi" if d.label == OK else ". ".join(actions_for(d.label))
            customer = found.customer if found else ""
            cells = (d.ref, customer, amount(d.ref), d.label, action, d.bank_id)
            rows.append((*cells, d.actor, d.at, d.note))
        return csv_file("da-duyet.csv", DECIDED, rows)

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
            Route("/api/decide-group", decide_group, methods=["POST"]),
            Route("/api/undo", undo, methods=["POST"]),
            Route("/api/audit", audit),
            Route("/api/summary", totals),
            Route("/api/export.csv", export),
            Route("/api/unclaimed.csv", unclaimed),
            Mount("/page", StaticFiles(directory=PAGE)),
        ],
        middleware=[Middleware(TrustedHostMiddleware, allowed_hosts=list(hosts))],
        exception_handlers={Refused: refused, HTTPException: failed},
    )
