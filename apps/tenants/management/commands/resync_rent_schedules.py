from django.core.management.base import BaseCommand
from django.db import transaction

from apps.tenants.billing import sync_rent_schedule
from apps.tenants.models import Tenant


class Command(BaseCommand):
    help = (
        "Rebuilds the rent invoice schedule of every ACTIVE tenant with the current billing rules "
        "(monthly rent due on the 5th of the same month). Run once after deploying the change. "
        "Invoices that already have a payment recorded are never touched; only fully unpaid rent "
        "invoices are regenerated."
    )

    def handle(self, *args, **opts):
        tenants = Tenant.objects.filter(status=Tenant.Status.ACTIVE).select_related("room")
        count = 0
        for tenant in tenants:
            with transaction.atomic():
                sync_rent_schedule(tenant)
            count += 1
        self.stdout.write(self.style.SUCCESS(f"Re-synced rent schedules for {count} active tenant(s)."))
