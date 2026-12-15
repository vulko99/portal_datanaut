# portal/auth_views.py
"""
Sign-in: password, then (if the user has turned it on) a code from the
authenticator app. Microsoft sign-in is handled by allauth + portal.adapters.
"""
from __future__ import annotations

import time

from allauth.account.signals import user_logged_in as allauth_user_logged_in
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, login
from django.contrib.auth.views import LoginView
from django.core.cache import cache
from django.dispatch import receiver
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect

from . import twofactor
from .auth_forms import PortalAuthenticationForm

PENDING_KEY = "dn_2fa_pending"
SSO_KEY = "dn_sso"
PENDING_MAX_AGE = 300           # seconds to enter the code after the password
MAX_CODE_FAILURES = 5           # per sign-in attempt
MAX_CODE_FAILURES_PER_USER = 10  # per user within LOGIN_LOCKOUT_SECONDS


def microsoft_sso_enabled() -> bool:
    return bool(getattr(settings, "MICROSOFT_SSO_ENABLED", False))


@receiver(allauth_user_logged_in)
def _mark_sso_session(sender, request, user, **kwargs):
    """Microsoft sign-in counts as two-factor: Microsoft applies the client's own MFA policy."""
    if kwargs.get("sociallogin") is not None:
        request.session[SSO_KEY] = True
        from . import security_log
        security_log.mark_microsoft(request)


class PortalLoginView(LoginView):
    template_name = "portal/login.html"
    authentication_form = PortalAuthenticationForm

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["microsoft_sso"] = microsoft_sso_enabled()
        return ctx

    def form_valid(self, form):
        user = form.get_user()
        self.request.session.pop(SSO_KEY, None)
        from .models import TwoFactorDevice
        if TwoFactorDevice.objects.filter(user=user).exists():
            self.request.session[PENDING_KEY] = {
                "uid": user.pk,
                "backend": getattr(user, "backend", settings.AUTHENTICATION_BACKENDS[0]),
                "next": self.get_success_url(),
                "at": int(time.time()),
                "tries": 0,
            }
            return redirect("portal_login_2fa")
        return super().form_valid(form)


def _user_fail_key(uid) -> str:
    return f"2fa-fail:{uid}"


@never_cache
@csrf_protect
def two_factor_verify(request):
    pending = request.session.get(PENDING_KEY)
    if not pending or time.time() - pending.get("at", 0) > PENDING_MAX_AGE:
        request.session.pop(PENDING_KEY, None)
        if pending:
            messages.error(request, "The sign-in took too long. Please sign in again.")
        return redirect("portal_login")

    from .models import RecoveryCode, TwoFactorDevice
    User = get_user_model()
    user = User.objects.filter(pk=pending["uid"], is_active=True).first()
    device = TwoFactorDevice.objects.filter(user=user).first() if user else None
    if device is None:
        request.session.pop(PENDING_KEY, None)
        return redirect("portal_login")

    error = None
    window = int(getattr(settings, "LOGIN_LOCKOUT_SECONDS", 900))
    if request.method == "POST":
        fail_key = _user_fail_key(user.pk)
        if cache.get(fail_key, 0) >= MAX_CODE_FAILURES_PER_USER:
            from . import security_log
            from .models import LoginEvent
            security_log.record(request, LoginEvent.LOCKED, user=user, method="2fa", reason="Too many wrong codes")
            request.session.pop(PENDING_KEY, None)
            messages.error(request, f"Too many wrong codes. Sign-in is paused for {window // 60} minutes.")
            return redirect("portal_login")

        code = (request.POST.get("code") or "").strip()
        ok = False
        step = twofactor.verify(device.secret, code, device.last_used_step)
        if step is not None:
            device.last_used_step = step
            device.save(update_fields=["last_used_step"])
            ok = True
        elif len(twofactor.normalize_recovery_code(code)) == 10:
            rc = RecoveryCode.objects.filter(
                user=user, used_at__isnull=True, code_hash=twofactor.hash_recovery_code(code)
            ).first()
            if rc:
                rc.used_at = timezone.now()
                rc.save(update_fields=["used_at"])
                ok = True
                left = RecoveryCode.objects.filter(user=user, used_at__isnull=True).count()
                messages.warning(request, f"You used a recovery code. {left} left – create new ones under Security if needed.")

        if ok:
            next_url = pending.get("next") or settings.LOGIN_REDIRECT_URL
            request.session.pop(PENDING_KEY, None)
            cache.delete(fail_key)
            login(request, user, backend=pending["backend"])
            if not url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
                next_url = settings.LOGIN_REDIRECT_URL
            return redirect(next_url)

        from . import security_log
        from .models import LoginEvent
        security_log.record(request, LoginEvent.FAILED, user=user, method="2fa", reason="Wrong two-factor code")
        try:
            cache.incr(fail_key)
        except ValueError:
            cache.set(fail_key, 1, window)
        pending["tries"] = pending.get("tries", 0) + 1
        if pending["tries"] >= MAX_CODE_FAILURES:
            request.session.pop(PENDING_KEY, None)
            messages.error(request, "Too many wrong codes. Please sign in again.")
            return redirect("portal_login")
        request.session[PENDING_KEY] = pending
        error = "That code is not valid. Check the time on your phone and try the newest code."

    return render(request, "portal/login_2fa.html", {"error": error, "username": user.get_username()})
