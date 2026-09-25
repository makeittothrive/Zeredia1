from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import User


@receiver(post_save, sender=User)
def sync_broker_for_staff(sender, instance, **kwargs):
    """
    Keeps apps.brokers.models.Broker in sync every time a User is saved -
    creating/updating a linked Broker row while is_broker is True, and
    unlinking it (without deleting the row) if it's turned back off.
    See Broker.sync_staff_broker() for the actual logic.

    Imported inside the handler (not at module level) to avoid a
    circular import at app-loading time between accounts and brokers.
    """
    from apps.brokers.models import Broker

    Broker.sync_staff_broker(instance)
