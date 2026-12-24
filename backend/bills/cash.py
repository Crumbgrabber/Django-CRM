"""Turn LineLedger journal entries into rows that count money when it moved.

An unpaid bill or invoice (no bank or card line, something in payable or
receivable) counts nothing. The payment counts its share of that document's
lines, under their categories, on the payment date. Bill payments follow the
bill LineLedger applied them to. Anything else is matched per account and
contact: the same amount first, then the oldest.
"""

from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from bills.models import LedgerTransaction

MONEY_SUBTYPES = frozenset({"bank", "credit_card", "undeposited_funds"})
OWED_SUBTYPES = frozenset({"accounts_payable", "accounts_receivable"})
COST_TYPES = frozenset({"expense"})
INCOME_TYPES = frozenset({"income"})
# An entry with no money in it that stays inside these re-sorts what was
# already counted, such as moving a cost out of the holding category.
RESORT_TYPES = COST_TYPES | INCOME_TYPES | {"equity"}


@dataclass
class Owed:
    """One payable or receivable amount still waiting for its money."""

    entry: dict
    key: tuple  # (account id, contact id)
    total: int  # debit minus credit on the payable or receivable line
    share: Fraction  # this item's part of the entry's other lines
    lines: list
    used: int = 0  # how much of abs(total) is settled or credited away

    @property
    def left(self) -> int:
        return abs(self.total) - self.used


def _net(line) -> int:
    return line["debit_cents"] - line["credit_cents"]


class _Book:
    def __init__(self, accounts: dict, vendor_ids: set):
        self.accounts = accounts  # id to (type, subtype)
        self.vendor_ids = vendor_ids
        self.rows: dict[tuple, dict] = {}

    def subtype(self, line) -> str:
        return self.accounts[line["account_id"]][1]

    def type(self, line) -> str:
        return self.accounts[line["account_id"]][0]

    def vendor_of(self, *entries):
        for entry in entries:
            for line in entry["lines"]:
                if line["contact_id"] in self.vendor_ids:
                    return line["contact_id"]
        return None

    def add(self, entry, line, kind, amount, account_id, vendor, memo=None):
        key = (entry["id"], line["id"])
        if key in self.rows:
            self.rows[key]["amount_cents"] += amount
            return
        self.rows[key] = {
            "entry_id": entry["id"],
            "line_id": line["id"],
            "date": date.fromisoformat(entry["entry_date"]),
            "description": memo or line["memo"] or entry["memo"],
            "kind": kind,
            "amount_cents": amount,
            "account": account_id,
            "category": line["account_id"],
            "vendor": vendor,
        }

    def add_line(self, entry, line, debit, account_id, vendor, memo=None):
        """A categorised amount; ``debit`` is positive when it was debited."""
        line_type = self.type(line)
        if line_type in COST_TYPES:
            kind, amount = LedgerTransaction.KIND_COST, debit
        elif line_type in INCOME_TYPES:
            kind, amount = LedgerTransaction.KIND_INCOME, -debit
        else:
            kind, amount = LedgerTransaction.KIND_OTHER, debit
        self.add(entry, line, kind, amount, account_id, vendor, memo)

    def direct(self, entry, money, others):
        """A money entry's own lines: its categories and any transfer in it."""
        paid_from = money[0]["account_id"]
        entry_vendor = self.vendor_of(entry)
        for line in others:
            if self.subtype(line) in OWED_SUBTYPES:
                continue
            vendor = line["contact_id"]
            if vendor not in self.vendor_ids:
                vendor = entry_vendor
            self.add_line(entry, line, _net(line), paid_from, vendor)
        source = next((ln for ln in money if ln["credit_cents"]), None)
        available = sum(ln["credit_cents"] for ln in money)
        for line in money:
            amount = min(line["debit_cents"], available)
            if not amount:
                continue
            available -= amount
            self.add(
                entry,
                line,
                LedgerTransaction.KIND_MOVED,
                amount,
                source and source["account_id"],
                entry_vendor,
            )

    def recognise(self, item: Owed, amount: int, payment, paid_from):
        """Count ``amount`` of ``item`` as paid by ``payment``."""
        before, after = item.used, item.used + amount
        item.used = after
        for line in item.lines:
            whole = _net(line) * item.share / abs(item.total)
            debit = round(whole * after) - round(whole * before)
            if not debit:
                continue
            vendor = line["contact_id"]
            if vendor not in self.vendor_ids:
                vendor = self.vendor_of(item.entry, payment)
            memo = line["memo"] or payment["memo"] or item.entry["memo"]
            self.add_line(payment, line, debit, paid_from, vendor, memo)


def _open_items(entry, owed_lines, others) -> list[Owed]:
    by_sign: dict[bool, int] = {}
    for line in owed_lines:
        by_sign[_net(line) > 0] = by_sign.get(_net(line) > 0, 0) + abs(_net(line))
    main_sign = max(by_sign, key=by_sign.get)
    return [
        Owed(
            entry=entry,
            key=(line["account_id"], line["contact_id"]),
            total=_net(line),
            share=Fraction(abs(_net(line)), by_sign[main_sign]),
            lines=others,
        )
        for line in owed_lines
        if _net(line) and (_net(line) > 0) == main_sign
    ]


def _net_credits(items: list[Owed]) -> None:
    """A vendor credit or credit memo pays off open documents without money."""
    for index, item in enumerate(items):
        for other in items[:index]:
            if other.key != item.key or (other.total > 0) == (item.total > 0):
                continue
            amount = min(item.left, other.left)
            item.used += amount
            other.used += amount


def _candidates(items, key, sign, amount, day) -> list[Owed]:
    matches = [i for i in items if i.key == key and i.left and (i.total > 0) != sign]
    return sorted(
        matches,
        key=lambda i: (
            i.entry["entry_date"] > day,
            i.left != amount,
            i.entry["entry_date"],
            i.entry["id"],
        ),
    )


def transaction_rows(
    entries: list[dict], accounts: dict, vendor_ids: set, applied: dict | None = None
) -> list[dict]:
    """Rows for ``entries`` (posted, not voided).

    ``applied`` maps a bill payment's entry id to the (bill entry id, fraction
    of that bill) pairs LineLedger recorded.
    """
    applied = applied or {}
    book = _Book(accounts, vendor_ids)
    items: list[Owed] = []
    payments = []
    for entry in sorted(entries, key=lambda e: (e["entry_date"], e["id"])):
        lines = entry["lines"]
        money = [ln for ln in lines if book.subtype(ln) in MONEY_SUBTYPES]
        others = [ln for ln in lines if ln not in money]
        owed = [ln for ln in others if book.subtype(ln) in OWED_SUBTYPES]
        if money:
            book.direct(entry, money, others)
            payments.extend((entry, ln, money[0]["account_id"]) for ln in owed)
        elif owed:
            rest = [ln for ln in others if ln not in owed]
            if rest:
                items.extend(_open_items(entry, owed, rest))
        elif lines and all(book.type(ln) in RESORT_TYPES for ln in lines):
            for line in lines:
                book.add_line(entry, line, _net(line), None, book.vendor_of(entry))
    _net_credits(items)

    left = {line["id"]: abs(_net(line)) for _, line, _ in payments}
    # Recorded applications first, so matching by amount cannot take their bills.
    for entry, line, paid_from in payments:
        for bill_entry, fraction in applied.get(entry["id"], ()):
            for item in items:
                if item.entry["id"] != bill_entry or (item.total > 0) == (
                    _net(line) > 0
                ):
                    continue
                amount = min(
                    round(abs(item.total) * fraction), item.left, left[line["id"]]
                )
                left[line["id"]] -= amount
                book.recognise(item, amount, entry, paid_from)
    for entry, line, paid_from in payments:
        key = (line["account_id"], line["contact_id"])
        for item in _candidates(
            items, key, _net(line) > 0, left[line["id"]], entry["entry_date"]
        ):
            amount = min(item.left, left[line["id"]])
            if not amount:
                break
            left[line["id"]] -= amount
            book.recognise(item, amount, entry, paid_from)
        if left[line["id"]]:
            # Paid ahead of any document: shown, not counted.
            sign = 1 if _net(line) > 0 else -1
            book.add(
                entry,
                line,
                LedgerTransaction.KIND_OTHER,
                sign * left[line["id"]],
                paid_from,
                book.vendor_of(entry),
            )
    return [row for row in book.rows.values() if row["amount_cents"]]
