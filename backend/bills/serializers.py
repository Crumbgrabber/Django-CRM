"""Response shapes. Everything here is read-only; amounts are integer cents."""

from rest_framework import serializers

from bills.models import LedgerAccount, LedgerTransaction, LedgerVendor


class LedgerAccountSerializer(serializers.ModelSerializer):
    class Meta:
        model = LedgerAccount
        fields = ("id", "name", "type", "subtype", "currency", "balance_cents")
        read_only_fields = fields


class LedgerNamedAmountSerializer(serializers.Serializer):
    id = serializers.UUIDField(allow_null=True)
    name = serializers.CharField()
    amount_cents = serializers.IntegerField()


class BillsSummarySerializer(serializers.Serializer):
    connected = serializers.BooleanField()
    last_success_at = serializers.DateTimeField(allow_null=True)
    last_error = serializers.CharField(allow_blank=True)
    hidden_entries = serializers.IntegerField()
    unfollowed_payments = serializers.IntegerField()
    month = serializers.CharField()
    months = serializers.ListField(child=serializers.CharField())
    accounts = LedgerAccountSerializer(many=True)
    categories = LedgerAccountSerializer(many=True)
    in_cents = serializers.IntegerField()
    cost_cents = serializers.IntegerField()
    left_cents = serializers.IntegerField()
    moved_cents = serializers.IntegerField()
    by_vendor = LedgerNamedAmountSerializer(many=True)
    by_category = LedgerNamedAmountSerializer(many=True)


class LedgerTransactionSerializer(serializers.ModelSerializer):
    account_name = serializers.CharField(
        source="account.name", allow_null=True, read_only=True, default=None
    )
    category_name = serializers.CharField(source="category.name", read_only=True)
    vendor_name = serializers.CharField(
        source="vendor.name", allow_null=True, read_only=True, default=None
    )

    class Meta:
        model = LedgerTransaction
        fields = (
            "id",
            "date",
            "description",
            "kind",
            "amount_cents",
            "account_name",
            "category_name",
            "vendor_name",
        )
        read_only_fields = fields


class LedgerVendorSerializer(serializers.ModelSerializer):
    paid_cents = serializers.IntegerField(read_only=True)

    class Meta:
        model = LedgerVendor
        fields = ("id", "name", "email", "phone", "paid_cents")
        read_only_fields = fields


class LedgerPageSerializer(serializers.Serializer):
    """Schema only: the list envelope."""

    count = serializers.IntegerField()
    next = serializers.URLField(allow_null=True)
    previous = serializers.URLField(allow_null=True)


class LedgerTransactionPageSerializer(LedgerPageSerializer):
    results = LedgerTransactionSerializer(many=True)


class LedgerVendorPageSerializer(LedgerPageSerializer):
    results = LedgerVendorSerializer(many=True)


class BillsErrorSerializer(serializers.Serializer):
    error = serializers.CharField()
