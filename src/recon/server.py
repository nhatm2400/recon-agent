"""MCP server: xem case, lấy dòng cần đọc, nộp tên đã đọc. Không có công cụ ghi sổ."""

import argparse
from dataclasses import asdict
from pathlib import Path
from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from .match import reconcile
from .models import BankLine, Order, Settlement, read_csv
from .proposals import Book, Reading

BATCH = 20


def load_book(data: Path, model: str) -> Book:
    files = (("orders", Order), ("settlement", Settlement), ("bank", BankLine))
    result = reconcile(*(read_csv(data / f"{f}.csv", c) for f, c in files))
    return Book(result, data / f"names-{model}.jsonl")


def build_server(book: Book) -> MCPServer:
    server = MCPServer("recon")

    @server.tool()
    def get_case(ref: str) -> dict[str, Any]:
        """Xem một đơn bị lệch: đơn hàng, quyết toán, sao kê, các khoản tiền có thể là của đơn này
        và kết luận hiện tại."""
        case = book.cases.get(ref)
        if case is None:
            raise ToolError(f"{ref} không phải đơn đang bị lệch")
        return {
            "order": asdict(case.order) if case.order else None,
            "settlement": [asdict(s) for s in case.settlement],
            "bank": [asdict(b) for b in case.bank],
            "possible_bank": [asdict(b) for b in book.result.by_money.get(case.due, [])],
            "proposal": asdict(book.propose(ref)),
        }

    @server.tool()
    def unread_lines() -> dict[str, Any]:
        """Lấy các dòng sao kê chưa rõ trả cho ai, cần đọc tên."""
        lines = book.unread()
        return {
            "remaining": len(lines),
            "lines": [{"line_id": i, "memo": text} for i, text in list(lines.items())[:BATCH]],
        }

    @server.tool()
    def submit_names(readings: list[Reading]) -> dict[str, Any]:
        """Nộp tên đã đọc. Tên không hợp lệ bị trả lại kèm lý do để đọc lại."""
        answers = {r.line_id: book.submit(r) for r in readings}
        return {"rejected": {line_id: why for line_id, why in answers.items() if why}}

    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--reader", default="mcp", help="tên file lưu kết quả đọc")
    args = parser.parse_args()
    build_server(load_book(args.data, args.reader)).run()
