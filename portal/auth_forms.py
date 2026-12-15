# portal/auth_forms.py
"""
Login forms with brute-force protection, used for the portal and the admin.

After LOGIN_MAX_FAILURES wrong passwords for the same username (or
LOGIN_MAX_FAILURES_PER_IP from the same address) within LOGIN_LOCKOUT_SECONDS,
further attempts are refused until the window has passed. A successful login
clears the username counter.
"""
from __future__ import annotations

import hashlib

from django.conf import settings
from django.contrib.admin.forms import AdminAuthenticationForm
from django.contrib.auth.forms import AuthenticationForm
from django.core.cache import cache
from django.core.exceptions import ValidationError


def _limit(name, default):
    return int(getattr(settings, name, default))


def _client_ip(request) -> str:
    if request is None:
        return "unknown"
    # PythonAnywhere and most proxies put the real client first.
    fwd = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "unknown")


def _key(kind: str, value: str) -> str:
    return "login-fail:%s:%s" % (kind, hashlib.sha256(value.lower().encode()).hexdigest()[:32])


class ThrottledLoginMixin:
    lockout_message = (
        "Too many failed sign-in attempts. For your security, sign-in is paused for "
        "%(minutes)d minutes. Contact your administrator if you need access sooner."
    )

    def clean(self):
        username = (self.data.get("username") or "").strip()
        user_key = _key("user", username) if username else None
        ip_key = _key("ip", _client_ip(self.request))
        window = _limit("LOGIN_LOCKOUT_SECONDS", 900)

        from . import security_log
        from .models import LoginEvent
        method = "admin" if isinstance(self, AdminAuthenticationForm) else "password"

        if (user_key and cache.get(user_key, 0) >= _limit("LOGIN_MAX_FAILURES", 5)) or \
                cache.get(ip_key, 0) >= _limit("LOGIN_MAX_FAILURES_PER_IP", 20):
            security_log.record(self.request, LoginEvent.LOCKED, username=username, method=method,
                                reason="Too many failed attempts")
            raise ValidationError(self.lockout_message, code="locked", params={"minutes": window // 60})

        if self.request is not None:
            setattr(self.request, security_log.LOGGED_FLAG, True)
        try:
            cleaned = super().clean()
        except ValidationError as exc:
            codes = {getattr(e, "code", "") for e in getattr(exc, "error_list", [exc])}
            reason = {
                "sso_only": "Password sign-in switched off (Microsoft only)",
                "inactive": "Account is disabled",
            }.get(next(iter(codes - {"invalid_login"}), ""), "Wrong username or password")
            security_log.record(self.request, LoginEvent.FAILED, username=username, method=method, reason=reason)
            for k in filter(None, (user_key, ip_key)):
                try:
                    cache.incr(k)
                except ValueError:
                    cache.set(k, 1, window)
            raise

        if user_key:
            cache.delete(user_key)
        return cleaned


class PortalAuthenticationForm(ThrottledLoginMixin, AuthenticationForm):
    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)
        from .models import UserProfile
        profile = UserProfile.all_objects.select_related("organization").filter(user=user).first()
        org = profile.organization if profile else None
        if org is not None and org.sso_only and not user.is_superuser:
            raise ValidationError(
                "%(org)s signs in with Microsoft only. Use the “Sign in with Microsoft” button.",
                code="sso_only", params={"org": org.name},
            )
        host_org = getattr(self.request, "host_organization", None)
        if host_org is None:
            return
        if not UserProfile.all_objects.filter(user=user, organization=host_org).exists():
            # Same message as a wrong password: do not reveal that the account exists elsewhere.
            raise ValidationError(self.error_messages["invalid_login"], code="invalid_login",
                                  params={"username": self.username_field.verbose_name})


class AdminLoginForm(ThrottledLoginMixin, AdminAuthenticationForm):
    pass
