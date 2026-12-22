"""Đề xuất của agent. Mọi đề xuất phải qua `check` rồi mới được lưu; lưu không phải là ghi sổ."""

import json
import re
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from .baseline import looks_like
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
    BankLine,
    bank_name,
    contract_fee,
)

# Họ phổ biến, để phát hiện agent chép tên mà bỏ mất họ đứng cạnh.
SURNAMES = set("NGUYEN TRAN LE PHAM HOANG HUYNH PHAN VU VO DANG BUI DO HO NGO DUONG LY".split())


@dataclass(frozen=True)
class Proposal:
    ref: str
    label: str
    bank_id: str
    reason: str
    action: str
    payers: dict[str, str] = field(default_factory=dict)  # tên agent đọc được ở từng dòng sao kê


def is_due(case: Case) -> bool:
    """Cổng đã đến hẹn chuyển tiền mà chưa thấy dòng sao kê nào mang mã đơn."""
    payments = case.rows("payment")
    single = case.order is not None and len(payments) == 1
    return single and not case.bank and payments[0].payout <= CUTOFF


def fits(case: Case, label: str) -> bool:
    """Số liệu của case có cho phép kết luận này không."""
    payments = case.rows("payment")
    complete = case.order is not None and len(payments) == 1
    return {
        FEE_MISMATCH: complete and payments[0].fee != contract_fee(payments[0].gross),
        TIMING: complete and not case.bank and payments[0].payout > CUTOFF,
        DUPLICATE: len(payments) > 1,
        REFUND_UNRECORDED: bool(case.order and case.order.status == "paid" and case.rows("refund")),
        MISSING_RECORD: case.order is None or not payments or is_due(case),
        WRONG_REF: is_due(case),
        UNKNOWN: True,
    }[label]


def same_person(customer: str, payer: str) -> bool:
    """Tên gọi phải có, và mọi phần còn lại của payer phải nằm trong tên khách."""
    ours = bank_name(customer).split()
    payer = re.sub(r"^[CAE] (?=\w)", "", bank_name(payer).strip())  # chị, anh, em
    initials = re.findall(r"\b([A-Z])\.", payer)
    words = re.findall(r"[A-Z]+", re.sub(r"\b[A-Z]\.", " ", payer))
    return (
        ours[-1] in words
        and set(words) <= set(ours)
        and all(any(name.startswith(i) for name in ours) for i in initials)
    )


class ProposalBook:
    def __init__(self, result: Result, path: Path, linked: dict[str, str] | None = None):
        """linked: dòng sao kê luật đã gắn cho đơn nào. Agent không thấy và không dùng được."""
        linked = linked or {}
        self.result = result
        self.cases = {c.ref: c for c in result.cases}
        self.unlinked = {b.line_id: b for b in result.unlinked if b.line_id not in linked}
        self.settled = set(linked.values())  # đơn luật đã tìm được tiền
        self.path = path
        self.saved: dict[str, Proposal] = {}
        self.claimed: dict[str, str] = {}  # dòng sao kê đã được đề xuất cho đơn nào
        # Đọc lại đề xuất cũ để chạy tiếp được khi bị ngắt giữa chừng.
        if path.exists():
            known = {f.name for f in fields(Proposal)}
            for line in path.read_text(encoding="utf-8").splitlines():
                old = Proposal(**{k: v for k, v in json.loads(line).items() if k in known})
                if old.ref not in self.cases:
                    raise ValueError(f"{path} thuộc bộ dữ liệu khác, hãy xóa hoặc đổi tên file này")
                self.remember(old)

    def remember(self, proposal: Proposal) -> None:
        self.saved[proposal.ref] = proposal
        if proposal.bank_id:
            self.claimed[proposal.bank_id] = proposal.ref

    def candidates(self, case: Case) -> list[BankLine]:
        """Các dòng chưa có mã đơn, đúng ngày và đúng số tiền cổng đã chuyển."""
        pay = case.rows("payment")[0]
        due = (pay.payout, pay.net)
        return [b for b in self.unlinked.values() if (b.booked, b.amount) == due]

    def owned(self, case: Case, payers: dict[str, str]) -> list[str]:
        """Từ tên agent đọc được, code quyết định dòng nào là tiền của khách này."""
        lines = {b.line_id: b for b in self.candidates(case)}
        if payers.keys() != lines.keys():
            raise ValueError(
                f"payers phải có đúng các dòng: {', '.join(lines) or 'không dòng nào'}"
            )
        for line_id, payer in payers.items():
            memo, name = bank_name(lines[line_id].memo), bank_name(payer).strip()
            if not name:
                continue
            found = re.search(rf"(?<!\w){re.escape(name)}(?!\w)", memo)
            if not found:
                raise ValueError(f"tên {payer!r} không có trong nội dung của {line_id}")
            before, after = memo[: found.start()].split(), memo[found.end() :].split()
            beside = {*before[-1:], *after[:1]}
            given = bank_name(case.order.customer).split()[-1]  # "CHI LE": Chi là tên hay là chị?
            if beside & {*SURNAMES, given} or re.fullmatch(r"[A-Z]\.", "".join(before[-1:])):
                raise ValueError(f"tên {payer!r} ở {line_id} chép thiếu chữ đứng cạnh")
        return [
            i
            for i, line in lines.items()
            if looks_like(case.ref, line.memo) or same_person(case.order.customer, payers[i])
        ]

    def contested(self, case: Case, line_id: str, payer: str) -> bool:
        """Đơn khác cũng nhận được dòng này. Không xét thì đơn nào chạy trước sẽ được tiền."""
        return line_id in self.claimed or any(
            other.ref not in {case.ref, *self.settled}
            and is_due(other)
            and same_person(other.order.customer, payer)
            and line_id in {b.line_id for b in self.candidates(other)}
            for other in self.cases.values()
        )

    def check(self, ref: str, label: str, reason: str, payers: dict[str, str]) -> str:
        """Báo lỗi nếu đề xuất không đứng vững; trả về dòng sao kê được gắn, nếu có."""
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
        # Không đọc được tên nào thì luôn được chuyển cho người; đã đọc tên thì phải theo tên.
        if not is_due(case) or (label == UNKNOWN and not payers):
            return ""
        owned = self.owned(case, payers)
        if not owned:
            expected = MISSING_RECORD
        elif len(owned) == 1 and not self.contested(case, owned[0], payers[owned[0]]):
            expected = WRONG_REF
        else:
            expected = UNKNOWN
        if label != expected:
            raise ValueError(
                f"theo tên đã chép, các dòng của khách {case.order.customer} là: "
                f"{', '.join(owned) or 'không dòng nào'}, nên kết luận phải là {expected}"
                f"{' vì không chắc tiền là của đơn nào' if expected == UNKNOWN else ''}. "
                "Nếu chép sai tên thì chép lại"
            )
        return owned[0] if label == WRONG_REF else ""

    def add(self, ref: str, label: str, reason: str, payers: dict[str, str]) -> Proposal:
        bank_id = self.check(ref, label, reason, payers)
        proposal = Proposal(ref, label, bank_id, reason.strip(), ACTIONS[label], payers)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(asdict(proposal), ensure_ascii=False) + "\n")
        self.remember(proposal)
        return proposal
