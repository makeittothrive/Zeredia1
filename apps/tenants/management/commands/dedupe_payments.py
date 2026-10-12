from collections import defaultdict

from django.core.management.base import BaseCommand
from django.db import transaction

from apps.receivables.models import Payment


class Command(BaseCommand):
    help = (
        "Finds duplicate Rent/Advance invoices (same tenant + type + due date) and removes the "
        "extra UNPAID copies. Dry run by default - pass --apply to actually delete. "
        "An invoice with a payment transaction or a bad debt on it is never deleted; if more than "
        "one copy has money on it, the group is reported and left for manual review."
    )

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Delete the extra unpaid copies.")

    def handle(self, *args, **opts):
        apply = opts["apply"]
        groups = defaultdict(list)
        qs = (
            Payment.objects.filter(type__in=[Payment.Type.RENT, Payment.Type.ADVANCE])
            .select_related("tenant")
            .prefetch_related("transactions", "bad_debts")
            .order_by("created_at", "id")
        )
        for p in qs:
            groups[(p.tenant_id, p.type, p.due_date)].append(p)

        found = removed = manual = 0
        for (tenant_id, ptype, due), items in groups.items():
            if len(items) < 2:
                continue
            found += 1
            has_money = [p for p in items if p.transactions.all() or p.bad_debts.all()]
            if len(has_money) > 1:
                manual += 1
                self.stdout.write(self.style.WARNING(
                    f"MANUAL REVIEW: {items[0].tenant.full_name} {ptype} due {due}: "
                    f"{len(has_money)} copies already have payments/bad debt on them - not touched."
                ))
                continue
            keep = has_money[0] if has_money else items[0]
            extras = [p for p in items if p.pk != keep.pk and p not in has_money]
            self.stdout.write(
                f"{items[0].tenant.full_name}: {ptype} due {due} x{len(items)} "
                f"-> keep #{keep.pk}, remove {[p.pk for p in extras]}"
            )
            if apply and extras:
                with transaction.atomic():
                    Payment.objects.filter(pk__in=[p.pk for p in extras]).delete()
                removed += len(extras)

        self.stdout.write(self.style.SUCCESS(
            f"{found} duplicated invoice group(s) found, {manual} need manual review. "
            + ("" if apply else "Dry run - re-run with --apply to delete the extras.")
        ))
        if apply:
            self.stdout.write(self.style.SUCCESS(f"Removed {removed} extra invoice(s)."))
