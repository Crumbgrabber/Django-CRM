# Bills

Bills shows one company's books from LineLedger next to your sales and
projects. LineLedger is the source of truth, vendors included. The copy here is read-only: add or
correct things in LineLedger, then press **Refresh**.

Only organization admins can open the page or call its API.

## Setup

1. In LineLedger, make an API key with the accounting and purchases **read** scopes only. A key with
   no scope ticked can also write, so do not leave them empty.
2. Set `LINELEDGER_API_URL`, `LINELEDGER_API_KEY` and `LINELEDGER_ORG_ID` on the backend
   ([environment variables](../reference/environment-variables.md#bills-lineledger)).
3. Open **Bills** and press **Refresh**.

## What is imported

Accounts and balances, categories, posted journal entries and vendors. Runs of four or more digits
in account names and descriptions are masked. Invoices, customers, tax and payroll are not imported.

A Refresh either replaces the whole copy or changes nothing. Voided entries, and the entries that
reversed them, are left out.

## Counting rules

| What happened | Counted as |
|---|---|
| A line in an income account | Money in |
| A line in an expense account | Cost |
| Money between bank and card accounts only, such as a card payment or a transfer | Moved, never a cost |
| Anything else, such as an owner's draw | Other, never a cost |

A purchase entered on a credit card is a cost. Paying the card off is not.

## API

| Method and path | Returns |
|---|---|
| `GET /api/bills/summary/?month=YYYY-MM` | Balances, month totals, costs by vendor and category |
| `GET /api/bills/transactions/` | Paginated lines; filters `month`, `kind`, `account`, `category`, `vendor`, `search` |
| `GET /api/bills/vendors/` | Paginated vendors with the total paid |
| `POST /api/bills/refresh/` | Replaces the copy, then returns the summary; `502` with `error` if it failed |

Amounts are integer cents.

## Upgrading from the old Vendors and Bills

Version 2.0.0 removes the `/api/vendors/` routes and pages. Their rows stay in the database until you
export and delete them by hand:

```bash
python manage.py retire_vendors --out /path/outside/backups/old-vendors.json
python manage.py retire_vendors --out /path/outside/backups/old-vendors-2.json --delete
```
