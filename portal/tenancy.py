# portal/tenancy.py
"""
Client separation (multi-tenancy).

Every portal record belongs to an Organization (one client company). While a
request is handled, the signed-in user's organization is stored in a context
variable, and the default manager of every tenant model filters on it. So
`Contract.objects.all()`, `get_object_or_404(Invoice, pk=…)`, related lookups,
form uniqueness checks and imports all see only that organization's data,
even where a view does not filter explicitly. New records are stamped with the
current organization when they are saved.

Outside a request (management commands, migrations, Django admin for DataNaut
superusers) no organization is set and managers return all rows. Code that
must cross organizations on purpose uses `Model.all_objects`.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Optional

from django.db import models

_current_org: ContextVar = ContextVar("datanaut_current_organization", default=None)


def get_current_organization():
    return _current_org.get()


def set_current_organization(org):
    """Set the organization for this request/thread; returns a token for reset."""
    return _current_org.set(org)


def reset_current_organization(token) -> None:
    _current_org.reset(token)


@contextmanager
def use_organization(org):
    """Run a block of code as a given organization (e.g. per-client jobs)."""
    token = _current_org.set(org)
    try:
        yield org
    finally:
        _current_org.reset(token)


class TenantManager(models.Manager):
    """Default manager: only rows of the current organization, when one is set."""

    def get_queryset(self):
        qs = super().get_queryset()
        org = _current_org.get()
        if org is not None:
            qs = qs.filter(organization=org)
        return qs


class TenantModel(models.Model):
    organization = models.ForeignKey(
        "portal.Organization",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        db_index=True,
    )

    objects = TenantManager()
    all_objects = models.Manager()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if self.organization_id is None:
            org = _current_org.get()
            if org is not None:
                self.organization = org
        return super().save(*args, **kwargs)


def organization_of(user) -> Optional["models.Model"]:
    """The organization a user belongs to, or None."""
    if not getattr(user, "is_authenticated", False):
        return None
    profile = getattr(user, "profile", None)
    if profile is None:
        try:
            from .models import UserProfile
            profile = UserProfile.all_objects.filter(user=user).select_related("organization").first()
        except Exception:
            profile = None
    return getattr(profile, "organization", None) if profile else None


def normalize_host(value) -> str:
    """'https://Axpo.DataNaut.space:443/x' -> 'axpo.datanaut.space'."""
    v = (value or "").strip().lower()
    if "://" in v:
        v = v.split("://", 1)[1]
    v = v.split("/", 1)[0].split(":", 1)[0]
    return v.rstrip(".")


def organization_for_host(host):
    """The active organization whose own domain is `host`, or None."""
    from .models import Organization
    h = normalize_host(host)
    if not h:
        return None
    return Organization.objects.filter(domain=h, is_active=True).first()
