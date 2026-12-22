import argparse
import sys
from pathlib import Path

from .baseline import classify
from .generate import Generator
from .match import reconcile
from .models import BankLine, Order, Settlement, Truth, read_csv
from .score import report, score


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # PowerShell mặc định không in được tiếng Việt
    parser = argparse.ArgumentParser(prog="recon")
    sub = parser.add_subparsers(dest="command", required=True)
    gen = sub.add_parser("generate", help="sinh dữ liệu giả có đáp án")
    gen.add_argument("--n", type=int, default=5000)
    gen.add_argument("--seed", type=int, default=7)
    run = sub.add_parser("run", help="khớp, phân loại bằng luật và chấm điểm")
    for p in (gen, run):
        p.add_argument("--data", type=Path, default=Path("data"))
    args = parser.parse_args()

    if args.command == "generate":
        Generator(args.n, args.seed).run().save(args.data)
        print(f"Đã sinh {args.n} đơn hàng vào {args.data}")
        return
    files = (("orders", Order), ("settlement", Settlement), ("bank", BankLine), ("truth", Truth))
    try:
        orders, settlement, bank, truth = (read_csv(args.data / f"{f}.csv", c) for f, c in files)
    except (OSError, ValueError) as e:
        sys.exit(f"Lỗi dữ liệu: {e}")
    result = reconcile(orders, settlement, bank)
    predictions = [classify(case, result.unlinked) for case in result.cases]
    print(report(score(result, predictions, truth)))


if __name__ == "__main__":
    main()
