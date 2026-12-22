import argparse
import asyncio
import sys
from pathlib import Path

from mcp import Client, StdioServerParameters

from .agent import investigate, summary
from .baseline import Prediction, classify
from .gemini import Gemini, LLMError
from .generate import Generator
from .models import UNKNOWN, Truth, read_csv
from .score import report, score
from .server import load_book

SCOPES = {"unknown": "luật + agent", "all": "chỉ agent"}


def proposals_path(data: Path, scope: str) -> Path:
    return data / f"proposals-{scope}.jsonl"


def by_rules(book) -> list[Prediction]:
    return [classify(case, list(book.unlinked.values())) for case in book.cases.values()]


def run(data: Path) -> None:
    truth = read_csv(data / "truth.csv", Truth)
    book = load_book(data, proposals_path(data, "unknown"))
    rules = by_rules(book)
    print("## Chỉ luật\n")
    print(report(score(book.result, rules, truth)))
    for scope, title in SCOPES.items():
        path = proposals_path(data, scope)
        if not path.exists():
            continue
        saved = load_book(data, path).saved
        # Case agent chưa xử lý: giữ kết quả của luật, hoặc tính là unknown nếu chỉ chấm agent.
        rest = {p.ref: p if scope == "unknown" else Prediction(p.ref, UNKNOWN) for p in rules}
        agent = {ref: Prediction(ref, p.label, p.bank_id) for ref, p in saved.items()}
        print(f"\n## {title[0].upper()}{title[1:]} ({len(saved)} case agent đã xử lý)\n")
        print(report(score(book.result, (rest | agent).values(), truth)))


async def run_agent(data: Path, scope: str, limit: int | None) -> None:
    path = proposals_path(data, scope)
    book = load_book(data, path)
    todo = sorted(p.ref for p in by_rules(book) if scope == "all" or p.label == UNKNOWN)
    todo = [ref for ref in todo if ref not in book.saved][:limit]
    if not todo:
        print("Không còn case nào cần xử lý")
        return
    llm, traces = Gemini(), []
    args = ["-m", "recon.server", "--data", str(data), "--proposals", str(path)]
    async with Client(StdioServerParameters(command=sys.executable, args=args)) as client:
        try:
            for i, ref in enumerate(todo, 1):
                traces.append(await investigate(client, llm, ref))
                print(f"[{i}/{len(todo)}] {ref}: {traces[-1].turns} lượt", flush=True)
        except LLMError as e:
            print(f"Dừng ở {ref}: {e}\nChạy lại lệnh này để làm tiếp.", file=sys.stderr)
    if traces:
        print(summary(traces, llm.model))
    if len(traces) < len(todo):
        sys.exit(1)


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")  # PowerShell mặc định không in được tiếng Việt
    parser = argparse.ArgumentParser(prog="recon")
    sub = parser.add_subparsers(dest="command", required=True)
    gen = sub.add_parser("generate", help="sinh dữ liệu giả có đáp án")
    gen.add_argument("--n", type=int, default=5000)
    gen.add_argument("--seed", type=int, default=7)
    score_ = sub.add_parser("run", help="khớp, phân loại và chấm điểm")
    agent = sub.add_parser("agent", help="cho agent điều tra case lệch (cần GEMINI_API_KEY)")
    agent.add_argument("--scope", choices=SCOPES, default="unknown", help="case luật bỏ hay tất cả")
    agent.add_argument("--limit", type=int, help="chỉ xử lý bấy nhiêu case")
    for p in (gen, score_, agent):
        p.add_argument("--data", type=Path, default=Path("data"))
    args = parser.parse_args()

    try:
        if args.command == "generate":
            old = [p for s in SCOPES if (p := proposals_path(args.data, s)).exists()]
            if old:
                sys.exit(f"{args.data} đang có kết quả của agent, hãy dùng --data thư mục khác")
            Generator(args.n, args.seed).run().save(args.data)
            print(f"Đã sinh {args.n} đơn hàng vào {args.data}")
        elif args.command == "run":
            run(args.data)
        else:
            asyncio.run(run_agent(args.data, args.scope, args.limit))
    except (OSError, ValueError, LLMError) as e:
        sys.exit(f"Lỗi: {e}")


if __name__ == "__main__":
    main()
