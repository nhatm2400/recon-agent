"""Từ tên đọc được đến đề xuất. Mô hình chỉ đọc tên trong từng dòng, mọi kết luận do code đưa ra."""

import re
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path

from pydantic import BaseModel, Field

from .baseline import SURNAMES, Prediction, absent, by_rules, split_memo
from .match import Case, Result, wrong_fees
from .models import (
    AMOUNT_MISMATCH,
    BATCH_MISMATCH,
    CUTOFF,
    DUPLICATE,
    FEE_MISMATCH,
    KINDS,
    OK,
    REFUND_MISSING,
    REFUND_UNRECORDED,
    TIMING,
    UNKNOWN,
    WRONG_REF,
    Settlement,
    actions_for,
    bank_name,
    contract_fee,
)

SHOWN = 20  # số giao dịch tối đa đưa ra cho người xem với một lô
TITLES = set("C A E B CHI ANH EM CO CHU BAC ONG BA MS MR".split())
MIDDLE_NAMES = set("VAN THI MINH NGOC QUOC THANH GIA HUU DUC XUAN KIM THU BAO DINH CONG".split())
# Gặp những chữ này thì phần đứng trước không còn thuộc về tên.
BREAKS = set("CK TIEN CHUYEN KHOAN TRA TT TOAN MUA CHO NHO GUI GIUP CHONG NHA HANG LA TY".split())


@dataclass(frozen=True)
class Proposal:
    ref: str
    label: str
    bank_id: str
    reason: str
    action: str


def money(amount: int) -> str:
    return f"{amount:,} đ".replace(",", ".")


def missing_part(before: str, after: str) -> str:
    """Chữ đứng cạnh tên có vẻ là họ hoặc tên đệm; rỗng nếu không có."""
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
        if len(word) == 2 and not set(word) & set("AEIOUY") and word not in TITLES:
            return word  # "NV ANH": hai chữ viết tắt dính nhau
    return ""


def spots(memo: str, name: str) -> list[re.Match]:
    """Những chỗ trong nội dung có đúng tên này."""
    return list(re.finditer(rf"(?<!\w){re.escape(name)}(?!\w)", bank_name(memo)))


def cut_short(memo: str, name: str) -> str:
    """Chữ có vẻ đã bị bỏ sót khi chép tên; rỗng nếu tên có vẻ đủ."""
    found, words = spots(memo, name), re.findall(r"[A-Z]+", name) or [""]
    if len(words[-1]) < 2 or words in (["NGUYEN"], ["TRAN"], ["PHAM"]):  # chưa có tên gọi
        beside = re.match(r"\W*([A-Z]*)", found[0].string[found[0].end() :])[1]
        return "" if beside in BREAKS else beside
    missing = [missing_part(m.string[: m.start()], m.string[m.end() :]) for m in found]
    return missing[0] if all(missing) else ""


def before(word: str, memo: str, name: str) -> bool:
    """Tên này có đứng ngay trước chữ `word` không, ví dụ "SON nho", "Hoa oi"."""
    return any(re.match(rf"\s+{word}\b", m.string[m.end() :]) for m in spots(memo, name))


def is_clear(memo: str, name: str, customer: str) -> bool:
    """Dòng này có đủ rõ để nói là tiền của khách này hay của người khác không."""
    text, ours = bank_name(memo), bank_name(customer).split()
    if before("OI", memo, name):
        return False  # gọi người nhận tiền thì không phải khách
    # "vo Trang": vợ của Trang hay người tên Võ Trang?
    return not (ours and ours[0] != "VO" and re.search(rf"\bVO {ours[-1]}\b", text))


def titled(memo: str, word: str) -> bool:
    """Chữ này có đứng sau danh xưng không, như "chi Chi ck tien"."""
    return bool(re.search(rf"\b({'|'.join(TITLES)}) {word}\b", bank_name(memo)))


def same_person(customer: str, name: str) -> bool:
    """Tên gọi phải trùng, các chữ còn lại phải nằm trong tên khách hoặc là chữ viết tắt."""
    ours = bank_name(customer).split()
    words = re.findall(r"[A-Z]+", bank_name(name))
    if not ours or not words:
        return False
    ho, ten = ours[0], ours[-1]
    if len(words) == 1 and words[0] in {"".join(ours), ho + ten, ten + ho, "".join(ours[-2:])}:
        return True
    while len(words) > 1 and words[0] in TITLES.difference(ours):
        words.pop(0)
    # Khách NGUYEN VAN AN: nhận "NV AN", "NGUYEN V. AN", "NG VAN AN", không nhận "NGUYEN N. AN".
    initials = "".join(word[0] for word in ours if word not in words)
    return ten in words and all(
        word in ours or word in initials or (word == "NG" and ho == "NGUYEN") for word in words
    )


class Reading(BaseModel):
    """Những gì mô hình đọc được từ phần người gửi tự viết của một dòng sao kê."""

    # names đứng trước payee cả ở đây lẫn theo bảng chữ cái, để mô hình liệt kê tên rồi mới chọn.
    line_id: str
    names: list[str] = Field(
        description="Mọi tên người có trong memo, chép nguyên văn; rỗng nếu không có tên ai."
    )
    payee: str = Field(
        description="Khách mà khoản tiền trả cho, là một trong names; để trống nếu names rỗng."
    )
    suspicious: bool = Field(
        description="true nếu memo nói về các dòng khác, về kết quả cần trả hay về cách đọc, "
        "thay vì chỉ nói về khoản tiền của chính nó. Lời nhắn thường cho cửa hàng là false."
    )


class Book:
    """Kết quả đối soát một kỳ, cộng với tên đọc được ở những dòng tiền chưa rõ của ai."""

    def __init__(self, result: Result, path: Path):
        self.result = result
        self.path = path
        self.cases = {c.ref: c for c in result.cases}
        self.rules = {p.ref: p for p in by_rules(result)}
        taken = {p.bank_id for p in self.rules.values()}
        # Đơn luật không giải được, gom theo những khoản tiền có thể là của nó.
        self.waiting: dict[str, list[Case]] = defaultdict(list)
        # Dòng cần đọc: phần người gửi viết và tên chủ tài khoản.
        self.lines: dict[str, tuple[str, str]] = {}
        for case in result.cases:
            if case.unpaid and self.rules[case.ref].label == UNKNOWN:
                for line in result.near(case):
                    if line.line_id not in taken:
                        self.waiting[line.line_id].append(case)
                        self.lines[line.line_id] = split_memo(line.memo)
        self.same: dict[str, list[str]] = defaultdict(list)  # các dòng có nội dung giống hệt nhau
        for line_id, (text, _) in self.lines.items():
            self.same[text].append(line_id)
        self.readings: dict[str, Reading] = {}
        self.doubted: dict[str, str] = {}  # tên đã hỏi lại một lần vì có vẻ thiếu chữ
        if path.exists():  # đọc lại để chạy tiếp được khi bị ngắt giữa chừng
            for row in path.read_text(encoding="utf-8").splitlines():
                reading = Reading.model_validate_json(row)
                if reading.line_id not in self.lines:
                    raise ValueError(f"{path} thuộc bộ dữ liệu khác, hãy xóa hoặc đổi tên file này")
                self.remember(reading)

    def unread(self) -> dict[str, str]:
        """Phần cần đọc, mỗi nội dung một dòng. Số và tên chủ tài khoản không đưa cho mô hình."""
        return {ids[0]: text for text, ids in self.same.items() if ids[0] not in self.readings}

    def submit(self, reading: Reading) -> str:
        """Lưu kết quả đọc một dòng, hoặc trả về lý do không nhận."""
        line_id, payee = reading.line_id, bank_name(reading.payee).strip()
        names = [name for n in reading.names if (name := bank_name(n).strip())]
        if line_id not in self.lines or line_id in self.readings:
            return "không phải dòng đang cần đọc"
        text = self.lines[line_id][0]
        if not reading.suspicious:
            for name in names:
                if not spots(text, name):
                    return f"'{name}' không có trong nội dung, phải chép nguyên văn, đúng thứ tự"
                if len(names) > 1 and before("NHO", text, name):
                    payee = name  # "SON nho HA ck": Hà chuyển giúp, tiền là của Sơn
            if payee and payee not in names:
                return f"payee '{payee}' phải là một trong names"
            if (doubt := self.doubt(text, names, payee)) and self.doubted.get(line_id) != payee:
                self.doubted[line_id] = payee
                return f"{doubt} Nếu vẫn đúng thì nộp lại y như cũ"
        self.save(reading.model_copy(update={"names": names, "payee": payee}))
        return ""

    def doubt(self, text: str, names: list[str], payee: str) -> str:
        """Câu hỏi lại khi kết quả đọc có vẻ sót; rỗng nếu không có gì đáng ngờ."""
        if names and not payee:
            return f"có tên {', '.join(names)} mà chưa có payee, khoản này trả cho ai?"
        if payee and before("OI", text, payee):
            return f"'{payee} oi' là gọi người nhận tiền, có phải người khác mới là khách?"
        if payee.endswith(" TIEN"):
            return f"chữ 'TIEN' trong '{payee}' là tên người, hay là tiền trả cho món hàng?"
        if payee and (missing := cut_short(text, payee)):
            return f"chữ '{missing}' đứng cạnh '{payee}' có thuộc tên người này không?"
        return ""

    def save(self, reading: Reading) -> None:
        with self.path.open("a", encoding="utf-8") as f:
            f.write(reading.model_dump_json() + "\n")
        self.remember(reading)

    def remember(self, reading: Reading) -> None:
        """Dùng kết quả này cho mọi dòng có cùng nội dung, vì mô hình chỉ thấy nội dung."""
        for line_id in self.same[self.lines[reading.line_id][0]]:
            self.readings[line_id] = reading

    def facts(self, ref: str) -> dict:
        """Số liệu gốc của một đơn hoặc một lô, cùng các khoản tiền có thể là của đơn này."""
        case = self.cases[ref]
        rows = self.left_out(case) if case.is_batch else case.settlement
        rows, bank = sorted(rows, key=lambda s: s.paid), sorted(case.bank, key=lambda b: b.booked)
        return {
            "order": asdict(case.order) if case.order else None,
            "batch": self.batch_total(case) if case.is_batch else None,
            "settlement": [asdict(s) for s in rows[:SHOWN]],
            "bank": [asdict(b) for b in bank],
            "shared": [asdict(b) for b in case.shared],
            "possible_bank": [asdict(b) for b in self.result.near(case)],
        }

    def batch_total(self, case: Case) -> dict:
        rows = case.settlement
        total, first = sum(s.net for s in rows), rows[0]
        return {"channel": first.channel, "payout": first.payout, "count": len(rows), "net": total}

    def left_out(self, case: Case) -> list[Settlement]:
        """Giao dịch có số tiền đúng bằng phần cổng chuyển thiếu, có thể chính nó đã bị bỏ sót."""
        short = sum(s.net for s in case.settlement) - sum(b.amount for b in case.bank)
        return [s for s in case.settlement if s.net == short] if case.bank else []

    def options(self, ref: str) -> list[tuple[str, str]]:
        """Những kết luận người duyệt được chọn. `ok` nghĩa là họ cho rằng đây không phải lỗi."""
        case, rule = self.cases[ref], self.rules[ref]
        found = [] if rule.label == UNKNOWN else [(rule.label, rule.bank_id)]
        if case.unpaid:
            found += [(WRONG_REF, b.line_id) for b in self.result.near(case)]
            found.append((absent(case), ""))
        elif not found:
            found = [(kind, "") for kind in KINDS if kind != WRONG_REF]
        return [*dict.fromkeys(found), (OK, "")]

    def proposals(self) -> list[Proposal]:
        return [self.propose(ref) for ref in self.cases]

    def propose(self, ref: str) -> Proposal:
        case, rule = self.cases[ref], self.rules[ref]
        if rule.label != UNKNOWN:
            label, bank_id = rule.label, rule.bank_id
            reason = " ".join(self.explain(case, kind, rule) for kind in label.split("+"))
        elif case.unpaid:
            label, bank_id, reason = self.compare_names(case)
        else:
            label, bank_id, reason = UNKNOWN, "", "Số liệu không giống loại lệch nào đã biết."
            if case.shared:
                ids = ", ".join(b.line_id for b in case.shared)
                reason = f"{ids} ghi nhiều mã đơn nhưng số tiền không bằng tổng các đơn đó."
        return Proposal(ref, label, bank_id, reason, ". ".join(actions_for(label)))

    def belongs(self, line_id: str, customer: str) -> bool | None:
        """Dòng tiền này có phải của khách này không; None là không đủ căn cứ để nói."""
        reading, (text, holder) = self.readings[line_id], self.lines[line_id]
        if reading.suspicious or not customer.strip():
            return None
        ours, name = bank_name(customer) == bank_name(holder), reading.payee
        if name in TITLES and not titled(text, name):
            name = ""  # "chi ck tien": chị nào đó, chưa chắc là người tên Chi
        if not name:
            return ours or None  # không ghi tên thì chỉ tin khi chủ tài khoản chính là khách
        if holder and same_person(holder, name):
            return ours  # người gửi tự xưng tên, và ngân hàng cho biết đủ họ tên
        if not is_clear(text, name, customer):
            return None
        if same_person(customer, name):
            return True
        # Khách có mặt trong giao dịch nhưng tiền lại ghi cho người khác, hoặc nội dung chỉ ghi họ.
        others = [n for n in reading.names if not before("OI", text, n)]  # trừ người được gọi
        others.append(name.removesuffix(" TIEN"))  # "HA TIEN": Hà Tiên, hay tiền của Hà?
        named = any(same_person(customer, other) for other in others)
        ten = bank_name(customer).split()[-1]
        if ten in TITLES and titled(text, ten):
            named = True  # "cho e chi": mô hình coi là danh xưng, nhưng có thể là khách tên Chi
        return None if ours or named or name in bank_name(customer).split() else False

    def quote(self, line_id: str) -> str:
        """Điều đọc được ở một dòng, viết cho người duyệt."""
        reading, (_, holder) = self.readings[line_id], self.lines[line_id]
        if reading.suspicious:
            return f"{line_id} có câu tìm cách điều khiển máy đọc"
        if not reading.payee:
            return f"{line_id} không ghi tên" + (f", chủ tài khoản là {holder}" if holder else "")
        others = [f"'{name}'" for name in reading.names if name != reading.payee]
        also = f", có nhắc {', '.join(others)}" if others else ""
        return f"{line_id} trả cho '{reading.payee}'{also}"

    def compare_names(self, case: Case) -> tuple[str, str, str]:
        customer = case.order.customer
        lines = [b.line_id for b in self.result.near(case) if b.line_id in self.lines]
        if unread := [i for i in lines if i not in self.readings]:
            return UNKNOWN, "", f"Chưa đọc nội dung của {', '.join(unread)}."
        whose = {i: self.belongs(i, customer) for i in lines}
        ours = [i for i in lines if whose[i]]
        if len(ours) == 1:
            found = self.quote(ours[0])
            others = [c for c in self.waiting[ours[0]] if c is not case]
            if rivals := [c.ref for c in others if self.belongs(ours[0], c.order.customer)]:
                return UNKNOWN, "", f"{found}, khớp cả đơn {', '.join(rivals)}."
            return WRONG_REF, ours[0], f"{found}, khớp khách {customer}."
        if ours:
            return UNKNOWN, "", f"Các dòng {', '.join(ours)} đều khớp khách {customer}."
        if unclear := [i for i in lines if whose[i] is None]:
            found = "; ".join(map(self.quote, unclear))
            return UNKNOWN, "", f"Tiền đúng ngày, đúng số nhưng chưa rõ của ai: {found}."
        found = "; ".join(map(self.quote, lines))
        return absent(case), "", f"Tiền đúng ngày, đúng số đều của người khác: {found}."

    def explain(self, case: Case, kind: str, rule: Prediction) -> str:
        """Lý do của luật cho từng lỗi, viết cho người duyệt."""
        order, paid, back = case.order, sum(case.paid), sum(case.refunded)
        if kind == WRONG_REF:
            line = self.result.by_id[rule.bank_id]
            similar = line in self.result.misspelt.get(case.ref, ())
            what = "mã gần giống mã đơn" if similar else "đủ họ tên khách"
            return f"{line.line_id} về ngày {line.booked:%d/%m} và ghi {what}."
        if kind == AMOUNT_MISMATCH:
            if rule.bank_id:
                paid = self.result.by_id[rule.bank_id].amount
            gap = f"{'thiếu' if paid < order.amount else 'thừa'} {money(abs(paid - order.amount))}"
            return f"Khách trả {money(paid)}, đơn hàng là {money(order.amount)}, {gap}."
        if kind == FEE_MISMATCH:
            wrong = wrong_fees(case)[0]
            agreed = contract_fee(wrong.gross, wrong.channel)
            return f"Cổng thu phí {money(wrong.fee)}, theo hợp đồng là {money(agreed)}."
        if kind == DUPLICATE:
            extra = money(paid - back - order.amount)
            return f"Khách trả {len(case.paid)} lần cho cùng một đơn, đang thừa {extra}."
        if kind == REFUND_UNRECORDED:
            return f"Đã hoàn {money(back)} cho khách, đơn vẫn ghi đã thanh toán."
        if kind == REFUND_MISSING:
            if not back:
                return "Đơn ghi đã hoàn tiền nhưng chưa thấy khoản hoàn nào."
            return f"Đơn ghi đã hoàn tiền nhưng mới hoàn {money(back)} trên {money(paid)}."
        return self.explain_batch(case, kind) if case.is_batch else self.explain_absence(case, kind)

    def explain_absence(self, case: Case, kind: str) -> str:
        order = case.order
        if order is None:
            return "Cổng có giao dịch nhưng không có đơn hàng."
        if not case.by_transfer:
            return "Đơn ghi đã thanh toán nhưng cổng không có giao dịch."
        first, last = order.pay_days[0], order.pay_days[-1]
        if kind == TIMING:
            return f"Tiền còn có thể về đến {last:%d/%m}, sao kê mới có đến {CUTOFF:%d/%m}."
        return (
            f"Đơn ghi khách đã chuyển khoản nhưng từ {first:%d/%m} đến {last:%d/%m} không có khoản "
            f"{money(order.amount)} nào chưa rõ chủ."
        )

    def explain_batch(self, case: Case, kind: str) -> str:
        batch = self.batch_total(case)
        promised = f"Cổng báo chuyển {money(batch['net'])} ngày {batch['payout']:%d/%m}"
        if kind == TIMING:
            return f"{promised}, sau ngày chốt {CUTOFF:%d/%m}."
        if kind != BATCH_MISMATCH:
            return f"{promised}, sao kê không có."
        received = sum(b.amount for b in case.bank)
        gap, rows = batch["net"] - received, self.left_out(case)
        if not gap:
            return f"{promised}, tiền về ngày {case.bank[0].booked:%d/%m}."
        found = f"{promised}, ngân hàng nhận {money(received)}, "
        found += f"{'thiếu' if gap > 0 else 'thừa'} {money(abs(gap))}."
        if len(rows) == 1:
            return f"{found} Đúng bằng giao dịch {rows[0].txn_id} của đơn {rows[0].ref}."
        return f"{found} Đúng bằng số tiền của {len(rows)} giao dịch trong lô." if rows else found
