"""Chấm kết quả so với đáp án."""

from collections import Counter
from collections.abc import Iterable

from .baseline import Prediction
from .match import Result
from .models import KINDS, OK, UNKNOWN, WRONG_REF, Truth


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

    def correct(t: Truth) -> bool:
        guess = guesses.get(t.ref)
        if guess is None or guess.label != t.label:
            return False
        # Đoán đúng loại mà chỉ sai dòng tiền thì vẫn ghi sổ sai, nên không tính điểm.
        return t.label != WRONG_REF or (guess.bank_id,) == t.bank_ids

    # Lỗi nặng nhất của bước điều tra: đem tiền của người khác gắn vào đơn này.
    wrong_links = [
        p.ref
        for p in guesses.values()
        if p.label == WRONG_REF and (p.bank_id,) != answers[p.ref].bank_ids
    ]

    errors = [t for t in truth if t.label != OK]
    total, right = Counter(), Counter()
    for t in errors:
        for group in (t.label, "hard" if t.hard else "easy", "all"):
            total[group] += 1
            right[group] += correct(t)
    unknown = sum(guesses[t.ref].label == UNKNOWN for t in errors if t.ref in guesses)
    return {
        "orders": len(truth),
        "matched": len(result.matched),
        "false_matches": false_matches,
        "false_alarms": false_alarms,
        "wrong_links": wrong_links,
        "unknown": unknown,
        "wrong": total["all"] - right["all"] - unknown,
        "groups": {g: (right[g], total[g]) for g in (*KINDS, "easy", "hard", "all")},
    }


def report(s: dict) -> str:
    lines = [
        f"Đơn hàng: {s['orders']}, tự khớp: {s['matched']}",
        f"Khớp nhầm: {len(s['false_matches'])}, báo động giả: {len(s['false_alarms'])}",
        f"Case chuyển người xử lý: {s['unknown']}, phân loại sai: {s['wrong']}, "
        f"trong đó gắn nhầm tiền: {len(s['wrong_links'])}",
        "",
        "| Nhóm | Đúng | Tổng | Tỉ lệ |",
        "|---|---|---|---|",
    ]
    for group, (right, total) in s["groups"].items():
        rate = f"{right / total:.1%}" if total else "-"
        lines.append(f"| {group} | {right} | {total} | {rate} |")
    return "\n".join(lines)
