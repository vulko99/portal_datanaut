# portal/views_security.py
"""Security page: authenticator app, recovery codes and (for Administrators) the organization's 2FA policy."""
from __future__ import annotations

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import redirect, render

from . import twofactor
from .models import LoginEvent, RecoveryCode, TwoFactorDevice

SETUP_KEY = "dn_2fa_setup"


def _audit(request, user, description):
    if getattr(request, "organization", None) is None:
        return  # superuser without a client: nothing to log into
    from .views import _audit_log_event
    _audit_log_event(request=request, object_type="User", object_id=user.pk, action="update", description=description)


def _new_codes(user) -> list[str]:
    codes = twofactor.new_recovery_codes()
    RecoveryCode.objects.filter(user=user).delete()
    RecoveryCode.objects.bulk_create(
        [RecoveryCode(user=user, code_hash=twofactor.hash_recovery_code(c)) for c in codes]
    )
    return codes


def _check_current_code(request, device) -> bool:
    step = twofactor.verify(device.secret, request.POST.get("code"), device.last_used_step)
    if step is None:
        messages.error(request, "That code is not valid. Enter the current 6-digit code from your app.")
        return False
    device.last_used_step = step
    device.save(update_fields=["last_used_step"])
    return True


def _two_factor_mandatory(request) -> bool:
    org = getattr(request, "organization", None)
    if org is not None and org.require_2fa:
        return True
    return request.user.is_superuser and getattr(settings, "ADMIN_REQUIRE_2FA", True)


IDLE_CHOICES_LABELS = [
    (15, "15 minutes"), (30, "30 minutes"), (60, "1 hour"), (120, "2 hours"), (0, "Off (8-hour session limit only)"),
]
IDLE_CHOICES = {m for m, _ in IDLE_CHOICES_LABELS}


@login_required
def security(request):
    user = request.user
    org = getattr(request, "organization", None)
    is_org_admin = org is not None and getattr(request, "portal_role", None) == "admin"
    device = TwoFactorDevice.objects.filter(user=user).first()
    new_codes = None

    if request.method == "POST":
        action = request.POST.get("action")

        if action == "enable" and device is None:
            secret = request.session.get(SETUP_KEY)
            step = twofactor.verify(secret, request.POST.get("code")) if secret else None
            if step is None:
                messages.error(request, "That code is not valid. Scan the QR code again and enter the newest code.")
            else:
                with transaction.atomic():
                    device = TwoFactorDevice.objects.create(user=user, secret=secret, last_used_step=step)
                    new_codes = _new_codes(user)
                request.session.pop(SETUP_KEY, None)
                _audit(request, user, f"Turned on two-factor authentication for '{user.username}'.")
                messages.success(request, "Two-factor authentication is on. Save your recovery codes now.")

        elif action == "new_codes" and device is not None:
            if _check_current_code(request, device):
                new_codes = _new_codes(user)
                _audit(request, user, f"Created new recovery codes for '{user.username}'.")
                messages.success(request, "New recovery codes created. The old ones no longer work.")

        elif action == "disable" and device is not None:
            if _two_factor_mandatory(request):
                messages.error(request, "Two-factor authentication is required for your account and cannot be turned off.")
            elif _check_current_code(request, device):
                with transaction.atomic():
                    RecoveryCode.objects.filter(user=user).delete()
                    device.delete()
                device = None
                _audit(request, user, f"Turned off two-factor authentication for '{user.username}'.")
                messages.success(request, "Two-factor authentication is off.")

        elif action == "idle_policy" and is_org_admin:
            try:
                minutes = int(request.POST.get("idle_timeout_minutes", ""))
            except ValueError:
                minutes = -1
            if minutes not in IDLE_CHOICES:
                messages.error(request, "Choose one of the listed times.")
            else:
                org.idle_timeout_minutes = minutes
                org.save(update_fields=["idle_timeout_minutes"])
                label = dict(IDLE_CHOICES_LABELS)[minutes]
                _audit(request, user, f"Set sign-out after inactivity for {org.name} to: {label}.")
                messages.success(request, f"Sign-out after inactivity: {label}.")

        elif action == "org_policy" and is_org_admin:
            org.require_2fa = request.POST.get("require_2fa") == "on"
            org.save(update_fields=["require_2fa"])
            _audit(request, user, f"{'Required' if org.require_2fa else 'Stopped requiring'} two-factor authentication for {org.name}.")
            messages.success(
                request,
                "Two-factor authentication is now required for everyone in your organization."
                if org.require_2fa else "Two-factor authentication is now optional.",
            )

        elif action == "reset_user" and is_org_admin:
            from .views import org_users
            target = org_users().filter(pk=request.POST.get("user_id") or 0).first()
            if target is None or target.pk == user.pk:
                messages.error(request, "Choose a colleague in your organization.")
            else:
                with transaction.atomic():
                    RecoveryCode.objects.filter(user=target).delete()
                    TwoFactorDevice.objects.filter(user=target).delete()
                _audit(request, target, f"Reset two-factor authentication for '{target.username}' (new phone / lost phone).")
                messages.success(request, f"Two-factor authentication reset for {target.username}. They set it up again at their next sign-in.")

        if new_codes is None:
            return redirect("portal:security")

    ctx = {
        "device": device,
        "codes_left": RecoveryCode.objects.filter(user=user, used_at__isnull=True).count() if device else 0,
        "new_codes": new_codes,
        "mandatory": _two_factor_mandatory(request),
        "signed_in_with_microsoft": bool(request.session.get("dn_sso")),
        "is_org_admin": is_org_admin,
        "org": org,
        "idle_choices": IDLE_CHOICES_LABELS,
        "my_events": LoginEvent.objects.filter(user=user)[:10],
    }
    if device is None:
        secret = request.session.get(SETUP_KEY)
        if not secret:
            secret = twofactor.new_secret()
            request.session[SETUP_KEY] = secret
        uri = twofactor.provisioning_uri(secret, user.email or user.get_username())
        ctx.update(setup_secret=twofactor.format_secret(secret), setup_qr=twofactor.qr_svg(uri))
    if is_org_admin:
        from .views import org_users
        with_2fa = set(TwoFactorDevice.objects.filter(user__in=org_users()).values_list("user_id", flat=True))
        ctx["org_events"] = LoginEvent.objects.filter(organization=org).select_related("user")[:100]
        ctx["members"] = [
            {"user": u, "has_2fa": u.pk in with_2fa}
            for u in org_users().filter(is_active=True).order_by("username")
        ]
    return render(request, "portal/security.html", ctx)
