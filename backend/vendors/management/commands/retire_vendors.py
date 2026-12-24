"""Export the old Vendors and vendor Bills, then optionally delete them.

Bills now come from LineLedger (the ``bills`` app). The old tables stay until
someone runs this by hand, so no deploy can delete data before it is exported.

    python manage.py retire_vendors --out /some/safe/place/old-vendors.json
    python manage.py retire_vendors --out /some/safe/place/old-vendors-2.json --delete

``--out`` must not exist yet. Keep it outside the rotating database backups.
With ``--delete``, exactly the rows written to the file are deleted.
"""

import json
import os

from django.core.management.base import BaseCommand, CommandError
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.forms.models import model_to_dict

from common.models import Org
from common.tasks import clear_rls_context, set_rls_context
from vendors.models import Bill, Vendor

RELATIONS = ("assigned_to", "teams", "contacts", "tags")
STAMPS = ("created_at", "updated_at", "created_by_id", "updated_by_id")


def _record(row) -> dict:
    data = model_to_dict(row, exclude=RELATIONS)
    data.update({name: getattr(row, name) for name in ("id", "org_id", *STAMPS)})
    return data


def _vendor_record(vendor) -> dict:
    data = _record(vendor)
    for name in RELATIONS:
        data[name] = [
            {"id": linked.pk, "name": str(linked)}
            for linked in getattr(vendor, name).all()
        ]
    return data


def _export(org) -> dict:
    vendors = Vendor.objects.filter(org=org).order_by("name", "id")
    bills = Bill.objects.filter(org=org).order_by("bill_date", "id")
    return {
        "org": {"id": org.id, "name": org.name},
        "vendors": [_vendor_record(v) for v in vendors.prefetch_related(*RELATIONS)],
        "bills": [_record(b) for b in bills],
    }


def _write(path: str, payload: list) -> None:
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError as exc:
        raise CommandError(f"Could not create {path}: {exc.strerror}") from exc
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, cls=DjangoJSONEncoder, indent=2, default=str)
        handle.flush()
        os.fsync(handle.fileno())


class Command(BaseCommand):
    help = "Export the old vendors and bills to a file; --delete then removes them."

    def add_arguments(self, parser):
        parser.add_argument("--out", required=True, help="New file to write.")
        parser.add_argument(
            "--delete",
            action="store_true",
            help="Delete the exported rows after the file is written.",
        )

    def handle(self, *args, **options):
        try:
            exported = []
            for org in Org.objects.order_by("name", "id"):
                set_rls_context(org.id)
                data = _export(org)
                if data["vendors"] or data["bills"]:
                    exported.append((org, data))
            _write(options["out"], [data for _, data in exported])
            for org, data in exported:
                self.stdout.write(
                    f"Org {org.id}: {len(data['vendors'])} vendor(s), "
                    f"{len(data['bills'])} bill(s) exported"
                )
                if options["delete"]:
                    set_rls_context(org.id)
                    self._delete(org, data)
        finally:
            clear_rls_context()
        self.stdout.write(f"Written to {options['out']}")
        if not options["delete"]:
            self.stdout.write("Nothing deleted.")

    def _delete(self, org, data):
        with transaction.atomic():
            Bill.objects.filter(
                org=org, id__in=[row["id"] for row in data["bills"]]
            ).delete()
            # A bill added since the export protects its vendor and rolls this
            # org back, so nothing unexported is lost.
            Vendor.objects.filter(
                org=org, id__in=[row["id"] for row in data["vendors"]]
            ).delete()
        self.stdout.write(f"Org {org.id}: deleted")
