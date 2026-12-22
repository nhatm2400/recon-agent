"""Từ tên đọc được đến đề xuất. Mô hình chỉ đọc tên trong từng dòng, mọi kết luận do code đưa ra."""

import json
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from .baseline import SURNAMES, Prediction, by_rules, looks_like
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

TITLES = set("C A E CHI ANH EM CO CHU BAC ONG BA MS MR".split())
MIDDLE_NAMES = set("VAN THI MINH NGOC QUOC THANH GIA HUU DUC XUAN KIM THU BAO DINH CONG".split())
# Gặp những chữ này thì phần đứng trước không còn thuộc về tên.
BREAKS = set("CK TIEN CHUYEN KHOAN TRA TT TOAN MUA CHO NHO GUI GIUP CHONG NHA HANG LA".split())


@dataclass(frozen=True)
class Proposal:
    ref: str
    label: str
    bank_id: str
    reason: str
    action: str


def money(amount: int) -> str:
    return f"{amount:,} đ".replace(",", ".")


def cut_short(before: str, after: str) -> str:
    """Chữ đứng cạnh có vẻ là họ hoặc tên đệm đã bị bỏ khi chép tên; rỗng nếu không có."""
    if (beside := re.match(r"\s*([A-Z]+)", after)) and beside[1] in SURNAMES:
        return beside[1]  # kiểu "PHUC HOANG"
    words = re.findall(r"[A-Z]+|[^A-Z\s.]+", before)[-4:]
    for i in range(len(words) - 1, -1, -1):
        word = words[i]
        if word == "HO" and i and words[i - 1] in BREAKS:
            return ""  # "CHUYEN HO": chuyển hộ
        if word in BREAKS or not word.isalpha():
            return ""
        if word in SURNAMES | MIDDLE_NAMES or (len(word) == 1 and word not in TITLES):
            return word
    return ""


def problem(memo: str, name: str) -> str:
    """Vì sao không nhận tên này cho dòng này; rỗng nếu nhận được."""
    text, name = bank_name(memo), bank_name(name).strip()
    if not name:
        return ""
    spots = list(re.finditer(rf"(?<!\w){re.escape(name)}(?!\w)", text))
    if not spots:
        return f"'{name}' không có trong nội dung, phải chép nguyên văn"
    missing = [cut_short(text[: m.start()], text[m.end() :]) for m in spots]
    if all(missing):
        return f"'{name}' có thể còn thiếu chữ '{missing[0]}' đứng cạnh, chép cả họ và tên đệm"
    return ""


def is_clear(memo: str, name: str | None) -> bool:
    """Dòng này có nói rõ tiền là của ai không. "CHI ck tien" thì chưa rõ là chị hay tên Chi."""
    name = bank_name(name or "").strip()
    if name not in TITLES:
        return bool(name)
    return bool(re.search(rf"\b({'|'.join(TITLES)}) {name}\b", bank_name(memo)))


def same_person(customer: str, name: str) -> bool:
    """Tên gọi phải trùng, các chữ còn lại phải nằm trong tên khách hoặc là chữ viết tắt."""
    ours = bank_name(customer).split()
    words = re.findall(r"[A-Z]+", bank_name(name))
    ho, dem, ten = ours[0], ours[-2], ours[-1]
    if len(words) == 1 and words[0] in {"".join(ours), ho + ten, ten + ho, dem + ten}:
        return True
    while len(words) > 1 and words[0] in TITLES.difference(ours):
        words.pop(0)
    # Khách NGUYEN VAN AN: nhận "NV AN", "NGUYEN V. AN", "NG VAN AN", không nhận "NGUYEN N. AN".
    initials = "".join(word[0] for word in ours if word not in words)
    return ten in words and all(
        word in ours or word in initials or (word == "NG" and ho == "NGUYEN") for word in words
    )


class Book:
    """Kết quả đối soát một kỳ, cộng với tên đọc được ở những dòng tiền chưa rõ của ai."""

    def __init__(self, result: Result, path: Path):
        self.result = result
        self.path = path
        self.cases = {c.ref: c for c in result.cases}
        self.rules = {p.ref: p for p in by_rules(result)}
        taken = {p.bank_id for p in self.rules.values()}
        # Đơn luật không giải được, gom theo khoản tiền đang chờ.
        self.waiting: dict[tuple, list[Case]] = defaultdict(list)
        for case in result.cases:
            if self.rules[case.ref].label == UNKNOWN and case.due:
                self.waiting[case.due].append(case)
        self.lines = {
            b.line_id: b
            for due in self.waiting
            for b in result.by_money[due]
            if b.line_id not in taken
        }
        # None là mô hình đã thử mà không đọc được.
        self.names: dict[str, str | None] = {}
        if path.exists():  # đọc lại để chạy tiếp được khi bị ngắt giữa chừng
            for row in map(json.loads, path.read_text(encoding="utf-8").splitlines()):
                if row["line_id"] not in self.lines:
                    raise ValueError(f"{path} thuộc bộ dữ liệu khác, hãy xóa hoặc đổi tên file này")
                self.names[row["line_id"]] = row["name"]

    def unread(self) -> list[BankLine]:
        return [b for b in self.lines.values() if b.line_id not in self.names]

    def submit(self, names: dict[str, str]) -> dict[str, str]:
        """Lưu những tên hợp lệ, trả về lý do của những tên bị từ chối."""
        rejected = {}
        for line_id, name in names.items():
            if line_id not in self.lines or line_id in self.names:
                rejected[line_id] = "không phải dòng đang cần đọc"
            elif why := problem(self.lines[line_id].memo, name):
                rejected[line_id] = why
            else:
                self.save(line_id, bank_name(name).strip())
        return rejected

    def save(self, line_id: str, name: str | None) -> None:
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"line_id": line_id, "name": name}, ensure_ascii=False) + "\n")
        self.names[line_id] = name

    def proposals(self) -> list[Proposal]:
        return [self.propose(ref) for ref in self.cases]

    def propose(self, ref: str) -> Proposal:
        case, rule = self.cases[ref], self.rules[ref]
        if rule.label != UNKNOWN:
            label, bank_id, reason = rule.label, rule.bank_id, self.explain(case, rule)
        elif case.due:
            label, bank_id, reason = self.compare_names(case)
        else:
            label, bank_id, reason = UNKNOWN, "", "Số liệu không giống loại lệch nào đã biết."
        return Proposal(ref, label, bank_id, reason, ACTIONS[label])

    def compare_names(self, case: Case) -> tuple[str, str, str]:
        customer, others = case.order.customer, self.waiting[case.due]
        lines = [b for b in self.result.by_money[case.due] if b.line_id in self.lines]
        unread = [b.line_id for b in lines if b.line_id not in self.names]
        if unread:
            return UNKNOWN, "", f"Chưa đọc nội dung của {', '.join(unread)}."
        names = {
            b.line_id: self.names[b.line_id]
            for b in lines
            if is_clear(b.memo, self.names[b.line_id])
        }
        ours = [i for i, name in names.items() if same_person(customer, name)]
        if len(ours) == 1:
            line_id = ours[0]
            rivals = [
                c.ref
                for c in others
                if c is not case and same_person(c.order.customer, names[line_id])
            ]
            if rivals:
                return (
                    UNKNOWN,
                    "",
                    f"{line_id} ghi '{names[line_id]}', khớp cả đơn {', '.join(rivals)}.",
                )
            return WRONG_REF, line_id, f"{line_id} ghi '{names[line_id]}', khớp khách {customer}."
        if ours:
            return UNKNOWN, "", f"Các dòng {', '.join(ours)} đều khớp khách {customer}."
        vague = [b.line_id for b in lines if b.line_id not in names]
        if vague:
            return UNKNOWN, "", f"{', '.join(vague)} đúng ngày, đúng số tiền nhưng không rõ của ai."
        found = "; ".join(f"{i} ghi '{name}'" for i, name in names.items())
        return MISSING_RECORD, "", f"Tiền đúng ngày, đúng số đều của người khác: {found}."

    def explain(self, case: Case, rule: Prediction) -> str:
        """Lý do của luật, viết cho người duyệt."""
        payments, refunds = case.rows("payment"), case.rows("refund")
        if rule.label == FEE_MISMATCH:
            fee, agreed = payments[0].fee, contract_fee(payments[0].gross)
            return f"Cổng thu phí {money(fee)}, theo hợp đồng là {money(agreed)}."
        if rule.label == TIMING:
            return (
                f"Cổng chuyển tiền ngày {payments[0].payout:%d/%m}, sau ngày chốt {CUTOFF:%d/%m}."
            )
        if rule.label == DUPLICATE:
            return f"Cổng ghi {len(payments)} lần thanh toán cho cùng một đơn."
        if rule.label == REFUND_UNRECORDED:
            return f"Cổng đã hoàn {money(-refunds[0].gross)}, đơn vẫn ghi đã thanh toán."
        if rule.label == WRONG_REF:
            memo = next(b.memo for b in self.result.unlinked if b.line_id == rule.bank_id)
            what = "mã gần giống mã đơn" if looks_like(case.ref, memo) else "đủ họ tên khách"
            return f"{rule.bank_id} đúng ngày, đúng số tiền và ghi {what}."
        if case.order is None:
            return "Cổng có giao dịch nhưng không có đơn hàng."
        if not payments:
            return "Đơn ghi đã thanh toán nhưng cổng không có giao dịch."
        pay = payments[0]
        return f"Cổng báo đã chuyển {money(pay.net)} ngày {pay.payout:%d/%m}, sao kê không có."
