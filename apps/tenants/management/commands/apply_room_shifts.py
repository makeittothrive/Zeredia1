from django.core.management.base import BaseCommand

from apps.tenants.shifts import apply_due_shifts


class Command(BaseCommand):
    help = (
        "Applies every scheduled tenant room shift whose date has arrived. Shifts are also applied "
        "lazily whenever tenants/rooms are read, so this is only a safety net - run it daily from cron."
    )

    def handle(self, *args, **opts):
        n = apply_due_shifts()
        self.stdout.write(self.style.SUCCESS(f"Applied {n} room shift(s)."))
