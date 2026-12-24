"""A read-only copy of the books in LineLedger, replaced on each Refresh."""

from django.db import models

from common.base import BaseOrgModel


class LedgerSync(BaseOrgModel):
    """When the org's copy was last refreshed, and why the last try failed."""

    last_success_at = models.DateTimeField(blank=True, null=True)
    last_attempt_at = models.DateTimeField(blank=True, null=True)
    last_error = models.CharField(max_length=255, blank=True)
    hidden_entries = models.PositiveIntegerField(default=0)
    unfollowed_payments = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "ledger_sync"
        indexes = [models.Index(fields=["org", "-created_at"])]
        constraints = [
            models.UniqueConstraint(fields=["org"], name="unique_ledger_sync_per_org")
        ]


class LedgerAccount(BaseOrgModel):
    external_id = models.BigIntegerField()
    name = models.CharField(max_length=255)
    type = models.CharField(max_length=20)
    subtype = models.CharField(max_length=40)
    currency = models.CharField(max_length=3, blank=True)
    balance_cents = models.BigIntegerField(blank=True, null=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "ledger_account"
        indexes = [models.Index(fields=["org", "-created_at"])]
        ordering = ("name",)
        constraints = [
            models.UniqueConstraint(
                fields=["org", "external_id"], name="unique_ledger_account_per_org"
            )
        ]


class LedgerVendor(BaseOrgModel):
    external_id = models.BigIntegerField()
    name = models.CharField(max_length=255)
    email = models.CharField(max_length=254, blank=True)
    phone = models.CharField(max_length=64, blank=True)

    class Meta:
        db_table = "ledger_vendor"
        indexes = [models.Index(fields=["org", "-created_at"])]
        ordering = ("name",)
        constraints = [
            models.UniqueConstraint(
                fields=["org", "external_id"], name="unique_ledger_vendor_per_org"
            )
        ]


class LedgerTransaction(BaseOrgModel):
    """Money that moved: one categorised amount, or one transfer.

    ``entry_id`` is the entry that moved it; for a paid bill or invoice
    ``line_id`` is the document's line.

    ``amount_cents`` is positive for money spent (``cost``), received
    (``income``) or moved (``moved``). For ``other`` it is positive when the
    category account was debited.
    """

    KIND_COST = "cost"
    KIND_INCOME = "income"
    KIND_MOVED = "moved"
    KIND_OTHER = "other"
    KINDS = (
        (KIND_COST, "Cost"),
        (KIND_INCOME, "Money in"),
        (KIND_MOVED, "Moved between accounts"),
        (KIND_OTHER, "Other"),
    )

    entry_id = models.BigIntegerField()
    line_id = models.BigIntegerField()
    date = models.DateField()
    description = models.CharField(max_length=500, blank=True)
    kind = models.CharField(max_length=10, choices=KINDS)
    amount_cents = models.BigIntegerField()
    account = models.ForeignKey(
        LedgerAccount,
        on_delete=models.CASCADE,
        blank=True,
        null=True,
        related_name="paid_from",
    )
    category = models.ForeignKey(
        LedgerAccount, on_delete=models.CASCADE, related_name="categorised"
    )
    vendor = models.ForeignKey(
        LedgerVendor,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="transactions",
    )

    class Meta:
        db_table = "ledger_transaction"
        ordering = ("-date", "-entry_id", "line_id")
        indexes = [
            models.Index(fields=["org", "-created_at"]),
            models.Index(fields=["org", "date"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["org", "entry_id", "line_id"],
                name="unique_ledger_entry_line_per_org",
            )
        ]
