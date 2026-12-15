"""
Delete sign-in history older than LOGIN_EVENT_RETENTION_DAYS (default 90),
as stated in the privacy policy. Run daily with the other scheduled tasks:

    python manage.py purge_old_logs
"""
from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from portal.models import LoginEvent


class Command(BaseCommand):
    help = "Delete sign-in events older than the retention period."

    def handle(self, *args, **opts):
        days = int(getattr(settings, "LOGIN_EVENT_RETENTION_DAYS", 90))
        cutoff = timezone.now() - timedelta(days=days)
        deleted, _ = LoginEvent.objects.filter(occurred_at__lt=cutoff).delete()
        self.stdout.write(self.style.SUCCESS(f"Deleted {deleted} sign-in event(s) older than {days} days."))
