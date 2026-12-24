# Bills

Bills shows one company's books from LineLedger next to your sales and
projects. LineLedger is the source of truth, vendors included. The copy here is read-only: add or
correct things in LineLedger, then press **Refresh**.

Only organization admins can open the page or call its API.

## Setup

1. In LineLedger, make an API key with the accounting, purchases and sales **read** scopes only. A key with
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

Money counts when it moves. An unpaid bill, an unpaid invoice and depreciation count nothing.

| What happened | Counted as |
|---|---|
| Money received in an income category | Money in |
| Money paid in an expense category | Cost |
| A bill paid, or an invoice payment received | Cost or money in, under the document's categories, on the payment date |
| Money between bank and card accounts only, such as a card payment or a transfer | Moved, never a cost |
| Anything else, such as an owner's draw, sales tax or a prepayment with no bill yet | Other, never a cost |
| A journal that only re-sorts income, expense or equity categories | Moves the amount between them |

A purchase entered on a credit card is a cost. Paying the card off is not.

Anything owed (a payable, net pay clearing, a payroll deduction, a reimbursement) keeps the categories
it was for, and they count when it is paid, also after it was moved to another liability account. A
credit cancels only what is still unpaid on its date; a refund counts when the money goes back. A
cost moved to another category before it is paid shows the old category on the payment date, with
the move itself listed on its own date.

A bill payment or customer receipt follows the bill or invoice LineLedger applied it to. A payment
entered as a plain journal is matched to an open amount on the same account and contact: the same
amount first, then the oldest. That can pick a different document from the one you meant, which
changes the categories and can change the totals.

Not followed, so the cost does not appear:

- Money paid into an asset account first, such as a prepayment or stock, and expensed later.
- A bill settled against an equity account, such as one the owner paid and did not take back.
- Money received into a liability account, such as a deposit or retainer, and recorded as income
  later: the income does not appear.
- A payment of something owed with nothing recorded behind it, such as a balance from before the
  books start. The page says how many there are, except sales tax and loans; they show as Other.

A Refresh waits when LineLedger's limit of 60 requests a minute is reached, for up to three minutes.
If payroll entries are hidden from the key's creator, the page says how many are missing from Costs.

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
export and delete them by hand.

The export is written inside the backend container, which is replaced on the next deploy. Copy it to
the server and check it **before** you delete anything. Run these on the live server, from
`/srv/yada-live`, one block at a time.

Export and copy out. `/srv/yada-retired` is outside `/srv/backups`, which rotates; if `install`
fails, create the folder as root first.

```bash
dc="docker compose -p yada-live --env-file .env.live -f deploy/docker-compose.prod.yml"
keep=/srv/yada-retired
install -d -m 700 $keep &&
$dc exec backend python manage.py retire_vendors --out /tmp/old-vendors.json &&
$dc cp backend:/tmp/old-vendors.json $keep/old-vendors.json &&
chmod 600 $keep/old-vendors.json &&
python3 -c 'import json,sys; [print(o["org"]["id"], len(o["vendors"]), "vendors", len(o["bills"]), "bills") for o in json.load(open(sys.argv[1]))]' $keep/old-vendors.json
```

**Stop here** unless every line succeeded and the counts match what the export printed. Only then
delete, and copy out the file written at the moment of deletion too:

```bash
$dc exec backend python manage.py retire_vendors --out /tmp/old-vendors-deleted.json --delete &&
$dc cp backend:/tmp/old-vendors-deleted.json $keep/old-vendors-deleted.json &&
chmod 600 $keep/old-vendors-deleted.json
```
