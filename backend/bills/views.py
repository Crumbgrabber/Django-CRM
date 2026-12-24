"""Bills: the org's read-only view of its books. Admins only."""

import re

from django.db.models import Q, Sum
from django.db.models.functions import Coalesce, TruncMonth
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from bills import sync
from bills.models import (
    LedgerAccount,
    LedgerSync,
    LedgerTransaction,
    LedgerVendor,
)
from bills.serializers import (
    BillsErrorSerializer,
    BillsSummarySerializer,
    LedgerTransactionPageSerializer,
    LedgerTransactionSerializer,
    LedgerVendorPageSerializer,
    LedgerVendorSerializer,
)
from common.pagination import CappedLimitOffsetPagination
from common.permissions import HasOrgContext, IsOrgAdmin
from common.validators import choice_list_param, uuid_param

_MONTH = re.compile(r"(20\d\d)-(0[1-9]|1[0-2])")
_PERMISSIONS = (IsAuthenticated, HasOrgContext, IsOrgAdmin)


def _month_param(params):
    value = params.get("month", "").strip()
    if not value:
        return None
    match = _MONTH.fullmatch(value)
    if not match:
        raise ValidationError({"month": ["Use YYYY-MM."]})
    return int(match[1]), int(match[2])


def _named_totals(rows, key: str, fallback: str) -> list[dict]:
    totals = (
        rows.values(key, f"{key}__name")
        .annotate(amount=Sum("amount_cents"))
        .order_by("-amount", f"{key}__name")
    )
    return [
        {
            "id": row[key],
            "name": row[f"{key}__name"] or fallback,
            "amount_cents": row["amount"],
        }
        for row in totals
    ]


def _summary(org, month) -> dict:
    state = LedgerSync.objects.filter(org=org).first()
    transactions = LedgerTransaction.objects.filter(org=org)
    months = [
        f"{day:%Y-%m}"
        for day in transactions.annotate(month=TruncMonth("date"))
        .values_list("month", flat=True)
        .order_by("-month")
        .distinct()
    ]
    if month:
        chosen = f"{month[0]:04d}-{month[1]:02d}"
    else:
        today = timezone.localdate()
        chosen = months[0] if months else f"{today:%Y-%m}"
    year, number = (int(part) for part in chosen.split("-"))
    in_month = transactions.filter(date__year=year, date__month=number).order_by()

    def total(kind):
        return in_month.filter(kind=kind).aggregate(
            total=Coalesce(Sum("amount_cents"), 0)
        )["total"]

    money_in = total(LedgerTransaction.KIND_INCOME)
    costs = total(LedgerTransaction.KIND_COST)
    cost_rows = in_month.filter(kind=LedgerTransaction.KIND_COST)
    accounts = LedgerAccount.objects.filter(org=org)
    return {
        "connected": sync.is_connected(org),
        "last_success_at": state and state.last_success_at,
        "last_error": state.last_error if state else "",
        "hidden_entries": state.hidden_entries if state else 0,
        "unfollowed_payments": state.unfollowed_payments if state else 0,
        "month": chosen,
        "months": months,
        "accounts": accounts.filter(
            subtype__in=("bank", "credit_card"), is_active=True
        ),
        "categories": accounts.filter(categorised__isnull=False).distinct(),
        "in_cents": money_in,
        "cost_cents": costs,
        "left_cents": money_in - costs,
        "moved_cents": total(LedgerTransaction.KIND_MOVED),
        "by_vendor": _named_totals(cost_rows, "vendor", "No vendor"),
        "by_category": _named_totals(cost_rows, "category", "Not sorted yet"),
    }


class SummaryView(APIView):
    permission_classes = _PERMISSIONS

    @extend_schema(
        parameters=[OpenApiParameter("month", str)],
        responses=BillsSummarySerializer,
    )
    def get(self, request):
        org = request.profile.org
        data = _summary(org, _month_param(request.query_params))
        return Response(BillsSummarySerializer(data).data)


class TransactionListView(APIView):
    permission_classes = _PERMISSIONS

    @extend_schema(
        parameters=[
            OpenApiParameter("month", str),
            OpenApiParameter("kind", str),
            OpenApiParameter("account", str),
            OpenApiParameter("category", str),
            OpenApiParameter("vendor", str),
            OpenApiParameter("search", str),
            OpenApiParameter("limit", int),
            OpenApiParameter("offset", int),
        ],
        responses=LedgerTransactionPageSerializer,
    )
    def get(self, request):
        params = request.query_params
        rows = LedgerTransaction.objects.filter(org=request.profile.org)
        month = _month_param(params)
        if month:
            rows = rows.filter(date__year=month[0], date__month=month[1])
        kinds = choice_list_param(params, "kind", dict(LedgerTransaction.KINDS))
        if kinds:
            rows = rows.filter(kind__in=kinds)
        account = uuid_param(params, "account")
        if account:
            rows = rows.filter(Q(account_id=account) | Q(category_id=account))
        category = uuid_param(params, "category")
        if category:
            rows = rows.filter(category_id=category)
        vendor = uuid_param(params, "vendor")
        if vendor:
            rows = rows.filter(vendor_id=vendor)
        search = params.get("search", "").replace("\x00", "").strip()
        if search:
            rows = rows.filter(
                Q(description__icontains=search) | Q(vendor__name__icontains=search)
            )
        paginator = CappedLimitOffsetPagination()
        page = paginator.paginate_queryset(
            rows.select_related("account", "category", "vendor"), request, view=self
        )
        return paginator.get_paginated_response(
            LedgerTransactionSerializer(page, many=True).data
        )


class VendorListView(APIView):
    permission_classes = _PERMISSIONS

    @extend_schema(
        parameters=[
            OpenApiParameter("limit", int),
            OpenApiParameter("offset", int),
        ],
        responses=LedgerVendorPageSerializer,
    )
    def get(self, request):
        rows = (
            LedgerVendor.objects.filter(org=request.profile.org)
            .annotate(
                paid_cents=Coalesce(
                    Sum(
                        "transactions__amount_cents",
                        filter=Q(transactions__kind=LedgerTransaction.KIND_COST),
                    ),
                    0,
                )
            )
            .order_by("name", "id")
        )
        paginator = CappedLimitOffsetPagination()
        page = paginator.paginate_queryset(rows, request, view=self)
        return paginator.get_paginated_response(
            LedgerVendorSerializer(page, many=True).data
        )


class RefreshView(APIView):
    permission_classes = _PERMISSIONS

    @extend_schema(
        request=None,
        responses={
            200: BillsSummarySerializer,
            400: BillsErrorSerializer,
            502: BillsErrorSerializer,
        },
    )
    def post(self, request):
        org = request.profile.org
        if not sync.is_connected(org):
            return Response(
                {"error": "LineLedger is not connected for this organization."},
                status=400,
            )
        try:
            sync.refresh(org)
        except sync.SyncError as exc:
            return Response({"error": str(exc)}, status=502)
        return Response(BillsSummarySerializer(_summary(org, None)).data)
