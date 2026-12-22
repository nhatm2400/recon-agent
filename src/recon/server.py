"""MCP server: xem case, lấy dòng cần đọc, nộp tên đã đọc. Không có công cụ ghi sổ."""

import argparse
from dataclasses import asdict
from pathlib import Path
from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from .match import reconcile
from .models import BankLine, Carried, Order, Settlement, read_csv
from .proposals import Book, Reading

BATCH = 20


def load_book(data: Path, model: str) -> Book:
    files = (("orders", Order), ("settlement", Settlement), ("bank", BankLine))
    orders, settlement, bank = (read_csv(data / f"{name}.csv", row) for name, row in files)
    carried = Carried.load(data)
    twice = {o.ref for o in orders} & {o.ref for o in carried.orders}
    twice |= {s.txn_id for s in settlement} & {s.txn_id for s in carried.settlement}
    if twice:
        raise ValueError(f"{min(twice)} vừa có ở kỳ này vừa được chuyển từ kỳ trước sang")
    if not bank:
        raise ValueError("bank.csv không có dòng nào nên không biết sao kê có đến ngày nào")
    cutoff = max(line.booked for line in bank)
    result = reconcile(orders, settlement, bank, cutoff, carried)
    return Book(result, data / f"names-{model}.jsonl")


def build_server(book: Book) -> MCPServer:
    server = MCPServer("recon")

    @server.tool()
    def get_case(ref: str) -> dict[str, Any]:
        """Xem một đơn hoặc một lô tiền bị lệch: đơn hàng, quyết toán, sao kê, các khoản tiền có
        thể là của đơn này và kết luận hiện tại."""
        if ref not in book.cases:
            raise ToolError(f"{ref} không phải đơn hay lô đang bị lệch")
        return {**book.facts(ref), "proposal": asdict(book.propose(ref))}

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
