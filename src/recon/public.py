"""Bản chạy thử cho mọi người: mỗi trình duyệt một sổ duyệt riêng, không ai thấy sổ của ai."""

import re
import secrets
from collections import OrderedDict
from pathlib import Path

from starlette.datastructures import MutableHeaders
from starlette.requests import HTTPConnection
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .ledger import Ledger
from .proposals import Book
from .web import Json, build_app

KEEP = 100  # số sổ giữ cùng lúc
NOTICE = "Bản chạy thử, dữ liệu giả. Sổ duyệt này chỉ mình bạn thấy và sẽ tự xóa."


def per_visitor(book: Book, folder: Path) -> ASGIApp:
    apps: OrderedDict[str, ASGIApp] = OrderedDict()
    pages = build_app(Ledger(book, folder / "pages.db"), ("*",))  # chỉ để đưa trang và file tĩnh

    def app_of(visitor: str) -> ASGIApp:
        if visitor not in apps:
            if len(apps) >= KEEP:  # đông quá thì bỏ sổ của người lâu chưa quay lại nhất
                (folder / f"{apps.popitem(last=False)[0]}.db").unlink()
            apps[visitor] = build_app(Ledger(book, folder / f"{visitor}.db"), ("*",), NOTICE)
        apps.move_to_end(visitor)
        return apps[visitor]

    async def front(scope: Scope, receive: Receive, send: Send) -> None:
        visitor = HTTPConnection(scope).cookies.get("visitor", "")
        known = re.fullmatch(r"[A-Za-z0-9_-]{22}", visitor)  # thành tên file nên phải kiểm chặt
        if scope["path"].startswith("/api/"):
            error = "Trang chạy thử cần cookie để giữ sổ riêng cho bạn, hãy tải lại trang."
            app = app_of(visitor) if known else Json({"error": error}, 400)
            await app(scope, receive, send)
            return

        async def with_cookie(message: Message) -> None:
            if message["type"] == "http.response.start":
                cookie = f"visitor={secrets.token_urlsafe(16)}; Path=/; HttpOnly; SameSite=Lax"
                MutableHeaders(scope=message).append("set-cookie", cookie)
            await send(message)

        # Không kèm vào file tĩnh, vì máy chủ trung gian có thể lưu lại rồi đưa cho người khác.
        fresh = scope["path"] == "/" and not known
        await pages(scope, receive, with_cookie if fresh else send)

    return front
