"""Luật đọc và so tên người trong nội dung chuyển khoản viết không dấu."""

import re

from .baseline import SURNAMES
from .models import bank_name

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


def may_hide(customer: str, name: str) -> bool:
    """Chữ viết liền tách được hai kiểu: "NVAN" là N. Vân, hay cũng có thể là N. V. An."""
    ten = re.escape(bank_name(customer).split()[-1])
    return bool(re.fullmatch(f"{CONSONANTS}+{ten}", name)) and not SYLLABLE.fullmatch(name)
