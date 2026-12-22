"""MCP server cho agent: tra cứu và gửi đề xuất. Không có công cụ nào ghi sổ hay đọc đáp án."""

import argparse
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from .match import reconcile
from .models import CUTOFF, BankLine, Order, Settlement, contract_fee, read_csv
from .proposals import ProposalBook

MAX_LINES = 20


def load_book(data: Path, proposals: Path) -> ProposalBook:
    files = (("orders", Order), ("settlement", Settlement), ("bank", BankLine))
    return ProposalBook(reconcile(*(read_csv(data / f"{f}.csv", c) for f, c in files)), proposals)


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
        """Tìm dòng sao kê chưa gắn với đơn nào, theo ngày tiền về (YYYY-MM-DD) và số tiền."""
        taken = {p.bank_id for p in book.saved.values()}
        found = [
            asdict(b)
            for b in book.unlinked.values()
            if (b.booked, b.amount) == (booked, amount) and b.line_id not in taken
        ]
        return {"total": len(found), "lines": found[:MAX_LINES]}

    @server.tool()
    def propose(ref: str, label: str, reason: str, bank_id: str = "") -> dict[str, Any]:
        """Gửi kết luận để người có quyền xem xét. Mỗi mã đơn chỉ gửi được một lần.

        label: fee_mismatch, timing, duplicate, refund_unrecorded, missing_record, wrong_ref
        hoặc unknown. bank_id: chỉ dùng với wrong_ref, là line_id của dòng sao kê thuộc về đơn.
        """
        try:
            return asdict(book.add(ref, label, bank_id, reason))
        except ValueError as e:
            raise ToolError(str(e)) from e

    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--proposals", type=Path, required=True)
    args = parser.parse_args()
    build_server(load_book(args.data, args.proposals)).run()
