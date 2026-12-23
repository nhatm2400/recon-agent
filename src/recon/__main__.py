import argparse
import asyncio
import json
import sys
import tempfile
from dataclasses import asdict
from pathlib import Path

import uvicorn

from .agent import read_names
from .baseline import Prediction, by_names, by_rules
from .gemini import Gemini, LLMError
from .generate import Generator, from_memos, periods
from .importer import Importer
from .ledger import Ledger
from .models import UNKNOWN, Truth, read_csv
from .proposals import Book, money
from .public import per_visitor
from .score import is_right, report, score
from .server import build_desk, load_book
from .web import build_app

READINGS = Path(__file__).parents[2] / "eval" / "readings"


def import_files(config: Path, data: Path) -> None:
    if (data / "truth.csv").exists():
        raise ValueError(f"{data} đang có dữ liệu giả, hãy chọn thư mục khác bằng --data")
    found = Importer(config)
    found.save(data)
    counts = f"{len(found.orders)} đơn, {len(found.settlement)} giao dịch qua cổng"
    print(f"Đã đọc {counts}, {len(found.bank)} dòng sao kê vào {data}")
    for (file, why), rows in found.skipped.items():
        where = ", ".join(map(str, rows[:5])) + (", ..." if len(rows) > 5 else "")
        print(f"{file}: bỏ {len(rows)} dòng {why} (dòng {where})")
    book = load_book(data, "")
    print(f"Khớp {len(book.result.matched)} đơn và lô tiền, còn {len(book.cases)} mục cần xem.")
    print(f"Mở giao diện duyệt: python -m recon web --data {data}")
    if unread := len(book.unread()):
        print(f"Luật không hiểu {unread} nội dung chuyển khoản. Lệnh agent đọc giúp, nhưng sẽ gửi")
        print("chúng tới Google: với dữ liệu thật thì đừng dùng khóa miễn phí, xem README.")


def run(data: Path, errors: bool = False) -> None:
    if (data / "orders.csv").exists() and not (data / "truth.csv").exists():
        raise ValueError(f"{data} không có đáp án để chấm, hãy dùng lệnh web để xem kết quả")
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
        for line in book.result.near(case):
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


def open_ledger(data: Path, reader: str) -> Ledger:
    # Không chỉ định thì dùng kết quả đọc mới nhất.
    found = max(data.glob("names-*.jsonl"), key=lambda p: p.stat().st_mtime, default=Path("-"))
    book = load_book(data, reader or found.stem.removeprefix("names-"))
    if left := len(book.unread()):  # không in ra stdout vì lệnh mcp dùng stdout để trả lời
        print(f"Còn {left} dòng chưa đọc, các đơn liên quan chờ người quyết định", file=sys.stderr)
    return Ledger(book, data / "ledger.db")


def serve(data: Path, reader: str, port: int) -> None:
    app = build_app(open_ledger(data, reader))
    print(f"Mở http://127.0.0.1:{port} để duyệt, Ctrl+C để dừng")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


def carry(data: Path, reader: str, to: Path) -> None:
    ledger = open_ledger(data, reader)
    late, done = ledger.waiting(), ledger.split()[0]
    late.save(to)
    what = f"{len(late.orders)} đơn và {len(late.batches)} lô tiền"
    print(f"Đã chuyển {what}, tổng {money(late.amount)}, sang {to}")
    print(f"Kèm {len(late.past)} đơn khác, để kỳ sau nhận ra khoản hoàn tiền của chúng.")
    if left := [p for p in ledger.book.proposals() if p.ref not in done]:
        unclear = sum(p.label == UNKNOWN for p in left)
        print(f"Còn {len(left)} mục chưa duyệt nên đang lấy theo đề xuất, trong đó {unclear} mục")
        print("chưa đủ căn cứ nên chưa được chuyển. Duyệt xong hãy chạy lại lệnh này.")


def demo(data: Path, port: int, public: bool) -> None:
    """Mở giao diện trên seed 501, kèm kết quả đọc thật của lần đo chốt nên không cần khóa API."""
    model = "gemini-3.1-flash-lite"
    if not (data / "orders.csv").exists():
        names = (READINGS / model / "501.jsonl").read_bytes()
        Generator(5000, 501).run().save(data)
        (data / f"names-{model}.jsonl").write_bytes(names)
    if not public:
        return serve(data, model, port)
    print(f"Đang mở cho mọi người ở cổng {port}, mỗi trình duyệt một sổ riêng")
    with tempfile.TemporaryDirectory() as folder:
        app = per_visitor(load_book(data, model), Path(folder))
        uvicorn.run(app, host="0.0.0.0", port=port, log_level="warning", lifespan="off")


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")  # PowerShell mặc định không in được tiếng Việt
    parser = argparse.ArgumentParser(prog="recon")
    sub = parser.add_subparsers(dest="command", required=True)
    gen = sub.add_parser("generate", help="sinh dữ liệu giả có đáp án")
    gen.add_argument("--n", type=int, default=5000)
    gen.add_argument("--seed", type=int, default=7)
    gen.add_argument("--memos", type=Path, help="lấy nội dung chuyển khoản từ file viết tay")
    gen.add_argument("--periods", type=int, help="số tháng liền nhau, mỗi tháng một thư mục con")
    own = sub.add_parser("import", help="đọc file xuất từ phần mềm bán hàng, cổng và ngân hàng")
    own.add_argument("config", type=Path, help="file ghép cột, xem mẫu ở vi-du/nhap.toml")
    score_ = sub.add_parser("run", help="khớp, phân loại và chấm điểm")
    score_.add_argument("--errors", action="store_true", help="in từng case agent làm sai")
    agent = sub.add_parser("agent", help="cho agent đọc dòng tiền chưa rõ (cần GEMINI_API_KEY)")
    check = sub.add_parser("verify", help="kiểm nhật ký duyệt có bị sửa không")
    web = sub.add_parser("web", help="mở giao diện duyệt trên máy")
    desk = sub.add_parser("mcp", help="cho trợ lý AI như Claude Desktop hỏi về kỳ này, chỉ xem")
    late = sub.add_parser("carry", help="chuyển các khoản chưa thấy tiền về sang kỳ sau")
    late.add_argument("--to", type=Path, required=True, help="thư mục dữ liệu của kỳ sau")
    for p in (web, desk, late):
        p.add_argument("--reader", default="", help="dùng kết quả đọc của mô hình nào")
    show = sub.add_parser("demo", help="mở giao diện trên dữ liệu mẫu, không cần khóa")
    show.add_argument("--public", action="store_true", help="mở cho mọi người, mỗi người một sổ")
    for p in (web, show):
        p.add_argument("--port", type=int, default=8000)
    for p in (gen, own, score_, agent, check, web, desk, late, show):
        p.add_argument("--data", type=Path, default=Path("data-demo" if p is show else "data"))
    args = parser.parse_args()

    try:
        if args.command == "generate":
            if any(args.data.rglob("*.jsonl")) or any(args.data.rglob("*.db")):
                sys.exit(f"{args.data} đang có kết quả đọc hoặc sổ duyệt, hãy dùng thư mục khác")
            many = periods(args.n, args.seed, args.periods or 1)
            for made in [from_memos(args.memos)] if args.memos else many:
                folder = args.data / f"{made.start:%Y-%m}" if args.periods else args.data
                made.save(folder)
                print(f"Đã sinh {len(made.orders)} đơn hàng vào {folder}")
        elif args.command == "import":
            import_files(args.config, args.data)
        elif args.command == "run":
            run(args.data, args.errors)
        elif args.command == "verify":
            verify(args.data)
        elif args.command == "web":
            serve(args.data, args.reader, args.port)
        elif args.command == "mcp":
            build_desk(open_ledger(args.data, args.reader)).run()
        elif args.command == "carry":
            carry(args.data, args.reader, args.to)
        elif args.command == "demo":
            demo(args.data, args.port, args.public)
        else:
            run_agent(args.data)
    except LLMError as e:
        sys.exit(f"Lỗi: {e}\nChạy lại lệnh này để làm tiếp.")
    except (OSError, ValueError) as e:
        sys.exit(f"Lỗi: {e}")


if __name__ == "__main__":
    main()
