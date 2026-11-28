"""
Keeps Tenant.rent_synced_through honest.

Read views (dashboard summary, receivables list) skip open-ended tenants whose rent schedule was
already synced for the day. That is only safe if anything that could change the schedule - or that
the old "sync on every read" behaviour used to quietly repair - makes the tenant eligible for a
re-sync again. These receivers do that by clearing the flag (set to NULL) for the affected tenant,
so the next read re-syncs just that tenant.

Covers every save/delete made through the ORM - the API, Django admin, shell scripts - for:
  * the tenant itself (dates, rent, status, ...), its discount periods and room shifts;
  * the tenant's rent invoices (Payment): manual create/edit/delete;
  * money and write-offs against them (PaymentTransaction, BadDebt): e.g. a rejected bank
    payment or bad debt turns a settled invoice back into an unpaid one;
  * the room's rent term (daily / weekly / monthly), which changes how rent is billed.

NOT covered (they bypass signals by design): QuerySet.update(), bulk_create()/bulk_update(), raw SQL
and edits made directly in the database. After such a change run `manage.py resync_rent_schedules`.

Writes done by the sync itself are ignored (see billing.sync_in_progress).
"""
from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver

from apps.receivables.models import BadDebt, Payment, PaymentTransaction
from apps.rooms.models import Room

from .billing import sync_in_progress
from .models import Tenant, TenantDiscountPeriod, TenantRoomShift


def _clear_for_tenant(tenant_id):
    if tenant_id is None:
        return
    # update() on purpose: no signals, no updated_at bump. Only rows that currently hold a value.
    Tenant.objects.filter(pk=tenant_id, rent_synced_through__isnull=False).update(rent_synced_through=None)


def _clear_for_payment(payment_id):
    if payment_id is None:
        return
    Tenant.objects.filter(payments__pk=payment_id, rent_synced_through__isnull=False).update(
        rent_synced_through=None
    )


@receiver([post_save, post_delete], sender=Tenant, dispatch_uid="rent_sync_clear_tenant")
def _tenant_changed(sender, instance, **kwargs):
    if kwargs.get("raw") or sync_in_progress():
        return
    _clear_for_tenant(instance.pk)


@receiver(
    [post_save, post_delete],
    sender=TenantDiscountPeriod,
    dispatch_uid="rent_sync_clear_discount_period",
)
@receiver([post_save, post_delete], sender=TenantRoomShift, dispatch_uid="rent_sync_clear_room_shift")
@receiver([post_save, post_delete], sender=Payment, dispatch_uid="rent_sync_clear_payment")
def _tenant_fk_changed(sender, instance, **kwargs):
    if kwargs.get("raw") or sync_in_progress():
        return
    _clear_for_tenant(instance.tenant_id)


@receiver([post_save, post_delete], sender=PaymentTransaction, dispatch_uid="rent_sync_clear_transaction")
@receiver([post_save, post_delete], sender=BadDebt, dispatch_uid="rent_sync_clear_bad_debt")
def _payment_child_changed(sender, instance, **kwargs):
    if kwargs.get("raw") or sync_in_progress():
        return
    _clear_for_payment(instance.payment_id)


@receiver(pre_save, sender=Room, dispatch_uid="rent_sync_room_remember_term")
def _room_remember_term(sender, instance, **kwargs):
    old = None
    if instance.pk and not kwargs.get("raw"):
        old = Room.objects.filter(pk=instance.pk).values_list("rent_term", flat=True).first()
    instance._old_rent_term = old


@receiver(post_save, sender=Room, dispatch_uid="rent_sync_clear_room_term")
def _room_term_changed(sender, instance, created, **kwargs):
    if kwargs.get("raw") or created or sync_in_progress():
        return
    old = getattr(instance, "_old_rent_term", None)
    if old is not None and old != instance.rent_term:
        Tenant.objects.filter(room_id=instance.pk, rent_synced_through__isnull=False).update(
            rent_synced_through=None
        )
