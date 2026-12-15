"""
Sign-in history (portal.models.LoginEvent).

Successful sign-ins and sign-outs come from Django's auth signals; failed
password attempts and lock-outs from portal.auth_forms; wrong 2FA codes from
portal.auth_views; inactivity time-outs from portal.idle.
"""
from __future__ import annotations

import ipaddress
import logging

from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.dispatch import receiver

logger = logging.getLogger(__name__)

LOGGED_FLAG = "_dn_login_logged"


def client_ip(request) -> str | None:
    if request is None:
        return None
    fwd = request.META.get("HTTP_X_FORWARDED_FOR", "")
    raw = fwd.split(",")[0].strip() if fwd else request.META.get("REMOTE_ADDR", "")
    try:
        return str(ipaddress.ip_address(raw))
    except ValueError:
        return None


def _organization_of(user):
    if user is None or not getattr(user, "pk", None):
        return None
    from .models import UserProfile
    profile = UserProfile.all_objects.select_related("organization").filter(user=user).first()
    return profile.organization if profile else None


def record(request, kind, *, user=None, username="", method="", reason=""):
    """Write one event; never let logging break a sign-in."""
    from .models import LoginEvent
    try:
        if user is not None and not getattr(user, "pk", None):
            user = None
        if user is None and username:
            # Attribute failed attempts on a real account to its organization,
            # so the client's administrator sees them.
            from django.contrib.auth import get_user_model
            user = get_user_model().objects.filter(username__iexact=username).first()
        org = _organization_of(user) or getattr(request, "host_organization", None)
        return LoginEvent.objects.create(
            organization=org,
            user=user,
            username=(username or (user.get_username() if user else ""))[:150],
            kind=kind,
            method=method[:20],
            reason=reason[:120],
            ip_address=client_ip(request),
            user_agent=(request.META.get("HTTP_USER_AGENT", "") if request else "")[:300],
        )
    except Exception:  # pragma: no cover - logging must not block sign-in
        logger.exception("Could not record sign-in event")
        return None


def _method(request) -> str:
    path = getattr(request, "path", "") or ""
    if "/admin" in path:
        return "admin"
    if "/login/verify" in path:
        return "password+2fa"
    return "password"


@receiver(user_logged_in)
def _on_login(sender, request, user, **kwargs):
    from .models import LoginEvent
    ev = record(request, LoginEvent.SUCCESS, user=user, method=_method(request))
    if request is not None and ev is not None:
        request._dn_login_event_id = ev.pk


@receiver(user_logged_out)
def _on_logout(sender, request, user, **kwargs):
    from .models import LoginEvent
    if request is not None and getattr(request, "_dn_idle_logout", False):
        return  # recorded as a time-out
    if user is not None:
        record(request, LoginEvent.LOGOUT, user=user)


@receiver(user_login_failed)
def _on_failed(sender, credentials, request=None, **kwargs):
    from .models import LoginEvent
    if request is not None and getattr(request, LOGGED_FLAG, False):
        return  # the portal/admin login form records it with the reason
    record(request, LoginEvent.FAILED, username=str(credentials.get("username", "")), method="password",
           reason="Wrong username or password")


def mark_microsoft(request):
    """Called after an allauth (Microsoft) sign-in to label the event."""
    from .models import LoginEvent
    ev_id = getattr(request, "_dn_login_event_id", None)
    if ev_id:
        LoginEvent.objects.filter(pk=ev_id).update(method="microsoft")
