"""Turn LineLedger journal entries into rows that count money when it moved.

Entries are read once, in date order. An entry with no bank or card line that
leaves something owed (a bill, an invoice, a pay run) counts nothing: it opens
an item that remembers which categories it was for. Paying the item counts its
share of them on the payment date. Moving the debt elsewhere, such as into net
pay clearing, moves the categories with it. A credit cancels only what is still
open on its date.

Payments follow the bill or invoice LineLedger applied them to. Anything else is
matched per account and contact: the same amount first, then the oldest.
"""

from dataclasses import dataclass, replace
from datetime import date
from fractions import Fraction

from bills.models import LedgerTransaction

MONEY_SUBTYPES = frozenset({"bank", "credit_card", "undeposited_funds"})
CONTROL_SUBTYPES = frozenset({"accounts_payable", "accounts_receivable"})
LIABILITY_SUBTYPES = frozenset(
    {"current_liability", "other_liability", "long_term_liability", "tax_payable"}
)
OWED_SUBTYPES = CONTROL_SUBTYPES | LIABILITY_SUBTYPES
# Money paid into one of these with nothing recorded against it may be a cost
# we cannot see. Sales tax and loan payments are expected to have nothing.
WARN_SUBTYPES = frozenset({"accounts_payable", "current_liability", "other_liability"})
COST_TYPES = frozenset({"expense"})
INCOME_TYPES = frozenset({"income"})
# An entry with nothing owed and no money that stays inside these re-sorts what
# was already counted, such as moving a cost out of the holding category.
RESORT_TYPES = COST_TYPES | INCOME_TYPES | {"equity"}


def _net(line) -> int:
    return line["debit_cents"] - line["credit_cents"]


@dataclass
class Part:
    """A categorised amount (debit positive) still waiting for its money."""

    line: dict
    entry: dict
    value: Fraction
    unknown: bool = False  # paid out, with no record of what it was for


@dataclass
class Item:
    """One amount owed, to or by us."""

    entry: dict
    key: tuple  # (account id, contact id)
    total: int  # debit minus credit on the owed line
    parts: list
    used: int = 0  # how much of abs(total) is paid, credited or moved

    @property
    def left(self) -> int:
        return abs(self.total) - self.used

    def take(self, amount: int) -> list[Part]:
        """Use ``amount`` without paying it; return what it was for."""
        self.used += amount
        share = Fraction(amount, abs(self.total))
        return [replace(p, value=p.value * share) for p in self.parts if amount]


@dataclass
class Payment:
    """Money that settled an owed account and is not yet matched in full."""

    entry: dict
    line: dict
    paid_from: int
    left: int
    applied: dict  # document entry id to the fraction of it still to be paid


class _Book:
    def __init__(self, accounts: dict, vendor_ids: set, applied: dict):
        self.accounts = accounts  # id to (type, subtype)
        self.vendor_ids = vendor_ids
        self.applied = applied
        # Fraction of each document that a recorded application will pay, so
        # neither a credit nor an unapplied payment takes it first.
        self.promised: dict[int, Fraction] = {}
        for targets in applied.values():
            for doc, fraction in targets:
                self.promised[doc] = self.promised.get(doc, 0) + fraction
        self.items: list[Item] = []
        self.waiting: list[Payment] = []
        self.rows: dict[tuple, dict] = {}
        self.unfollowed: set[tuple] = set()  # (payment entry id, line id)

    def subtype(self, line) -> str:
        return self.accounts[line["account_id"]][1]

    def type(self, line) -> str:
        return self.accounts[line["account_id"]][0]

    def key(self, line) -> tuple:
        return (line["account_id"], line["contact_id"])

    def vendor_of(self, line, *entries):
        candidates = [line] + [ln for entry in entries for ln in entry["lines"]]
        for candidate in candidates:
            if candidate["contact_id"] in self.vendor_ids:
                return candidate["contact_id"]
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
        if not debit:
            return
        line_type = self.type(line)
        if line_type in COST_TYPES:
            kind, amount = LedgerTransaction.KIND_COST, debit
        elif line_type in INCOME_TYPES:
            kind, amount = LedgerTransaction.KIND_INCOME, -debit
        else:
            kind, amount = LedgerTransaction.KIND_OTHER, debit
        self.add(entry, line, kind, amount, account_id, vendor, memo)

    # -- items ---------------------------------------------------------------

    def free(self, item: Item) -> int:
        """What is open and not already promised to a recorded application."""
        promised = self.promised.get(item.entry["id"], 0)
        return max(item.left - round(abs(item.total) * promised), 0)

    def matches(self, key, debit: bool) -> list[Item]:
        """Open items a ``debit`` (or credit) on ``key`` would settle."""
        return [
            i for i in self.items if i.key == key and i.left and (i.total < 0) == debit
        ]

    def release(self, item: Item, amount: int, wanted: Fraction) -> Fraction:
        """A recorded application was carried out for ``amount``."""
        done = min(Fraction(amount, abs(item.total)), wanted)
        self.promised[item.entry["id"]] -= done
        return done

    def pay(self, item: Item, amount: int, payment: Payment):
        """Count ``amount`` of ``item`` as paid by ``payment``."""
        before, after = item.used, item.used + amount
        item.used = after
        payment.left -= amount
        entry = payment.entry
        for part in item.parts:
            if part.unknown:
                self.unfollowed.add((entry["id"], payment.line["id"]))
            whole = part.value / abs(item.total)
            self.add_line(
                entry,
                part.line,
                round(whole * after) - round(whole * before),
                payment.paid_from,
                self.vendor_of(part.line, part.entry, entry),
                part.line["memo"] or entry["memo"] or part.entry["memo"],
            )

    def pay_applied(self, item: Item, payment: Payment):
        doc = item.entry["id"]
        fraction = payment.applied.get(doc)
        if not fraction or (item.total < 0) != (_net(payment.line) > 0):
            return
        amount = min(round(abs(item.total) * fraction), item.left, payment.left)
        if amount:
            payment.applied[doc] -= self.release(item, amount, fraction)
            self.pay(item, amount, payment)

    def open(self, item: Item):
        """A new item: net it against opposite ones, then money paid ahead."""
        for other in self.matches(item.key, item.total > 0):
            amount = min(self.free(item), self.free(other))
            item.used += amount
            other.used += amount
        self.items.append(item)
        for payment in self.waiting:
            self.pay_applied(item, payment)
        for payment in self.waiting:
            # Only a bill or invoice is paid ahead. Elsewhere an unexplained
            # payment is for an old balance, not for what is owed next.
            if self.subtype(payment.line) not in CONTROL_SUBTYPES:
                continue
            if self.key(payment.line) != item.key:
                continue
            if (item.total < 0) != (_net(payment.line) > 0):
                continue
            unreserved = 0 if self.reserved(payment) else payment.left
            amount = min(self.free(item), unreserved)
            if amount:
                self.pay(item, amount, payment)

    def reserved(self, payment: Payment) -> bool:
        """Whether it was applied to a document not read yet."""
        read = {i.entry["id"] for i in self.items}
        return bool(set(payment.applied) - read)

    def targets(self, entry) -> dict:
        targets: dict = {}
        for doc, fraction in self.applied.get(entry["id"], ()):
            targets[doc] = targets.get(doc, 0) + fraction
        return targets

    def settle(self, entry, line, paid_from):
        payment = Payment(entry, line, paid_from, abs(_net(line)), self.targets(entry))
        for item in self.items:
            self.pay_applied(item, payment)
        if not self.reserved(payment):
            found = self.matches(self.key(line), _net(line) > 0)
            found.sort(
                key=lambda i: (
                    self.free(i) != payment.left,
                    i.entry["entry_date"],
                    i.entry["id"],
                )
            )
            for item in found:
                amount = min(self.free(item), payment.left)
                if amount:
                    self.pay(item, amount, payment)
        self.waiting.append(payment)

    # -- entries -------------------------------------------------------------

    def money_entry(self, entry, money, others):
        paid_from = money[0]["account_id"]
        money_net = sum(_net(ln) for ln in money)
        owed = [ln for ln in others if self.subtype(ln) in OWED_SUBTYPES]
        content = [ln for ln in others if ln not in owed]
        content_net = sum(_net(ln) for ln in content)
        # Owed on the same side as the money: the part not paid yet.
        funding = [
            ln
            for ln in owed
            if content_net * money_net < 0 and _net(ln) * money_net > 0
        ]
        funded = sum(abs(_net(ln)) for ln in funding)
        unpaid = Fraction(funded, funded + abs(money_net)) if funded else Fraction(0)
        for line in content:
            self.add_line(
                entry,
                line,
                _net(line) - round(_net(line) * unpaid),
                paid_from,
                self.vendor_of(line, entry),
            )
        for line in funding:
            share = unpaid * Fraction(abs(_net(line)), funded)
            parts = [Part(ln, entry, _net(ln) * share) for ln in content]
            self.open(Item(entry, self.key(line), _net(line), parts))
        for line in owed:
            if line in funding:
                continue
            if self.subtype(line) in CONTROL_SUBTYPES or _net(line) > 0:
                self.settle(entry, line, paid_from)
            else:  # borrowed, or tax collected
                self.add_line(
                    entry, line, _net(line), paid_from, self.vendor_of(line, entry)
                )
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
                self.vendor_of(line, entry),
            )

    def owed_lines(self, lines) -> list:
        """The lines of an entry without money that leave something owed."""
        control = [ln for ln in lines if self.subtype(ln) in CONTROL_SUBTYPES]
        liability = [ln for ln in lines if self.subtype(ln) in LIABILITY_SUBTYPES]
        if control:
            moves_only = len(control) + len(liability) == len(lines)
            return control + (liability if moves_only else [])
        categorised = any(self.type(ln) in COST_TYPES | INCOME_TYPES for ln in lines)
        return liability if categorised or len(liability) > 1 else []

    def move(self, entry, line) -> list[Part]:
        """``line`` takes a debt off its account; return what the debt was for."""
        wanted = abs(_net(line))
        debit = _net(line) > 0
        parts: list[Part] = []
        applied = self.targets(entry)
        for item in self.matches(self.key(line), debit):
            fraction = applied.get(item.entry["id"])
            if fraction:
                amount = min(round(abs(item.total) * fraction), item.left, wanted)
                self.release(item, amount, fraction)
                wanted -= amount
                parts.extend(item.take(amount))
        for item in self.matches(self.key(line), debit):
            amount = min(self.free(item), wanted)
            wanted -= amount
            parts.extend(item.take(amount))
        if wanted:  # more was moved than is on record
            unknown = debit and self.subtype(line) in WARN_SUBTYPES
            value = Fraction(wanted if debit else -wanted)
            parts.append(Part(line, entry, value, unknown))
        return parts

    def owed_entry(self, entry, owed):
        content = [ln for ln in entry["lines"] if ln not in owed]
        content_net = sum(_net(ln) for ln in content)
        if content_net:
            new = [ln for ln in owed if _net(ln) * content_net < 0]
        else:  # one debt turned into another
            new = [ln for ln in owed if not self.matches(self.key(ln), _net(ln) > 0)]
            if not content and len(new) == len(owed):
                # Nothing on record: the debited side is still what moved.
                new = [ln for ln in owed if _net(ln) < 0]
        parts = [Part(ln, entry, Fraction(_net(ln))) for ln in content]
        for line in owed:
            if line not in new:
                parts.extend(self.move(entry, line))
        total = sum(abs(_net(ln)) for ln in new)
        for line in new:
            if _net(line):
                share = Fraction(abs(_net(line)), total)
                shared = [replace(p, value=p.value * share) for p in parts]
                self.open(Item(entry, self.key(line), _net(line), shared))

    def read(self, entry):
        lines = entry["lines"]
        money = [ln for ln in lines if self.subtype(ln) in MONEY_SUBTYPES]
        if money:
            self.money_entry(entry, money, [ln for ln in lines if ln not in money])
            return
        owed = self.owed_lines(lines)
        if owed:
            self.owed_entry(entry, owed)
        elif all(self.type(ln) in RESORT_TYPES for ln in lines):
            for line in lines:
                self.add_line(
                    entry, line, _net(line), None, self.vendor_of(line, entry)
                )

    def close(self) -> int:
        """Show money that matched nothing; return how much of it to warn of."""
        for payment in self.waiting:
            if not payment.left:
                continue
            line, entry = payment.line, payment.entry
            sign = 1 if _net(line) > 0 else -1
            # Paid ahead of any document: shown, not counted.
            self.add(
                entry,
                line,
                LedgerTransaction.KIND_OTHER,
                sign * payment.left,
                payment.paid_from,
                self.vendor_of(line, entry),
            )
            if sign > 0 and self.subtype(line) in WARN_SUBTYPES:
                self.unfollowed.add((entry["id"], line["id"]))
        return len(self.unfollowed)


def transaction_rows(
    entries: list[dict], accounts: dict, vendor_ids: set, applied: dict | None = None
) -> tuple[list[dict], int]:
    """Rows for ``entries`` (posted, not voided), and the number of payments
    into an owed account that nothing explains.

    ``applied`` maps a payment's or receipt's entry id to the (document entry
    id, fraction of that document) pairs LineLedger recorded.
    """
    book = _Book(accounts, vendor_ids, applied or {})

    def order(entry):
        # On one day, what is owed is read before what pays it.
        has_money = any(book.subtype(ln) in MONEY_SUBTYPES for ln in entry["lines"])
        return (entry["entry_date"], has_money, entry["id"])

    for entry in sorted(entries, key=order):
        if entry["lines"]:
            book.read(entry)
    unfollowed = book.close()
    return [r for r in book.rows.values() if r["amount_cents"]], unfollowed
