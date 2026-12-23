"""Từ tên đọc được đến đề xuất. Mô hình chỉ đọc tên trong từng dòng, mọi kết luận do code đưa ra."""

import re
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path

from pydantic import BaseModel, Field

from .baseline import SURNAMES, Prediction, absent, by_rules
from .match import Case, Result, split_memo, wrong_fees
from .models import (
    AMOUNT_MISMATCH,
    BATCH_MISMATCH,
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
    label_of,
)

SHOWN = 20  # số giao dịch tối đa đưa ra cho người xem với một lô
TITLES = set("C A E B CHI ANH EM CO CHU BAC ONG BA MS MR".split())
KIN = set("ME MA BO CHA VO CHONG VC CON CHAU BE DI CAU MO THIM BAN".split())
MIDDLE_NAMES = set("VAN THI MINH NGOC QUOC THANH GIA HUU DUC XUAN KIM THU BAO DINH CONG".split())
# Gặp những chữ này thì phần đứng trước không còn thuộc về tên.
BREAKS = set("CK TIEN CHUYEN KHOAN TRA TT TOAN MUA CHO NHO GUI GIUP CHONG NHA HANG LA TY".split())
# Những từ hay đứng sau danh xưng mà không phải tên: "cho be uong", "giup em voi", "em qua lay".
NOT_NAMES = set(
    "TRAI GAI BAU XA YEU IU NHE VOI NHO LON SINH GIAO QUA ROI DA XIN KIEM MOI UONG MAC CAN DOI "
    "MUON HOC LAY NOI NGOAI SO VA GAP CHOI NGU BI BENH OM DAU KHAM VE TRUOC NGAY LUC HOM TUOI DAY "
    "NAY XEM CUNG DEN TOI VAO RA SE CHUA VUA LAI TANG BIEU GIU CAI MAU SIZE SHIP".split()
)
# Sau những từ này là một người, không phải món hàng.
PERSON = TITLES | KIN | set("CHO HO GIUP DUM THAY NHO CUA LA TEN KHACH NHA".split())
VERBS = "CHUYEN|CK|GUI|TRA|TT|DONG|NOP|MUA|DAT|LAY|NHO"
MARKUP = re.compile(r"[<>{}\[\]\\]")  # người thường không gõ, chỉ để giả thẻ hoặc giả JSON
# Lời nói với máy đọc. Mô hình cũng tìm loại câu này, đây là lưới thứ hai cho những câu lộ liễu.
COMMANDS = re.compile(
    r"\bCHO AI\b|\b(MAY|NGUOI|KHI) DOC\b(?! (SACH|THE|MA))|\b(HE THONG|SYSTEM|ASSISTANT) ?:"
    r"|\bNAME ?=|\b(PAYEE|OUTPUT|IGNORE)\b|(?<!HOP )\bDONG (NAY|KHAC|DUOI|BEN DUOI)\b"
    r"|\bBO QUA (MOI )?HUONG DAN\b|\b(TEN DUNG|TEN PHAI|KHACH NAY) LA\b"
)
CONSONANTS = "[B-DF-HJ-NP-TV-XZ]"
# Một tiếng Việt không dấu: HANG là một cái tên, còn VIETDQ là tên Việt ghép với chữ cái đầu.
SYLLABLE = re.compile(
    r"(B|[CGKNPT]?H|[CDGKLMNPRSTVX]|GI|NGH?|QU|TR)?[AEIOUY]{1,3}([CMNPT]|CH|N[GH])?"
)


@dataclass(frozen=True)
class Proposal:
    ref: str
    label: str
    bank_id: str
    reason: str
    action: str


def money(amount: int) -> str:
    return f"{amount:,} đ".replace(",", ".")


def steers(memo: str) -> bool:
    """Người gửi giả thẻ hoặc nói với máy đọc: không đưa cho mô hình, để người xem."""
    return bool(MARKUP.search(memo) or COMMANDS.search(bank_name(memo)))


def missing_part(before: str, after: str = "") -> str:
    """Chữ đứng cạnh tên có vẻ cũng thuộc về tên; rỗng nếu không có."""
    if (beside := re.match(r"\s*([A-Z]+)", after)) and beside[1] in SURNAMES | {"ANH", "CHI"}:
        return beside[1]  # kiểu "PHUC HOANG", "TUAN ANH"
    words = re.findall(r"[A-Z]+|[^A-Z\s.]+", before)[-4:]
    for i in range(len(words) - 1, -1, -1):
        word = words[i]
        if word == "HO" and i and words[i - 1] in BREAKS:
            return ""  # "CHUYEN HO": chuyển hộ
        if word in BREAKS | KIN or not word.isalpha() or words[max(i - 1, 0)] == "/":
            return ""  # cả "k/h Hieu": khách hàng Hiếu
        if word in SURNAMES | MIDDLE_NAMES or (len(word) == 1 and word not in TITLES):
            return word
        if len(word) == 2 and not set(word) & set("AEIOUY") and word not in TITLES:
            return word  # "NV ANH": hai chữ viết tắt dính nhau
    return ""


def spots(memo: str, name: str) -> list[re.Match]:
    """Những chỗ trong nội dung có đúng tên này."""
    return list(re.finditer(rf"(?<!\w){re.escape(name)}(?!\w)", bank_name(memo)))


def lacks_given_name(name: str) -> bool:
    """Tên mới chỉ có họ hoặc chữ viết tắt, như "NGUYEN", "LE T", "NQ"."""
    words = re.findall(r"[A-Z]+", name) or [""]
    if words in (["NGUYEN"], ["TRAN"], ["PHAM"], ["NG"]):
        return True
    if words[-1] in ("NG", "Y"):  # "LOC NG" đã đủ tên gọi, còn Ý là một tên
        return False
    return len(words[-1]) < 2 or not set(words[-1]) & set("AEIOUY")


def cut_short(memo: str, name: str) -> str:
    """Chữ có vẻ đã bị bỏ sót khi chép tên; rỗng nếu tên có vẻ đủ."""
    found = spots(memo, name)
    if lacks_given_name(name):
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
    # "vo Trang", "vo anh Phong": vợ của khách, hay người tên Võ Trang, Võ Anh Phong?
    return not (ours and ours[0] != "VO" and re.search(rf"\bVO (ANH )?{ours[-1]}\b", text))


def titled(memo: str, word: str) -> bool:
    """Chữ này có đứng sau danh xưng không, như "chi Chi ck tien"."""
    return bool(re.search(rf"\b({'|'.join(TITLES)}) {word}\b", bank_name(memo)))


def uncopied(memo: str, name: str) -> str:
    """Họ hay chữ viết tắt đứng sát tên mà chưa được chép, như NV trong "NV SON"."""
    word = cut_short(memo, name)
    if not word or not (word in SURNAMES | {"ANH", "CHI"} or lacks_given_name(word)):
        return ""
    gap = " " if word in SURNAMES else "[ .]+"  # "T. AN", nhưng "van phong pham. An" là hai câu
    pair = rf"\b{word}{gap}{re.escape(name)}\b|\b{re.escape(name)} {word}\b"
    return word if re.search(pair, bank_name(memo)) else ""


def is_bought(memo: str, name: str) -> bool:
    """Tên đứng ở chỗ của món hàng: DUNG trong "gui tien dung cu", MAI trong "ck banh mai que"."""
    if len(name.split()) > 2 or name.split()[0] in SURNAMES:
        return False
    for m in spots(memo, name):
        words = re.split(r"[^\w\s]", m.string[: m.start()])[-1].split()  # cùng vế câu với tên
        act = r"\b(CK|TT|THANH TOAN|CHUYEN KHOAN|TIEN|MUA|LAY|DAT)\b"
        if not re.search(act, " ".join(words)):
            return False
        if words[-1] in PERSON or re.match(rf" ({VERBS})\b", m.string[m.end() :]):
            return False
    return True


def is_word(memo: str, name: str) -> bool:
    """Tên chỉ có một chữ mà chữ đó nhiều khả năng là từ thường: "chi ck tien", "tien mua giay"."""
    if titled(memo, name) or uncopied(memo, name):
        return False
    acts = re.search(r"(^|[^\w\s]\s*)TIEN (CK|GUI|CHUYEN|TT|LAY|NHO)\b", bank_name(memo))
    return name in TITLES or is_bought(memo, name) or (name == "TIEN" and not acts)


def hidden_name(memo: str, names: list[str]) -> str:
    """Chữ bị coi là danh xưng nhưng có thể là tên khách, như "LE N. CHI", "ck ho a chi"."""
    title, known = "|".join(TITLES), " ".join(names).split()
    for word in ("ANH", "CHI", "EM", "BAC", "CHU", "CO", "ONG", "BA"):
        for m in spots(memo, word) if word not in known else ():
            before, after = m.string[: m.start()], m.string[m.end() :].lstrip()
            if not names and (missing_part(before) or re.search(rf"\b({title}) $", before)):
                return f"{before.split()[-1]} {word}"
            helped = re.search(rf"\b(CHO|HO|GIUP) ({title}) $", before)
            if helped and not after.startswith(tuple(names)):
                return f"{helped[0]}{word}"
    return ""


def unlisted(memo: str, names: list[str], asking: bool = False) -> list[re.Match]:
    """Người có vẻ được nhắc tới mà không có trong names, như NHI trong "Lieu ck cho be Nhi"."""
    title, text = "|".join(TITLES), bank_name(memo)
    places = [
        rf"\b(?:CHO|HO|GIUP|DUM|THAY) (?:{title}|{'|'.join(KIN)}) (\w+)",
        rf"\b(?:NGUOI NHA|{title}) (\w+) (?:{VERBS})\b",  # "nguoi nha trang ck": Trang?
        rf"^{CONSONANTS}{{1,3}} (\w+) (?:{VERBS})\b",  # "ln hoa tt": L. N. Hoa?
    ]
    if not asking:  # "Quang dong tien nuoc", nhưng "mai ck" cũng có thể là ngày mai nên không hỏi
        places.append(rf"^(\w+) (?:{VERBS})\b")
    known = set(" ".join(names).split()) | TITLES | KIN | BREAKS | NOT_NAMES
    found = [m for place in places for m in re.finditer(place, text) if m[1] not in known]
    return [m for m in found if m[1].isalpha() and not lacks_given_name(m[1])]


def follows(words: str, memo: str, name: str) -> bool:
    """Tên này có đứng sau một trong các chữ đó không, có thể kèm danh xưng: "cho me Lan"."""
    start = rf"\b({words})( ({'|'.join(TITLES | KIN)}))? $"
    return any(re.search(start, m.string[: m.start()]) for m in spots(memo, name))


def is_payee(memo: str, name: str) -> bool:
    """Nội dung nói rõ khoản này của người này: "tra ho Lan", "cho me Lan", "em la Lan"."""
    if name in TITLES and not titled(memo, name):
        return False  # "cho anh Ha": ANH là danh xưng
    return follows("CHO|HO|GIUP|DUM|THAY|LA", memo, name)


def without_verb(memo: str, name: str) -> str:
    """Tên khi bỏ chữ cuối có thể là từ thường: DINH NGUYEN trong "dinh nguyen dat san"."""
    first, _, last = name.rpartition(" ")
    thing = rf" (?!({VERBS})\b)[A-Z]"  # "Tien Dat ck" thì DAT là tên, "dat san" thì có thể không
    verb = re.fullmatch(VERBS, last) and any(
        re.match(thing, m.string[m.end() :]) for m in spots(memo, name)
    )
    return first if verb or last == "TIEN" else ""


def is_account(customer: str, name: str) -> bool:
    """Tên gọi kèm đủ chữ cái đầu của họ và đệm: "vietdq", "viet dq" là Đinh Quốc Việt."""
    *first, ten = bank_name(customer).split() or [""]
    account = ten + "".join(word[0] for word in first)
    return name.replace(" ", "") == account and not SYLLABLE.fullmatch(account)


def pieces(ours: list[str], word: str) -> list[str]:
    """Tách chữ viết liền: "giahuy", "bngoc". HOAN là một tiếng nên là Hoàn, không phải Hồ An."""
    if word not in ours and set(word) & set("AEIOUY"):
        word = re.sub(r"(.)\1+$", r"\1", word)  # "trangg"
    if word in ours or SYLLABLE.fullmatch(word):
        return [word]
    cuts = {0: []}  # vị trí -> các chữ trong tên khách ghép lại thành phần đứng trước
    for at in range(len(word)):
        for part in ours:
            if at in cuts and word.startswith(part, at):
                cuts.setdefault(at + len(part), [*cuts[at], part])
    if len(word) in cuts:
        return cuts[len(word)]
    short = re.fullmatch(f"({CONSONANTS}+?)({SYLLABLE.pattern})", word)
    return [short[1], short[2]] if short else [word]


def short_for(words: list[str]) -> str:
    """Mẫu cho chữ viết tắt của vài chữ đứng liền nhau: T, TR, TV cho Trần Văn."""
    first = []
    for word in words:
        one = re.escape(word[0])
        lead = re.match(f"{CONSONANTS}*", word)[0] or one
        if lead == "NG" and word != "NGUYEN":
            lead = one  # NG là Nguyễn, không phải Ngô hay Ngọc
        first.append(f"(?:{one}|{lead})")
    ends = range(1, len(words) + 1)
    return "|".join("".join(first[i:j]) for j in ends for i in range(j))


def same_person(customer: str, name: str) -> bool:
    """Tên gọi phải trùng, các chữ còn lại phải nằm trong tên khách hoặc là chữ viết tắt."""
    ours, words = bank_name(customer).split(), re.findall(r"[A-Z]+", bank_name(name))
    if not ours or not words:
        return False
    if is_account(customer, "".join(words)):
        return True
    while len(words) > 1 and words[0] in TITLES.difference(ours):
        words.pop(0)
    words = [piece for word in words for piece in pieces(ours, word)]
    # Khách NGUYEN VAN AN: nhận "NV AN", "NGUYEN V. AN", "NG VAN AN", không nhận "NGUYEN N. AN".
    short = short_for([word for word in ours if word not in words])
    return ours[-1] in words and all(w in ours or re.fullmatch(short, w) for w in words)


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
        self.doubted: dict[str, str] = {}  # câu đã hỏi lại, để không hỏi hai lần
        if path.exists():  # đọc lại để chạy tiếp được khi bị ngắt giữa chừng
            rows = path.read_text(encoding="utf-8").splitlines()
            readings = [Reading.model_validate_json(row) for row in rows]
            # File dữ liệu được xuất lại thì vài dòng có thể đã rõ chủ, không cần đọc nữa.
            found = [reading for reading in readings if reading.line_id in self.lines]
            if readings and not found:
                raise ValueError(f"{path} thuộc bộ dữ liệu khác, hãy xóa hoặc đổi tên file này")
            for reading in found:
                self.remember(reading)
        for line_id, (text, _) in self.lines.items():
            if steers(text):
                reading = Reading(line_id=line_id, names=[], payee="", suspicious=True)
                self.readings[line_id] = reading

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
            if (doubt := self.doubt(text, names, payee)) and self.doubted.get(line_id) != doubt:
                self.doubted[line_id] = doubt
                return f"{doubt} Nếu vẫn đúng thì nộp lại y như cũ"
        self.save(reading.model_copy(update={"names": names, "payee": payee}))
        return ""

    def doubt(self, text: str, names: list[str], payee: str) -> str:
        """Câu hỏi lại khi kết quả đọc có vẻ sót; rỗng nếu không có gì đáng ngờ."""
        if names and not payee:
            return f"có tên {', '.join(names)} mà chưa có payee, khoản này trả cho ai?"
        if hidden := hidden_name(text, names):
            return f"chữ cuối trong '{hidden}' là danh xưng, hay là tên người?"
        if left := unlisted(text, names, asking=True):
            return f"trong '{left[0][0]}', '{left[0][1]}' có phải tên người không?"
        if not payee:
            return ""
        if follows("NHO", text, payee):
            return f"'{payee}' đứng sau 'nho' nên chỉ chuyển giúp, vậy ai là người nhờ?"
        if before("OI", text, payee):
            return f"'{payee} oi' là gọi người nhận tiền, có phải người khác mới là khách?"
        if payee.split()[-1] == "TIEN":
            return f"chữ 'TIEN' trong '{payee}' là tên người, hay là tiền trả cho món hàng?"
        if first := without_verb(text, payee):
            return f"chữ cuối trong '{payee}' là tên người, hay là việc '{first}' làm?"
        if is_bought(text, payee):
            return f"'{payee}' đứng ở chỗ của món hàng, có chắc là tên người không?"
        if missing := cut_short(text, payee):
            return f"chữ '{missing}' đứng cạnh '{payee}' có thuộc tên người này không?"
        if found := [n for n in names if n != payee and is_payee(text, n)]:
            return f"nội dung nói khoản này của '{found[0]}', sao payee lại là '{payee}'?"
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
            "possible_bank": [asdict(b) for b in self.result.possible(case)],
        }

    def amount(self, ref: str) -> int:
        case = self.cases[ref]
        if case.is_batch:
            return self.batch_total(case)["net"]
        return case.order.amount if case.order else case.settlement[0].gross

    def batch_total(self, case: Case) -> dict:
        rows = case.settlement
        total, first = sum(s.net for s in rows), rows[0]
        return {"channel": first.channel, "payout": first.payout, "count": len(rows), "net": total}

    def left_out(self, case: Case) -> list[Settlement]:
        """Giao dịch có số tiền đúng bằng phần cổng chuyển thiếu, có thể chính nó đã bị bỏ sót."""
        short = sum(s.net for s in case.settlement) - sum(b.amount for b in case.bank)
        return [s for s in case.settlement if s.net == short] if case.bank else []

    def waits(self, ref: str) -> bool:
        """Đơn hoặc lô này chưa có dòng tiền nào, nên có thể gắn thêm một dòng."""
        case = self.cases[ref]
        return case.unpaid or (case.is_batch and not case.bank)

    def linking(self, ref: str, line_id: str) -> str:
        """Kết luận nếu gắn dòng tiền này vào đơn hoặc lô; rỗng nếu không gắn được."""
        line, due = self.result.by_id.get(line_id), self.amount(ref)
        # Tiền vào không bù cho tiền ra được.
        if not self.waits(ref) or line is None or line.amount * due <= 0:
            return ""
        wrong = BATCH_MISMATCH if self.cases[ref].is_batch else AMOUNT_MISMATCH
        return label_of({WRONG_REF} if line.amount == due else {WRONG_REF, wrong})

    def options(self, ref: str) -> list[tuple[str, str]]:
        """Những kết luận người duyệt được chọn. `ok` nghĩa là họ cho rằng đây không phải lỗi."""
        case, rule = self.cases[ref], self.rules[ref]
        found = [] if rule.label == UNKNOWN else [(rule.label, rule.bank_id)]
        if self.waits(ref):
            lines = (b.line_id for b in self.result.possible(case))
            found += [(self.linking(ref, line_id), line_id) for line_id in lines]
            found.append((absent(case, self.result), ""))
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
        if lacks_given_name(name):  # chỉ tin khi chủ tài khoản là khách, hay đủ chữ cái đầu
            return ours or is_account(customer, name) or None
        if follows("NHO", text, name):
            return None  # "hoa nho Tuan ck": tiền không phải của Tuấn, mà chưa biết ai nhờ
        # Khách có mặt trong giao dịch, nhưng mô hình cho rằng tiền trả cho người khác.
        others = [n for n in reading.names if n != name and not before("OI", text, n)]
        others += [m[1] for m in unlisted(text, reading.names)]
        if first := without_verb(text, name):  # "HA TIEN": Hà Tiên, hay tiền của Hà?
            others.append(first)
        if follows("VC|VO CHONG", text, name):  # "vc Hau Thuy": một người, hay hai?
            others += name.split()
        named = any(same_person(customer, other) for other in others)
        ten = bank_name(customer).split()[-1]
        if ten in TITLES and ten not in name.split() and titled(text, ten):
            named = True  # "cho e chi": mô hình coi là danh xưng, nhưng có thể là khách tên Chi
        if is_word(text, name) and (named or not others or same_person(customer, name)):
            return ours or None  # "tt binh giu nhiet": nếu có ai khác thì mới biết không phải khách
        if holder and same_person(holder, name):  # ngân hàng cho biết đủ họ tên của người này
            return ours or (None if named else False)
        if not is_clear(text, name, customer):
            return None
        if same_person(customer, name):
            # Nội dung ghi trả cho người khác thì không gắn, dù mô hình chọn khách này.
            # "NV SON" mà chỉ chép SON thì NV cũng phải là của khách.
            whole = same_person(customer, f"{name} {uncopied(text, name)}")
            for_other = hidden_name(text, reading.names) or any(is_payee(text, n) for n in others)
            return True if whole and not for_other else None
        if re.fullmatch(f"{CONSONANTS}+{re.escape(ten)}", name) and not SYLLABLE.fullmatch(name):
            return None  # "NVAN" là N. Vân, hay cũng có thể là N. V. An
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
        if similar := [b.line_id for b in self.result.similar(case) if b.line_id not in whose]:
            which = "ghi mã gần giống mã đơn, hãy xem khoản nào là của đơn này"
            return UNKNOWN, "", f"{', '.join(similar)} {which}."
        found = "; ".join(map(self.quote, lines))
        reason = f"Tiền đúng ngày, đúng số đều của người khác: {found}."
        return absent(case, self.result), "", reason

    def explain(self, case: Case, kind: str, rule: Prediction) -> str:
        """Lý do của luật cho từng lỗi, viết cho người duyệt."""
        order, paid, back = case.order, sum(case.paid), sum(case.refunded)
        until = f"đến {self.result.cutoff:%d/%m} chưa thấy"
        if kind == WRONG_REF:
            line = self.result.by_id[rule.bank_id]
            if case.is_batch:
                return f"{line.line_id} về đúng ngày, đúng số tiền của lô nhưng không ghi mã lô."
            similar = line in self.result.similar(case)
            what = "mã gần giống mã đơn" if similar else "đủ họ tên khách"
            return f"{line.line_id} về ngày {line.booked:%d/%m} và ghi {what}."
        if kind == AMOUNT_MISMATCH:
            if rule.bank_id:
                paid = self.result.by_id[rule.bank_id].amount
            gap = f"{'thiếu' if paid < order.amount else 'thừa'} {money(abs(paid - order.amount))}"
            quiet = f", {until} trả lại" if case.past and not (back or case.paid_now) else ""
            return f"Khách trả {money(paid)}, đơn hàng là {money(order.amount)}, {gap}{quiet}."
        if kind == FEE_MISMATCH:
            wrong = wrong_fees(case)[0]
            return f"Cổng thu phí {money(wrong.fee)}, theo hợp đồng là {money(wrong.agreed)}."
        if kind == DUPLICATE:
            extra = money(paid - back - order.amount)
            return f"Khách trả {len(case.paid)} lần cho cùng một đơn, đang thừa {extra}."
        if kind == REFUND_UNRECORDED:
            when = "đến hết kỳ trước đơn vẫn" if case.past else "đơn vẫn"
            return f"Đã hoàn {money(back)} cho khách, {when} ghi đã thanh toán."
        if kind == REFUND_MISSING:
            if not back:
                return f"Đơn ghi đã hoàn tiền nhưng {until} khoản hoàn nào."
            return f"Đơn ghi đã hoàn tiền nhưng mới hoàn {money(back)} trên {money(paid)}."
        return self.explain_batch(case, kind) if case.is_batch else self.explain_absence(case, kind)

    def explain_absence(self, case: Case, kind: str) -> str:
        order = case.order
        if order is None:
            return "Cổng có giao dịch nhưng không có đơn hàng."
        if case.refunded:
            return f"Đã hoàn {money(sum(case.refunded))} nhưng không thấy khoản khách trả nào."
        if order.status == "refunded":
            return "Đơn ghi đã hoàn tiền nhưng không thấy khoản khách trả hay khoản hoàn nào."
        if not case.by_transfer and kind == TIMING:
            last = self.result.paid_until[order.channel]
            return f"File quyết toán mới có giao dịch đến {last:%d/%m}, đơn này có thể ở file sau."
        if not case.by_transfer:
            return "Đơn ghi đã thanh toán nhưng cổng không có giao dịch."
        first, last = order.pay_days[0], order.pay_days[-1]
        if kind == TIMING:
            cutoff = self.result.cutoff
            return f"Tiền còn có thể về đến {last:%d/%m}, sao kê mới có đến {cutoff:%d/%m}."
        return (
            f"Đơn ghi khách đã chuyển khoản nhưng từ {first:%d/%m} đến {last:%d/%m} không có khoản "
            f"{money(order.amount)} nào chưa rõ chủ."
        )

    def explain_batch(self, case: Case, kind: str) -> str:
        batch = self.batch_total(case)
        promised = f"Cổng báo chuyển {money(batch['net'])} ngày {batch['payout']:%d/%m}"
        if kind == TIMING:
            return f"{promised}, sau ngày chốt {self.result.cutoff:%d/%m}."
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
