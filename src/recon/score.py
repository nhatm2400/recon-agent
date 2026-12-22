"""Chấm kết quả so với đáp án."""

from collections import Counter
from collections.abc import Iterable

from .baseline import Prediction
from .match import Result
from .models import KINDS, OK, UNKNOWN, WRONG_REF, Truth

GROUPS = (*KINDS, "two_kinds", UNKNOWN, "easy", "hard", "all")


def is_right(guess: Prediction | None, answer: Truth) -> bool:
    if guess is None or guess.label != answer.label:
        return False
    # Đoán đúng loại mà chỉ sai dòng tiền thì vẫn ghi sổ sai, nên không tính điểm.
    return WRONG_REF not in answer.label or (guess.bank_id,) == answer.bank_ids


def score(result: Result, predictions: Iterable[Prediction], truth: list[Truth]) -> dict:
    answers = {t.ref: t for t in truth}
    guesses = {p.ref: p for p in predictions}

    # Khớp nhầm: coi là sạch một đơn có lỗi, hoặc gắn sai dòng tiền cho đơn sạch.
    false_matches = [
        c.ref
        for c in result.matched
        if answers[c.ref].label != OK or {b.line_id for b in c.bank} != set(answers[c.ref].bank_ids)
    ]
    false_alarms = [c.ref for c in result.cases if answers[c.ref].label == OK]

    # Lỗi nặng nhất của bước điều tra: đem tiền của người khác gắn vào đơn này.
    wrong_links = [
        p.ref for p in guesses.values() if p.bank_id and (p.bank_id,) != answers[p.ref].bank_ids
    ]

    errors = [t for t in truth if t.label != OK]
    total, right = Counter(), Counter()
    for t in errors:
        kinds = t.label.split("+")
        two = ["two_kinds"] if len(kinds) > 1 else []
        for group in (*kinds, *two, "hard" if t.hard else "easy", "all"):
            total[group] += 1
            right[group] += is_right(guesses.get(t.ref), t)
    handed = [t for t in errors if t.ref in guesses and guesses[t.ref].label == UNKNOWN]
    needless = sum(t.label != UNKNOWN for t in handed)
    return {
        "checked": len(truth),
        "matched": len(result.matched),
        "false_matches": false_matches,
        "false_alarms": false_alarms,
        "wrong_links": wrong_links,
        "handed": len(handed),
        "needless": needless,
        "wrong": total["all"] - right["all"] - needless,
        "groups": {g: (right[g], total[g]) for g in GROUPS},
    }


def report(s: dict) -> str:
    lines = [
        f"Đơn hàng và lô tiền: {s['checked']}, tự khớp: {s['matched']}",
        f"Khớp nhầm: {len(s['false_matches'])}, báo động giả: {len(s['false_alarms'])}",
        f"Chuyển người xử lý: {s['handed']}, trong đó không cần thiết: {s['needless']}",
        f"Kết luận sai: {s['wrong']}, trong đó gắn nhầm tiền: {len(s['wrong_links'])}",
        "",
        "| Nhóm | Đúng | Tổng | Tỉ lệ |",
        "|---|---|---|---|",
    ]
    for group, (right, total) in s["groups"].items():
        if total:
            lines.append(f"| {group} | {right} | {total} | {right / total:.1%} |")
    return "\n".join(lines)
