"""Refresh, counting rules, access and tenant isolation. All data is made up."""

import copy
import json
from unittest.mock import patch

import pytest
import requests
from django.core.management import call_command
from django.db import DatabaseError, connection, transaction

from bills import sync
from bills.models import LedgerAccount, LedgerSync, LedgerTransaction, LedgerVendor
from common.testing import rls_org, rls_policy_gaps
from vendors.models import Bill, Vendor

SUMMARY = "/api/bills/summary/"
TRANSACTIONS = "/api/bills/transactions/"
VENDORS = "/api/bills/vendors/"
REFRESH = "/api/bills/refresh/"

CHECKING, CARD, SAVINGS, SALES, HOSTING, DRAWS, UNSORTED = range(1, 8)


def account(pk, name, type_, subtype, balance=None):
    return {
        "id": pk,
        "name": name,
        "type": type_,
        "subtype": subtype,
        "currency_code": "USD",
        "balance_cents": balance,
        "is_active": True,
    }


def entry(pk, debit, credit, cents, vendor=None, memo="Made up", **extra):
    lines = [
        {
            "id": pk * 10 + n,
            "account_id": account_id,
            "debit_cents": debit_cents,
            "credit_cents": cents - debit_cents,
            "contact_id": vendor,
            "memo": "",
        }
        for n, (account_id, debit_cents) in enumerate(((debit, cents), (credit, 0)))
    ]
    return {
        "id": pk,
        "entry_date": "2026-11-05",
        "memo": memo,
        "status": "posted",
        "is_posted": True,
        "voided_at": None,
        "reverses_entry_id": None,
        "lines": lines,
        **extra,
    }


BOOKS = {
    "accounts": [
        account(CHECKING, "Checking ****1111", "asset", "bank", 500_000),
        account(CARD, "Card 99998888", "liability", "credit_card", 20_000),
        account(SAVINGS, "Savings", "asset", "bank", 100_000),
        account(SALES, "Sales", "income", "operating_revenue"),
        account(HOSTING, "Hosting", "expense", "operating_expense"),
        account(DRAWS, "Owner draws", "equity", "owner_draw"),
        account(UNSORTED, "Ask My Accountant", "expense", "operating_expense"),
    ],
    "vendors": [],
    "entries": [
        entry(1, CHECKING, SALES, 100_000),
        entry(2, HOSTING, CHECKING, 3_000, memo="Host ref 123456789"),
        entry(3, CARD, CHECKING, 7_000),  # card payment
        entry(4, SAVINGS, CHECKING, 10_000),  # transfer
        entry(5, DRAWS, CHECKING, 4_000),
        entry(6, UNSORTED, CHECKING, 500),
    ],
    "bills": [],
    "bill_payments": [],
    "invoices": [],
    "receipts": [],
}


@pytest.fixture
def connected(settings, org_a):
    settings.LINELEDGER_API_URL = "http://ledger.test"
    settings.LINELEDGER_API_KEY = "made-up-key"
    settings.LINELEDGER_ORG_ID = str(org_a.id)


def press_refresh(client, books=BOOKS):
    with patch("bills.sync.fetch_books", return_value=copy.deepcopy(books)):
        return client.post(REFRESH)


@pytest.mark.django_db
def test_counting_rules(connected, admin_client):
    response = press_refresh(admin_client)
    assert response.status_code == 200, response.data
    data = response.json()
    assert data["in_cents"] == 100_000
    assert data["cost_cents"] == 3_500
    assert data["left_cents"] == 96_500
    assert data["moved_cents"] == 17_000
    assert [row["name"] for row in data["by_vendor"]] == ["No vendor"]
    categories = {row["name"] for row in data["by_category"]}
    assert categories == {"Hosting", "Not sorted yet"}
    text = json.dumps(data) + json.dumps(admin_client.get(TRANSACTIONS).json())
    assert "123456789" not in text and "99998888" not in text


@pytest.mark.django_db
def test_refreshing_twice_adds_nothing(connected, admin_client, org_a):
    press_refresh(admin_client)
    ids = set(LedgerAccount.objects.values_list("id", flat=True))
    press_refresh(admin_client)
    assert LedgerTransaction.objects.count() == 6
    assert set(LedgerAccount.objects.values_list("id", flat=True)) == ids


@pytest.mark.django_db
def test_voided_reversed_and_changed_entries(connected, admin_client):
    press_refresh(admin_client)
    books = copy.deepcopy(BOOKS)
    books["entries"][1] = entry(2, HOSTING, CHECKING, 3_000, voided_at="2026-11-06")
    books["entries"].append(entry(7, CHECKING, HOSTING, 3_000, reverses_entry_id=2))
    books["entries"][5] = entry(6, HOSTING, CHECKING, 900)
    data = press_refresh(admin_client, books).json()
    assert data["cost_cents"] == 900
    assert data["in_cents"] == 100_000


@pytest.mark.django_db
def test_vendors_arrive_from_the_books(connected, admin_client):
    books = copy.deepcopy(BOOKS)
    blank = {"company_name": None, "email": None, "phone": None}
    books["vendors"] = [
        {**blank, "id": 41, "display_name": "Made Up Host"},
        {**blank, "id": 42, "display_name": "Never Paid"},
    ]
    books["entries"][1] = entry(2, HOSTING, CHECKING, 3_000, vendor=41)
    data = press_refresh(admin_client, books).json()
    assert {r["name"]: r["amount_cents"] for r in data["by_vendor"]} == {
        "Made Up Host": 3_000,
        "No vendor": 500,
    }
    vendors = admin_client.get(VENDORS).json()["results"]
    assert {v["name"]: v["paid_cents"] for v in vendors} == {
        "Made Up Host": 3_000,
        "Never Paid": 0,
    }


@pytest.mark.django_db
@pytest.mark.parametrize(
    "failure",
    [
        sync.SyncError("Could not reach LineLedger."),
        KeyError("lines"),
        DatabaseError("made up"),
    ],
)
def test_a_failed_refresh_keeps_the_last_copy(connected, admin_client, failure):
    press_refresh(admin_client)
    with patch("bills.sync.fetch_books", side_effect=failure):
        response = admin_client.post(REFRESH)
    assert response.status_code == 502
    data = admin_client.get(SUMMARY).json()
    assert data["cost_cents"] == 3_500
    assert data["last_error"] == response.json()["error"]


@pytest.mark.django_db
@pytest.mark.parametrize("status,words", [(401, "refused"), (403, "may not read")])
def test_refused_key_is_reported(connected, admin_client, status, words):
    answer = requests.Response()
    answer.status_code = status
    with patch("requests.Session.get", return_value=answer):
        response = admin_client.post(REFRESH)
    assert response.status_code == 502
    assert words in response.json()["error"]


PAYABLE, RECEIVABLE, WEAR, WORN, FEES = range(8, 13)
OWED_ACCOUNTS = [
    account(PAYABLE, "Payable", "liability", "accounts_payable"),
    account(RECEIVABLE, "Receivable", "asset", "accounts_receivable"),
    account(WEAR, "Depreciation", "expense", "depreciation"),
    account(WORN, "Accumulated depreciation", "asset", "fixed_asset"),
    account(FEES, "Bank fees", "expense", "operating_expense"),
]


def journal(pk, day, *amounts, vendor=None):
    """``amounts`` are (account, cents): positive debits, negative credits."""
    made = entry(pk, CHECKING, CHECKING, 0, entry_date=day)
    made["lines"] = [
        {
            "id": pk * 10 + n,
            "account_id": account_id,
            "debit_cents": max(cents, 0),
            "credit_cents": max(-cents, 0),
            "contact_id": vendor,
            "memo": "",
        }
        for n, (account_id, cents) in enumerate(amounts)
    ]
    return made


def books_of(*entries, **extra):
    books = {**BOOKS, "accounts": BOOKS["accounts"] + OWED_ACCOUNTS}
    return {**books, "entries": list(entries), **extra}


def totals(client, books, month):
    assert press_refresh(client, books).status_code == 200
    data = client.get(f"{SUMMARY}?month={month}").json()
    return data["in_cents"], data["cost_cents"], data["moved_cents"]


BILL = journal(1, "2026-10-02", (HOSTING, 8_000), (PAYABLE, -8_000))
INVOICE = journal(2, "2026-10-03", (RECEIVABLE, 20_000), (SALES, -20_000))
DEPRECIATION = journal(3, "2026-10-31", (WEAR, 900), (WORN, -900))


@pytest.mark.django_db
def test_unpaid_documents_and_depreciation_count_nothing(connected, admin_client):
    books = books_of(BILL, INVOICE, DEPRECIATION)
    assert totals(admin_client, books, "2026-10") == (0, 0, 0)


@pytest.mark.django_db
def test_payments_count_on_the_payment_date(connected, admin_client):
    books = books_of(
        BILL,
        INVOICE,
        journal(4, "2026-11-04", (PAYABLE, 2_000), (CHECKING, -2_000)),
        journal(5, "2026-11-09", (CHECKING, 20_000), (RECEIVABLE, -20_000)),
        bills=[{"id": 70, "journal_entry_id": 1, "total_cents": 8_000}],
        bill_payments=[
            {
                "journal_entry_id": 4,
                "applications": [{"bill_id": 70, "amount_cents": 2_000}],
            }
        ],
    )
    assert totals(admin_client, books, "2026-10") == (0, 0, 0)
    assert totals(admin_client, books, "2026-11") == (20_000, 2_000, 0)
    names = {
        row["category_name"] for row in admin_client.get(TRANSACTIONS).json()["results"]
    }
    assert names == {"Hosting", "Sales"}


@pytest.mark.django_db
def test_a_transfer_with_a_fee_keeps_both(connected, admin_client):
    books = books_of(
        journal(1, "2026-11-05", (SAVINGS, 10_000), (FEES, 25), (CHECKING, -10_025))
    )
    assert totals(admin_client, books, "2026-11") == (0, 25, 10_000)


def answer(status, body=None, **headers):
    made = requests.Response()
    made.status_code = status
    made._content = json.dumps(body or {}).encode()
    made.headers.update(headers)
    return made


def empty_page():
    return answer(200, {"data": [], "meta": {"last_page": 1, "total": 0}})


def test_a_rate_limit_is_waited_out(settings):
    settings.LINELEDGER_API_URL = "http://ledger.test"
    replies = [answer(429, **{"Retry-After": "7"})] + [empty_page() for _ in range(7)]
    with patch("requests.Session.get", side_effect=replies):
        with patch("bills.sync.time.sleep") as sleep:
            assert sync.fetch_books()["entries"] == []
    sleep.assert_called_once_with(7)


def test_a_long_rate_limit_fails_clearly(settings):
    settings.LINELEDGER_API_URL = "http://ledger.test"
    limited = answer(429, **{"Retry-After": "100"})
    with patch("requests.Session.get", return_value=limited):
        with patch("bills.sync.time.sleep"):
            with pytest.raises(sync.SyncError, match="rate limiting"):
                sync.fetch_books()


@pytest.mark.django_db
def test_hidden_payroll_entries_are_counted(connected, admin_client):
    books = copy.deepcopy(BOOKS)
    books["entries"][0]["lines"] = []
    data = press_refresh(admin_client, books).json()
    assert data["hidden_entries"] == 1


NET_PAY, DEDUCTIONS, REIMBURSE, TAX = range(13, 17)
OWED_ACCOUNTS += [
    account(NET_PAY, "Net pay clearing", "liability", "current_liability"),
    account(DEDUCTIONS, "Deductions payable", "liability", "current_liability"),
    account(REIMBURSE, "Reimbursements payable", "liability", "current_liability"),
    account(TAX, "Sales tax", "liability", "tax_payable"),
]


def paid_bill(day="2026-11-04", pk=4, cents=10_000):
    return journal(pk, day, (PAYABLE, cents), (CHECKING, -cents))


def received(day="2026-11-09", pk=5, cents=10_000):
    return journal(pk, day, (CHECKING, cents), (RECEIVABLE, -cents))


BILL_100 = journal(1, "2026-10-02", (HOSTING, 10_000), (PAYABLE, -10_000))
INVOICE_100 = journal(2, "2026-10-03", (RECEIVABLE, 10_000), (SALES, -10_000))
VENDOR_CREDIT = journal(6, "2026-12-02", (PAYABLE, 10_000), (HOSTING, -10_000))
CREDIT_MEMO = journal(7, "2026-12-03", (SALES, 10_000), (RECEIVABLE, -10_000))
REFUND = journal(8, "2026-12-04", (RECEIVABLE, 10_000), (CHECKING, -10_000))


@pytest.mark.django_db
@pytest.mark.parametrize(
    "entries,november,december",
    [
        # A later credit leaves the money that already moved.
        ((BILL_100, paid_bill(), VENDOR_CREDIT), (0, 10_000, 0), (0, 0, 0)),
        ((INVOICE_100, received(), CREDIT_MEMO), (10_000, 0, 0), (0, 0, 0)),
        (
            (INVOICE_100, received(), CREDIT_MEMO, REFUND),
            (10_000, 0, 0),
            (-10_000, 0, 0),
        ),
        # A credit before payment leaves only the remainder to pay.
        (
            (
                BILL_100,
                journal(3, "2026-10-20", (PAYABLE, 4_000), (HOSTING, -4_000)),
                paid_bill(cents=6_000),
            ),
            (0, 6_000, 0),
            (0, 0, 0),
        ),
    ],
)
def test_credits(connected, admin_client, entries, november, december):
    books = books_of(*entries)
    assert totals(admin_client, books, "2026-11") == november
    assert totals(admin_client, books, "2026-12") == december


@pytest.mark.django_db
def test_wages_count_as_net_pay_and_deductions_are_paid(connected, admin_client):
    books = books_of(
        journal(
            1,
            "2026-10-30",
            (HOSTING, 100_000),
            (NET_PAY, -70_000),
            (DEDUCTIONS, -30_000),
        ),
        journal(2, "2026-11-02", (NET_PAY, 70_000), (CHECKING, -70_000)),
        journal(3, "2026-12-15", (DEDUCTIONS, 30_000), (CHECKING, -30_000)),
    )
    assert totals(admin_client, books, "2026-10") == (0, 0, 0)
    assert totals(admin_client, books, "2026-11") == (0, 70_000, 0)
    assert totals(admin_client, books, "2026-12") == (0, 30_000, 0)


@pytest.mark.django_db
@pytest.mark.parametrize("recorded_as_bill_payment", [False, True])
def test_a_bill_moved_to_reimbursements_counts_when_repaid(
    connected, admin_client, recorded_as_bill_payment
):
    extra = {}
    if recorded_as_bill_payment:
        extra = {
            "bills": [{"id": 70, "journal_entry_id": 1, "total_cents": 10_000}],
            "bill_payments": [
                {
                    "journal_entry_id": 2,
                    "applications": [{"bill_id": 70, "amount_cents": 10_000}],
                }
            ],
        }
    books = books_of(
        BILL_100,
        journal(2, "2026-10-09", (PAYABLE, 10_000), (REIMBURSE, -10_000)),
        journal(3, "2026-11-02", (REIMBURSE, 10_000), (CHECKING, -10_000)),
        **extra,
    )
    assert totals(admin_client, books, "2026-10") == (0, 0, 0)
    assert totals(admin_client, books, "2026-11") == (0, 10_000, 0)


@pytest.mark.django_db
def test_a_part_paid_entry_counts_the_paid_part(connected, admin_client):
    books = books_of(
        journal(
            1,
            "2026-10-05",
            (HOSTING, 10_000),
            (CHECKING, -4_000),
            (PAYABLE, -6_000),
        ),
        paid_bill(cents=6_000),
    )
    assert totals(admin_client, books, "2026-10") == (0, 4_000, 0)
    assert totals(admin_client, books, "2026-11") == (0, 6_000, 0)


@pytest.mark.django_db
def test_a_receipt_follows_its_application(connected, admin_client):
    # Two invoices of one amount: LineLedger says the newer one was paid.
    taxed = journal(
        3, "2026-10-04", (RECEIVABLE, 10_000), (SALES, -9_000), (TAX, -1_000)
    )
    books = books_of(
        INVOICE_100,
        taxed,
        received(),
        invoices=[{"id": 90, "journal_entry_id": 3, "total_cents": 10_000}],
        receipts=[
            {
                "journal_entry_id": 5,
                "applications": [{"invoice_id": 90, "amount_cents": 10_000}],
            }
        ],
    )
    assert totals(admin_client, books, "2026-11") == (9_000, 0, 0)


@pytest.mark.django_db
def test_a_payment_nothing_explains_is_flagged(connected, admin_client):
    books = books_of(
        journal(1, "2026-11-02", (NET_PAY, 500), (CHECKING, -500)),
        journal(2, "2026-11-03", (TAX, 300), (CHECKING, -300)),
    )
    data = press_refresh(admin_client, books).json()
    assert data["unfollowed_payments"] == 1
    assert data["cost_cents"] == 0


@pytest.mark.django_db
def test_an_old_balance_does_not_take_later_wages(connected, admin_client):
    books = books_of(
        journal(1, "2026-10-05", (NET_PAY, 70), (CHECKING, -70)),
        journal(2, "2026-10-31", (HOSTING, 100), (NET_PAY, -100)),
        journal(3, "2026-11-05", (NET_PAY, 100), (CHECKING, -100)),
        journal(4, "2026-11-30", (HOSTING, 200), (NET_PAY, -200)),
        journal(5, "2026-12-05", (NET_PAY, 200), (CHECKING, -200)),
    )
    assert totals(admin_client, books, "2026-10") == (0, 0, 0)
    assert totals(admin_client, books, "2026-11") == (0, 100, 0)
    assert totals(admin_client, books, "2026-12") == (0, 200, 0)
    assert press_refresh(admin_client, books).json()["unfollowed_payments"] == 1


@pytest.mark.django_db
def test_a_voided_receipt_reserves_nothing(connected, admin_client):
    books = books_of(
        INVOICE_100,
        received(),
        invoices=[{"id": 90, "journal_entry_id": 2, "total_cents": 10_000}],
        receipts=[
            {
                "status": "void",
                "journal_entry_id": 99,
                "applications": [{"invoice_id": 90, "amount_cents": 10_000}],
            }
        ],
    )
    assert totals(admin_client, books, "2026-11") == (10_000, 0, 0)


@pytest.mark.django_db
@pytest.mark.parametrize("on_record", [6_000, 0])
def test_a_partly_known_moved_debt_flags_the_rest(connected, admin_client, on_record):
    accrual = (
        [journal(1, "2026-10-02", (HOSTING, on_record), (REIMBURSE, -on_record))]
        if on_record
        else []
    )
    books = books_of(
        *accrual,
        journal(2, "2026-10-09", (REIMBURSE, 10_000), (NET_PAY, -10_000)),
        journal(3, "2026-11-02", (NET_PAY, 10_000), (CHECKING, -10_000)),
    )
    assert totals(admin_client, books, "2026-11") == (0, on_record, 0)
    data = press_refresh(admin_client, books).json()
    assert data["unfollowed_payments"] == 1
    listed = admin_client.get(TRANSACTIONS, {"month": "2026-11"}).json()
    other = [r for r in listed["results"] if r["kind"] == "other"]
    assert sum(r["amount_cents"] for r in other) == 10_000 - on_record


LOAN, TAX_TWO = 31, 32
OWED_ACCOUNTS += [
    account(LOAN, "Loan", "liability", "long_term_liability"),
    account(TAX_TWO, "Second tax account", "liability", "tax_payable"),
]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "opened,source,destination",
    [
        # A loan refinanced, and sales tax moved, then paid.
        ((CHECKING, LOAN), LOAN, REIMBURSE),
        ((CHECKING, TAX), TAX, TAX_TWO),
    ],
)
def test_paying_a_moved_balance_stays_listed(
    connected, admin_client, opened, source, destination
):
    into, owed = opened
    books = books_of(
        journal(1, "2026-10-02", (into, 1_000), (owed, -1_000)),
        journal(2, "2026-10-09", (source, 1_000), (destination, -1_000)),
        journal(3, "2026-11-02", (destination, 1_000), (CHECKING, -1_000)),
    )
    data = press_refresh(admin_client, books).json()
    assert data["unfollowed_payments"] == 0
    listed = admin_client.get(TRANSACTIONS, {"month": "2026-11"}).json()
    assert [(r["kind"], r["amount_cents"]) for r in listed["results"]] == [
        ("other", 1_000)
    ]


@pytest.mark.django_db
def test_members_are_refused(connected, user_client):
    for url in (SUMMARY, TRANSACTIONS, VENDORS):
        assert user_client.get(url).status_code == 403
    assert user_client.post(REFRESH).status_code == 403


@pytest.mark.django_db
def test_another_org_sees_nothing(connected, admin_client, org_b_client):
    press_refresh(admin_client)
    data = org_b_client.get(SUMMARY).json()
    assert data["connected"] is False
    assert data["accounts"] == [] and data["cost_cents"] == 0
    assert org_b_client.get(TRANSACTIONS).json()["count"] == 0
    assert org_b_client.post(REFRESH).status_code == 400


@pytest.mark.django_db
def test_transaction_filters(connected, admin_client):
    press_refresh(admin_client)

    def get(query):
        return admin_client.get(f"{TRANSACTIONS}?{query}").json()["count"]

    assert get("kind=cost") == 2
    assert get("month=2026-10") == 0
    assert get("search=host") == 1
    checking = LedgerAccount.objects.get(external_id=CHECKING)
    assert get(f"account={checking.id}") == 6
    assert admin_client.get(f"{SUMMARY}?month=nope").status_code == 400


@pytest.mark.django_db
def test_retire_vendors_exports_then_deletes(org_a, tmp_path):
    vendor = Vendor.objects.create(org=org_a, name="Old Vendor")
    Bill.objects.create(org=org_a, vendor=vendor, bill_date="2026-01-02")
    first, second = tmp_path / "a.json", tmp_path / "b.json"
    call_command("retire_vendors", out=str(first))
    with rls_org(org_a):
        assert Vendor.objects.count() == 1
    call_command("retire_vendors", out=str(second), delete=True)
    with rls_org(org_a):
        assert Vendor.objects.count() == 0 and Bill.objects.count() == 0
    saved = json.loads(second.read_text())
    assert saved[0]["vendors"][0]["name"] == "Old Vendor"
    assert saved[0]["bills"][0]["bill_date"] == "2026-01-02"


TABLES = ["ledger_sync", "ledger_account", "ledger_vendor", "ledger_transaction"]


@pytest.mark.django_db
@pytest.mark.postgres_only
def test_rls_policies_and_isolation(org_a, org_b):
    if connection.vendor != "postgresql":
        pytest.skip("RLS requires PostgreSQL")
    assert rls_policy_gaps(TABLES) == []
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user"
        )
        if cursor.fetchone()[0]:
            pytest.skip("Requires a role bound by RLS")
    LedgerVendor.objects.create(org=org_a, external_id=1, name="Mine")
    LedgerSync.objects.create(org=org_a)
    with rls_org(org_b):
        LedgerVendor.objects.create(org=org_b, external_id=1, name="Theirs")
        assert [v.name for v in LedgerVendor.objects.all()] == ["Theirs"]
        assert not LedgerSync.objects.exists()
    assert [v.name for v in LedgerVendor.objects.all()] == ["Mine"]
    with pytest.raises(DatabaseError), transaction.atomic():
        LedgerVendor.objects.create(org=org_b, external_id=2, name="Forbidden")
