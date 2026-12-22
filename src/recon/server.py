"""MCP server cho agent: tra cứu và gửi đề xuất. Không có công cụ nào ghi sổ hay đọc đáp án."""

import argparse
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from .baseline import classify
from .match import reconcile
from .models import (
    CUTOFF,
    KINDS,
    UNKNOWN,
    BankLine,
    Order,
    Settlement,
    contract_fee,
    read_csv,
)
from .proposals import ProposalBook

MAX_LINES = 20


def proposals_path(data: Path, scope: str) -> Path:
    return data / f"proposals-{scope}.jsonl"


def load_book(data: Path, scope: str) -> ProposalBook:
    files = (("orders", Order), ("settlement", Settlement), ("bank", BankLine))
    result = reconcile(*(read_csv(data / f"{f}.csv", c) for f, c in files))
    claimed = {}
    if scope == "unknown":  # luật chạy trước, agent không được lấy dòng tiền luật đã gắn
        rules = (classify(case, result.unlinked) for case in result.cases)
        claimed = {p.bank_id: p.ref for p in rules if p.bank_id}
    return ProposalBook(result, proposals_path(data, scope), claimed)


def build_server(book: ProposalBook) -> MCPServer:
    server = MCPServer("recon")

    @server.tool()
    def get_case(ref: str) -> dict[str, Any]:
        """Xem đơn hàng, các dòng quyết toán và các dòng sao kê đã gắn với một mã đơn."""
        case = book.cases.get(ref)
        if case is None:
            raise ToolError(f"{ref} không phải case đang mở")
        return {
            "ref": ref,
            "order": asdict(case.order) if case.order else None,
            "settlement": [asdict(s) for s in case.settlement],
            "bank": [asdict(b) for b in case.bank],
            "contract_fee": contract_fee(case.order.amount) if case.order else None,
            "statement_cutoff": CUTOFF,
        }

    @server.tool()
    def search_unlinked_bank(booked: date, amount: int) -> dict[str, Any]:
        """Tìm dòng sao kê không có mã đơn hợp lệ, theo ngày tiền về (YYYY-MM-DD) và số tiền.

        claimed_by: đơn đã được gắn dòng này, null nếu chưa có.
        """
        found = [
            asdict(b) | {"claimed_by": book.claimed.get(b.line_id)}
            for b in book.unlinked.values()
            if (b.booked, b.amount) == (booked, amount)
        ]
        return {"total": len(found), "lines": found[:MAX_LINES]}

    @server.tool()
    def propose(
        ref: str,
        quote: Annotated[
            str,
            Field(
                description="Chép nguyên văn tên người gửi hoặc mã đơn viết sai trong dòng sao kê "
                "đang xét. Để trống nếu không có dòng nào."
            ),
        ],
        belongs: Annotated[
            Literal["yes", "no", "unsure"],
            Field(
                description="So quote với tên khách và mã đơn: yes nếu là của khách này, no nếu là "
                "người khác hoặc không có dòng nào, unsure nếu không phân biệt được."
            ),
        ],
        label: Literal[(*KINDS, UNKNOWN)],
        reason: Annotated[str, Field(description="Một câu tiếng Việt, có nêu bằng chứng.")],
        bank_id: Annotated[
            str, Field(description="line_id của dòng sao kê, chỉ dùng với wrong_ref.")
        ] = "",
    ) -> dict[str, Any]:
        """Gửi kết luận để người có quyền xem xét. Mỗi mã đơn chỉ gửi được một lần."""
        try:
            return asdict(book.add(ref, label, bank_id, reason, quote, belongs))
        except ValueError as e:
            raise ToolError(str(e)) from e

    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--scope", required=True)
    args = parser.parse_args()
    build_server(load_book(args.data, args.scope)).run()
