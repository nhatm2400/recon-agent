"""Đề xuất của agent. Mọi đề xuất phải qua `check` rồi mới được lưu; lưu không phải là ghi sổ."""

import json
from dataclasses import asdict, dataclass
from pathlib import Path

from .match import Case, Result
from .models import (
    ACTIONS,
    CUTOFF,
    DUPLICATE,
    FEE_MISMATCH,
    MISSING_RECORD,
    REFUND_UNRECORDED,
    TIMING,
    UNKNOWN,
    WRONG_REF,
    contract_fee,
)


@dataclass(frozen=True)
class Proposal:
    ref: str
    label: str
    bank_id: str
    reason: str
    action: str
    quote: str = ""  # đoạn nội dung chuyển khoản mà agent dựa vào
    belongs: str = ""  # theo agent, đoạn đó có phải của khách này không: yes, no, unsure


def fits(case: Case, label: str) -> bool:
    """Số liệu của case có cho phép kết luận này không."""
    payments = case.rows("payment")
    complete = case.order is not None and len(payments) == 1
    unpaid = complete and not case.bank
    due = unpaid and payments[0].payout <= CUTOFF
    return {
        FEE_MISMATCH: complete and payments[0].fee != contract_fee(payments[0].gross),
        TIMING: unpaid and not due,
        DUPLICATE: len(payments) > 1,
        REFUND_UNRECORDED: bool(case.order and case.order.status == "paid" and case.rows("refund")),
        MISSING_RECORD: case.order is None or not payments or due,
        WRONG_REF: due,
        UNKNOWN: True,
    }[label]


class ProposalBook:
    def __init__(self, result: Result, path: Path, claimed: dict[str, str] | None = None):
        """claimed: các dòng sao kê đã có chủ, {mã dòng: mã đơn}."""
        self.result = result
        self.claimed = dict(claimed or {})
        self.cases = {c.ref: c for c in result.cases}
        self.unlinked = {b.line_id: b for b in result.unlinked}
        self.path = path
        self.saved: dict[str, Proposal] = {}
        # Đọc lại đề xuất cũ để chạy tiếp được khi bị ngắt giữa chừng.
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                old = Proposal(**json.loads(line))
                if old.ref not in self.cases:
                    raise ValueError(f"{path} thuộc bộ dữ liệu khác, hãy xóa hoặc đổi tên file này")
                self.remember(old)

    def remember(self, proposal: Proposal) -> None:
        self.saved[proposal.ref] = proposal
        if proposal.bank_id:
            self.claimed[proposal.bank_id] = proposal.ref

    def check(
        self, ref: str, label: str, bank_id: str, reason: str, quote: str = "", belongs: str = "no"
    ) -> None:
        if ref not in self.cases:
            raise ValueError(f"{ref} không phải case đang mở")
        if ref in self.saved:
            raise ValueError(f"{ref} đã có đề xuất")
        if label not in ACTIONS:
            raise ValueError(f"label phải là một trong {', '.join(ACTIONS)}")
        if not reason.strip():
            raise ValueError("thiếu lý do")
        case = self.cases[ref]
        if not fits(case, label):
            raise ValueError(f"số liệu của {ref} không khớp với kết luận {label}")
        # Kết luận phải đi theo bằng chứng: mô hình hay nhận ra tên người lạ mà vẫn gắn tiền.
        if belongs != {WRONG_REF: "yes", MISSING_RECORD: "no"}.get(label, belongs):
            raise ValueError(
                "belongs=yes thì chọn wrong_ref, belongs=no thì tiền là của người khác nên không "
                "được chọn wrong_ref, không chắc thì chọn unknown"
            )
        if label != WRONG_REF:
            if bank_id:
                raise ValueError("chỉ wrong_ref mới có bank_id")
            return
        line, pay = self.unlinked.get(bank_id), case.rows("payment")[0]
        if line is None:
            raise ValueError(f"không có dòng sao kê chưa gắn nào mang mã {bank_id!r}")
        if (line.booked, line.amount) != (pay.payout, pay.net):
            raise ValueError(f"{bank_id} khác ngày hoặc khác số tiền với khoản cổng đã chuyển")
        if bank_id in self.claimed:
            raise ValueError(f"{bank_id} đã được gắn cho {self.claimed[bank_id]}")
        if not quote.strip() or quote.strip().upper() not in line.memo.upper():
            raise ValueError(f"quote phải chép nguyên văn từ nội dung của {bank_id}")

    def add(
        self, ref: str, label: str, bank_id: str, reason: str, quote: str = "", belongs: str = "no"
    ) -> Proposal:
        self.check(ref, label, bank_id, reason, quote, belongs)
        proposal = Proposal(
            ref, label, bank_id, reason.strip(), ACTIONS[label], quote.strip(), belongs
        )
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(asdict(proposal), ensure_ascii=False) + "\n")
        self.remember(proposal)
        return proposal
