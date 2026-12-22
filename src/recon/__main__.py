import argparse
import asyncio
import json
import sys
from dataclasses import asdict
from pathlib import Path

import uvicorn

from .agent import read_names
from .baseline import Prediction, by_names, by_rules
from .gemini import Gemini, LLMError
from .generate import Generator, from_memos
from .ledger import Ledger
from .models import Truth, read_csv
from .proposals import Book
from .score import is_right, report, score
from .server import load_book
from .web import build_app


def run(data: Path, errors: bool = False) -> None:
    truth = read_csv(data / "truth.csv", Truth)
    result = load_book(data, "").result
    print(f"## Chỉ luật\n\n{report(score(result, by_rules(result), truth))}\n")
    print(f"## Luật và so tên\n\n{report(score(result, by_names(result), truth))}\n")
    for path in sorted(data.glob("names-*.jsonl")):
        model = path.stem.removeprefix("names-")
        book = load_book(data, model)
        guesses = [Prediction(p.ref, p.label, p.bank_id) for p in book.proposals()]
        print(f"## Luật và agent {model} (đã đọc {len(book.readings)}/{len(book.lines)} dòng)\n")
        print(f"{report(score(result, guesses, truth))}\n")
        if errors:
            print_errors(book, guesses, truth)


def print_errors(book: Book, guesses: list[Prediction], truth: list[Truth]) -> None:
    answers = {t.ref: t for t in truth}
    for guess in guesses:
        answer, case = answers[guess.ref], book.cases[guess.ref]
        if is_right(guess, answer):
            continue
        print(f"- {guess.ref}, khách {case.order.customer if case.order else 'không có'}:")
        print(f"  đáp án {answer.label} {answer.bank_ids}, kết luận {guess.label} {guess.bank_id}")
        for line in book.result.by_money.get(case.due, []):
            read = book.readings.get(line.line_id)
            print(f"  {line.line_id} {line.memo!r} đọc là {read and read.model_dump()}")


def run_agent(data: Path) -> None:
    llm = Gemini()
    book = load_book(data, llm.model)
    if not book.unread():
        print("Không còn dòng nào cần đọc")
        return
    usage = asyncio.run(read_names(book, llm))
    print(json.dumps({"model": llm.model} | asdict(usage)))


def verify(data: Path) -> None:
    ledger = Ledger(load_book(data, ""), data / "ledger.db")
    problems, audit = ledger.verify(), ledger.audit()
    print(f"{len(ledger.decisions())} quyết định, {len(audit)} dòng nhật ký")
    if problems:
        sys.exit("\n".join(problems))
    print("Nhật ký nguyên vẹn, sổ khớp với nhật ký")
    if audit:
        print(f"Mã chốt (nên lưu ở nơi khác để đối chiếu): {audit[-1][-1]}")


def serve(data: Path, reader: str, port: int) -> None:
    # Không chỉ định thì dùng kết quả đọc mới nhất.
    found = max(data.glob("names-*.jsonl"), key=lambda p: p.stat().st_mtime, default=Path("-"))
    book = load_book(data, reader or found.stem.removeprefix("names-"))
    if book.unread():
        print(f"Còn {len(book.unread())} dòng chưa đọc, các đơn liên quan sẽ chờ người quyết định")
    print(f"Mở http://127.0.0.1:{port} để duyệt, Ctrl+C để dừng")
    app = build_app(Ledger(book, data / "ledger.db"))
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")  # PowerShell mặc định không in được tiếng Việt
    parser = argparse.ArgumentParser(prog="recon")
    sub = parser.add_subparsers(dest="command", required=True)
    gen = sub.add_parser("generate", help="sinh dữ liệu giả có đáp án")
    gen.add_argument("--n", type=int, default=5000)
    gen.add_argument("--seed", type=int, default=7)
    gen.add_argument("--memos", type=Path, help="lấy nội dung chuyển khoản từ file viết tay")
    score_ = sub.add_parser("run", help="khớp, phân loại và chấm điểm")
    score_.add_argument("--errors", action="store_true", help="in từng case agent làm sai")
    agent = sub.add_parser("agent", help="cho agent đọc dòng tiền chưa rõ (cần GEMINI_API_KEY)")
    check = sub.add_parser("verify", help="kiểm nhật ký duyệt có bị sửa không")
    web = sub.add_parser("web", help="mở giao diện duyệt trên máy")
    web.add_argument("--reader", default="", help="dùng kết quả đọc của mô hình nào")
    web.add_argument("--port", type=int, default=8000)
    for p in (gen, score_, agent, check, web):
        p.add_argument("--data", type=Path, default=Path("data"))
    args = parser.parse_args()

    try:
        if args.command == "generate":
            if any(args.data.glob("*.jsonl")) or any(args.data.glob("*.db")):
                sys.exit(f"{args.data} đang có kết quả đọc hoặc sổ duyệt, hãy dùng thư mục khác")
            made = from_memos(args.memos) if args.memos else Generator(args.n, args.seed).run()
            made.save(args.data)
            print(f"Đã sinh {len(made.orders)} đơn hàng vào {args.data}")
        elif args.command == "run":
            run(args.data, args.errors)
        elif args.command == "verify":
            verify(args.data)
        elif args.command == "web":
            serve(args.data, args.reader, args.port)
        else:
            run_agent(args.data)
    except LLMError as e:
        sys.exit(f"Lỗi: {e}\nChạy lại lệnh này để làm tiếp.")
    except (OSError, ValueError) as e:
        sys.exit(f"Lỗi: {e}")


if __name__ == "__main__":
    main()
