"""Refresh an org's copy of the books from LineLedger's read-only REST API.

Everything is fetched and parsed before the first write, then swapped in under
one transaction, so a failed Refresh keeps the last good copy.
"""

import logging
import re
from datetime import date

import requests
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from bills.models import LedgerAccount, LedgerSync, LedgerTransaction, LedgerVendor

logger = logging.getLogger(__name__)

PAGE_SIZE = 100
MAX_PAGES = 500
TIMEOUT_SECONDS = 20
MONEY_SUBTYPES = frozenset({"bank", "credit_card", "undeposited_funds"})
COST_TYPES = frozenset({"expense"})
INCOME_TYPES = frozenset({"income"})

# Account and card numbers are not imported: any run of four or more digits.
_LONG_NUMBER = re.compile(r"\d{4,}")


# The books' holding category, shown to the reader as what it means.
RENAMED_ACCOUNTS = {"ask my accountant": "Not sorted yet"}


class SyncError(Exception):
    """A failed Refresh. The message is shown to the admin who pressed it."""


def is_connected(org) -> bool:
    """Whether the server's LineLedger key feeds this org. One key is one
    company's books, so exactly one org may read them."""
    return bool(
        settings.LINELEDGER_API_URL
        and settings.LINELEDGER_API_KEY
        and settings.LINELEDGER_ORG_ID
        and str(org.id) == settings.LINELEDGER_ORG_ID.strip().lower()
    )


def _mask(text) -> str:
    return _LONG_NUMBER.sub("****", str(text or "")).strip()


def _account_name(name) -> str:
    name = _mask(name).rstrip("* ")[:255]
    return RENAMED_ACCOUNTS.get(name.lower(), name)


def _fetch_all(session, resource: str) -> list[dict]:
    url = f"{settings.LINELEDGER_API_URL.rstrip('/')}/api/v1/{resource}"
    rows: list[dict] = []
    for page in range(1, MAX_PAGES + 1):
        try:
            response = session.get(
                url,
                params={
                    "page": page,
                    "per_page": PAGE_SIZE,
                    "sort": "id",
                    "direction": "asc",
                },
                timeout=TIMEOUT_SECONDS,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise SyncError("Could not reach LineLedger.") from exc
        if response.status_code == 401:
            raise SyncError("LineLedger refused the API key.")
        if response.status_code == 403:
            raise SyncError(f"The API key may not read {resource} in LineLedger.")
        if response.status_code == 429:
            raise SyncError("LineLedger is rate limiting. Try again in a minute.")
        if response.status_code != 200:
            raise SyncError(f"LineLedger answered {response.status_code}.")
        body = response.json()
        rows.extend(body["data"])
        meta = body["meta"]
        if page >= meta["last_page"]:
            # A count that moved while paging means a row was skipped or repeated.
            if len(rows) != meta["total"] or len({r["id"] for r in rows}) != len(rows):
                raise SyncError("The books changed during the Refresh. Try again.")
            return rows
    raise SyncError("LineLedger returned too many pages.")


def fetch_books() -> dict:
    with requests.Session() as session:
        session.headers.update(
            {
                "Authorization": f"Bearer {settings.LINELEDGER_API_KEY}",
                "Accept": "application/json",
            }
        )
        return {
            "accounts": _fetch_all(session, "accounts"),
            "vendors": _fetch_all(session, "vendors"),
            "entries": _fetch_all(session, "journal-entries"),
        }


def _live_entries(entries: list[dict]) -> list[dict]:
    """Posted entries, leaving out voided ones and the reversals that voided
    them. A reversing entry whose original still stands does count."""
    voided = {e["id"] for e in entries if e["voided_at"] or e["status"] == "void"}
    return [
        e
        for e in entries
        if e["is_posted"]
        and e["id"] not in voided
        and e["reverses_entry_id"] not in voided
    ]


def transaction_rows(entry: dict, accounts: dict, vendor_ids: set) -> list[dict]:
    """The rows one journal entry contributes, keyed by external ids."""
    lines = entry["lines"]
    if not lines:
        return []
    money = [ln for ln in lines if accounts[ln["account_id"]][1] in MONEY_SUBTYPES]
    others = [ln for ln in lines if ln not in money]
    entry_vendor = next(
        (ln["contact_id"] for ln in lines if ln["contact_id"] in vendor_ids), None
    )

    def row(line, kind, amount, account_id):
        vendor = line["contact_id"]
        return {
            "entry_id": entry["id"],
            "line_id": line["id"],
            "date": date.fromisoformat(entry["entry_date"]),
            "description": _mask(line["memo"] or entry["memo"])[:500],
            "kind": kind,
            "amount_cents": amount,
            "account": account_id,
            "category": line["account_id"],
            "vendor": vendor if vendor in vendor_ids else entry_vendor,
        }

    if not others:
        source = next((ln for ln in money if ln["credit_cents"]), None)
        return [
            row(
                line,
                LedgerTransaction.KIND_MOVED,
                line["debit_cents"],
                source and source["account_id"],
            )
            for line in money
            if line["debit_cents"]
        ]

    paid_from = money[0]["account_id"] if money else None
    rows = []
    for line in others:
        account_type = accounts[line["account_id"]][0]
        debit = line["debit_cents"] - line["credit_cents"]
        if account_type in COST_TYPES:
            rows.append(row(line, LedgerTransaction.KIND_COST, debit, paid_from))
        elif account_type in INCOME_TYPES:
            rows.append(row(line, LedgerTransaction.KIND_INCOME, -debit, paid_from))
        else:
            rows.append(row(line, LedgerTransaction.KIND_OTHER, debit, paid_from))
    return rows


def _upsert(model, org, incoming: dict[int, dict]) -> dict:
    """Make the org's rows match ``incoming`` (external id to fields), keeping
    the ids of rows that stay."""
    existing = {row.external_id: row for row in model.objects.filter(org=org)}
    saved = {}
    for external_id, fields in incoming.items():
        row = existing.get(external_id) or model(org=org, external_id=external_id)
        for name, value in fields.items():
            setattr(row, name, value)
        row.save()
        saved[external_id] = row
    model.objects.filter(org=org).exclude(external_id__in=incoming.keys()).delete()
    return saved


def _parse(books: dict):
    accounts = {
        a["id"]: {
            "name": _account_name(a["name"]),
            "type": a["type"],
            "subtype": a["subtype"],
            "currency": a["currency_code"] or "",
            "balance_cents": a["balance_cents"],
            "is_active": a["is_active"],
        }
        for a in books["accounts"]
    }
    if not accounts:
        raise SyncError("LineLedger returned no accounts.")
    vendors = {
        v["id"]: {
            "name": (v["display_name"] or v["company_name"] or "Unnamed vendor")[:255],
            "email": (v["email"] or "")[:254],
            "phone": (v["phone"] or "")[:64],
        }
        for v in books["vendors"]
    }
    kinds = {key: (a["type"], a["subtype"]) for key, a in accounts.items()}
    rows = [
        row
        for entry in _live_entries(books["entries"])
        for row in transaction_rows(entry, kinds, set(vendors))
    ]
    return accounts, vendors, rows


def _store(org, accounts: dict, vendors: dict, rows: list[dict]) -> None:
    with transaction.atomic():
        state = LedgerSync.objects.select_for_update().get(org=org)
        LedgerTransaction.objects.filter(org=org).delete()
        account_rows = _upsert(LedgerAccount, org, accounts)
        vendor_rows = _upsert(LedgerVendor, org, vendors)
        LedgerTransaction.objects.bulk_create(
            LedgerTransaction(
                org=org,
                **{
                    **row,
                    "account": account_rows.get(row["account"]),
                    "category": account_rows[row["category"]],
                    "vendor": vendor_rows.get(row["vendor"]),
                },
            )
            for row in rows
        )
        state.last_success_at = state.last_attempt_at
        state.last_error = ""
        state.save()


def refresh(org) -> None:
    """Replace ``org``'s copy. Raises ``SyncError`` and records it on failure."""
    if not is_connected(org):
        raise SyncError("LineLedger is not connected for this organization.")
    state, _ = LedgerSync.objects.get_or_create(org=org)
    state.last_attempt_at = timezone.now()
    state.save(update_fields=["last_attempt_at", "updated_at"])
    try:
        _store(org, *_parse(fetch_books()))
    except SyncError as exc:
        LedgerSync.objects.filter(org=org).update(last_error=str(exc)[:255])
        raise
    except (KeyError, TypeError, ValueError) as exc:
        # Type name only: the message could quote a line from the books.
        logger.error("LineLedger refresh failed: %s", type(exc).__name__)
        message = "LineLedger sent something unexpected."
        LedgerSync.objects.filter(org=org).update(last_error=message)
        raise SyncError(message) from None
