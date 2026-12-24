from django.urls import path

from bills.views import (
    RefreshView,
    SummaryView,
    TransactionListView,
    VendorListView,
)

app_name = "api_bills"
urlpatterns = [
    path("summary/", SummaryView.as_view()),
    path("transactions/", TransactionListView.as_view()),
    path("vendors/", VendorListView.as_view()),
    path("refresh/", RefreshView.as_view()),
]
