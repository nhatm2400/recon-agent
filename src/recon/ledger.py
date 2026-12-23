"""Sổ duyệt: mỗi đơn một quyết định, mỗi dòng tiền gắn cho một đơn, lần ghi nào cũng có nhật ký.

Quyết định và nhật ký nằm chung một giao dịch SQLite, nên bị ngắt lúc nào cũng không lệch nhau.
"""

import hashlib
import json
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import astuple, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .models import KEEP_DAYS, OK, TIMING, Carried, PastOrder
from .proposals import Book

SCHEMA = """
CREATE TABLE IF NOT EXISTS decisions (
    ref TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    bank_id TEXT UNIQUE,
    note TEXT NOT NULL,
    digest TEXT NOT NULL,
    actor TEXT NOT NULL,
    at TEXT NOT NULL
) STRICT;
CREATE TABLE IF NOT EXISTS audit (
    seq INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    event TEXT NOT NULL,
    ref TEXT NOT NULL,
    detail TEXT NOT NULL,
    hash TEXT NOT NULL
) STRICT;
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
BEGIN SELECT RAISE(ABORT, 'nhật ký chỉ được ghi thêm'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
BEGIN SELECT RAISE(ABORT, 'nhật ký chỉ được ghi thêm'); END;
"""
APPROVE, UNDO = "approve", "undo"


class Refused(ValueError):
    """Không ghi, kèm lý do để người duyệt đọc."""


@dataclass(frozen=True)
class Choice:
    """Điều người duyệt chọn cho một đơn."""

    ref: str
    label: str
    bank_id: str = ""
    note: str = ""
    digest: str = ""  # dấu của số liệu mà người duyệt đã xem


@dataclass(frozen=True)
class Decision(Choice):
    actor: str = ""
    at: str = ""


def chain(before: str, row: Iterable) -> str:
    return hashlib.sha256(json.dumps([before, *row], ensure_ascii=False).encode()).hexdigest()


class Ledger:
    def __init__(self, book: Book, path: Path):
        self.book, self.path = book, path
        # Số liệu của một kỳ không đổi khi chương trình đang chạy.
        self.digests: dict[tuple[str, str], str] = {}
        with self.connect() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        try:
            yield db
        finally:
            db.close()  # giao dịch còn dở thì SQLite tự hủy

    @contextmanager
    def writing(self) -> Iterator[sqlite3.Connection]:
        """Một giao dịch ghi: xong hết thì lưu, có lỗi thì không lưu gì."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")  # giữ quyền ghi ngay, người thứ hai phải chờ
            yield db
            db.execute("COMMIT")

    def digest(self, ref: str, bank_id: str = "") -> str:
        """Dấu của mọi dòng số liệu liên quan, không phụ thuộc thứ tự dòng trong file."""
        if (ref, bank_id) not in self.digests:
            case, result = self.book.cases[ref], self.book.result
            rows = [case.order, *case.settlement, *case.bank, *case.shared, *result.possible(case)]
            if (line := result.by_id.get(bank_id)) and line not in rows:
                rows.append(line)  # dòng người duyệt tự tìm
            text = "\n".join(sorted(map(repr, rows)))
            self.digests[ref, bank_id] = hashlib.sha256(text.encode()).hexdigest()
        return self.digests[ref, bank_id]

    def stale(self, decision: Decision) -> bool:
        """Số liệu gốc đã đổi từ lúc duyệt, ví dụ file dữ liệu được xuất lại."""
        ref = decision.ref
        return ref not in self.book.cases or self.digest(ref, decision.bank_id) != decision.digest

    def decisions(self) -> dict[str, Decision]:
        with self.connect() as db:
            return self.load(db)

    def split(self) -> tuple[dict[str, Decision], dict[str, Decision]]:
        """Quyết định còn hiệu lực, và quyết định phải duyệt lại vì số liệu gốc đã đổi."""
        good, changed = {}, {}
        for ref, decision in self.decisions().items():
            (changed if self.stale(decision) else good)[ref] = decision
        return good, changed

    def waiting(self) -> Carried:
        """Những khoản kỳ sau phải biết. Mục nào chưa duyệt thì theo đề xuất."""
        good, _ = self.split()
        result = self.book.result
        ends = {ref: good.get(ref) or self.book.propose(ref) for ref in self.book.cases}
        late = [case for ref, case in self.book.cases.items() if ends[ref].label == TIMING]
        orders = [case.order for case in late if case.order]
        rows = [row for case in late if case.is_batch for row in case.settlement]
        past, oldest = [], result.cutoff - timedelta(days=KEEP_DAYS)
        for case in result.known.values():
            end, order = ends.get(case.ref), case.order
            if order is None or (end and end.label == TIMING):
                continue
            received = sum(case.paid) - sum(case.refunded)
            if end and end.bank_id:
                received += result.by_id[end.bank_id].amount
            if end and end.label == OK:  # người duyệt cho là xong thì kỳ sau không hỏi lại
                received = order.due
            old = PastOrder.of(order, received)
            if old.owed or old.created > oldest:
                past.append(old)
        paid = (row for case in result.known.values() if case.is_batch for row in case.settlement)
        # Khóa của mỗi dòng mở đầu bằng ngày nên so được với ngày.
        seen = {key for key in result.carried.seen if key > f"{oldest}"}
        seen |= {row.key for row in (*result.bank, *paid)}
        return Carried(orders, rows, past, seen)

    def load(self, db: sqlite3.Connection, ref: str | None = None) -> dict[str, Decision]:
        where, args = ("", ()) if ref is None else (" WHERE ref = ?", (ref,))
        rows = db.execute("SELECT * FROM decisions" + where, args)
        return {r[0]: Decision(r[0], r[1], r[2] or "", *r[3:]) for r in rows}

    def decide(self, choices: Iterable[Choice], actor: str) -> list[Decision]:
        """Ghi tất cả hoặc không ghi gì. Gửi lại đúng yêu cầu cũ thì nhận lại kết quả cũ."""
        if not (actor := actor.strip()):
            raise Refused("Thiếu tên người duyệt.")
        with self.writing() as db:
            return [self.record(db, choice, actor) for choice in choices]

    def record(self, db: sqlite3.Connection, choice: Choice, actor: str) -> Decision:
        ref, bank_id = choice.ref, choice.bank_id
        if old := self.load(db, ref).get(ref):
            if astuple(old)[:-1] == (*astuple(choice), actor):
                return old
            raise Refused(f"{ref} đã được {old.actor} duyệt lúc {old.at}.")
        self.check(choice)
        taken = db.execute("SELECT ref FROM decisions WHERE bank_id = ?", (bank_id,)).fetchone()
        if taken:
            raise Refused(f"{bank_id} đã gắn cho đơn {taken[0]}.")
        proposal = self.book.propose(ref)
        detail = {
            "label": choice.label,
            "bank_id": bank_id,
            "note": choice.note,
            "digest": choice.digest,
            "proposed": [proposal.label, proposal.bank_id, proposal.reason],
        }
        at = self.log(db, actor, APPROVE, ref, detail)
        decision = Decision(ref, choice.label, bank_id, choice.note, choice.digest, actor, at)
        row = (ref, choice.label, bank_id or None, *astuple(decision)[3:])
        db.execute("INSERT INTO decisions VALUES (?, ?, ?, ?, ?, ?, ?)", row)
        return decision

    def check(self, choice: Choice) -> None:
        ref, chosen = choice.ref, (choice.label, choice.bank_id)
        if ref not in self.book.cases:
            raise Refused(f"{ref} không phải đơn hay lô đang bị lệch.")
        if choice.digest != self.digest(ref, choice.bank_id):
            raise Refused(f"Số liệu của {ref} đã đổi từ lúc bạn mở, hãy xem lại.")
        by_hand = choice.bank_id and choice.label == self.book.linking(ref, choice.bank_id)
        if not by_hand and chosen not in self.book.options(ref):
            raise Refused(f"Kết luận '{' '.join(chosen).strip()}' không hợp với số liệu của {ref}.")
        proposal = self.book.propose(ref)
        if chosen != (proposal.label, proposal.bank_id) and not choice.note.strip():
            raise Refused(f"{ref}: kết luận khác với đề xuất thì phải ghi lý do.")

    def undo(self, ref: str, actor: str, note: str) -> None:
        """Duyệt nhầm thì hủy rồi duyệt lại. Quyết định cũ vẫn còn trong nhật ký."""
        actor, note = actor.strip(), note.strip()
        if not actor or not note:
            raise Refused("Hủy duyệt thì phải ghi tên và lý do.")
        with self.writing() as db:
            if not db.execute("DELETE FROM decisions WHERE ref = ?", (ref,)).rowcount:
                raise Refused(f"{ref} chưa được duyệt.")
            self.log(db, actor, UNDO, ref, {"note": note})

    def log(self, db: sqlite3.Connection, actor: str, event: str, ref: str, detail: dict) -> str:
        last = db.execute("SELECT seq, hash FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
        seq, before = last or (0, "")
        at = datetime.now(UTC).isoformat(timespec="milliseconds")
        row = (seq + 1, at, actor, event, ref, json.dumps(detail, ensure_ascii=False))
        values = (*row, chain(before, row))
        db.execute("INSERT INTO audit VALUES (?, ?, ?, ?, ?, ?, ?)", values)
        return at

    def audit(self) -> list[tuple]:
        with self.connect() as db:
            return db.execute("SELECT * FROM audit ORDER BY seq").fetchall()

    def verify(self) -> list[str]:
        """Dò chuỗi băm, dựng lại sổ từ nhật ký rồi so với sổ hiện tại và với dữ liệu gốc."""
        with self.connect() as db:
            db.execute("BEGIN")  # đọc hai bảng ở cùng một thời điểm
            audit = db.execute("SELECT * FROM audit ORDER BY seq").fetchall()
            decisions = self.load(db)
        problems, before, replayed = [], "", {}
        for i, (*row, hash_) in enumerate(audit, 1):
            seq, at, actor, event, ref, detail = row
            if seq != i or chain(before, row) != hash_:
                problems.append(f"Nhật ký dòng {seq} đã bị sửa, hoặc mất dòng ngay trước nó.")
            before, detail = hash_, json.loads(detail)
            if event == UNDO:
                replayed.pop(ref, None)
            else:
                chosen = (detail[k] for k in ("label", "bank_id", "note", "digest"))
                replayed[ref] = Decision(ref, *chosen, actor, at)
        for ref in sorted(replayed.keys() | decisions.keys()):
            if replayed.get(ref) != decisions.get(ref):
                problems.append(f"{ref}: sổ không khớp với nhật ký.")
        changed = (ref for ref, decision in decisions.items() if self.stale(decision))
        return problems + [f"{ref}: số liệu gốc đã đổi sau khi duyệt." for ref in changed]
