# portal/middleware.py
"""
Per-request organization and role.

1. Sets the signed-in user's organization as the current one, so every tenant
   model only returns that organization's rows (see portal.tenancy). Signed-in
   users without an active organization get an organization that matches no
   rows, so they see nothing. Django admin is excluded: it is reserved for
   DataNaut superusers, who manage all organizations.

2. Enforces portal roles before a portal view runs:
     Administrator – everything
     Editor        – everything except creating/editing users
     Viewer        – read and export only
     Requester     – Provisioning Hub only
"""
from __future__ import annotations

import re

from django.conf import settings
from django.contrib import messages
from django.shortcuts import redirect, render

from .tenancy import organization_for_host, reset_current_organization, set_current_organization

ADMIN_PATH = re.compile(r"^/(?:[a-z]{2}(?:-[a-z]+)?/)?admin(?:/|$)")

# Views any portal role may use (each still applies its own checks).
SELF_SERVICE_VIEWS = {
    "provisioning_hub",
    "provisioning_catalog",
    "provisioning_my_requests",
    "provisioning_request_create",
    "provisioning_catalog_request_bulk",
    "provisioning_access_remove",
    "provisioning_acting_set",
    "provisioning_acting_clear",
    # Approvals: line managers (any role) and the market data team; the views check who may decide.
    "provisioning_approvals",
    "provisioning_approval_decide",
    "provisioning_approvals_decide_bulk",
    "portal_logout",
}
# Reachable without an organization and before two-factor is set up.
ALWAYS_ALLOWED_VIEWS = {"security", "portal_logout"}
# Department heads see Reports only (filtered to their departments) besides self-service.
HEAD_VIEWS = {"reports"}
# Changes only Administrators may make.
ADMIN_ONLY_POST_VIEWS = {"users"}


def has_second_factor(request) -> bool:
    """Signed in with Microsoft, or has an authenticator app."""
    if request.session.get("dn_sso"):
        return True
    from .models import TwoFactorDevice
    return TwoFactorDevice.objects.filter(user=request.user).exists()


def role_of(user, profile) -> str | None:
    if profile is None:
        return None
    if getattr(user, "is_superuser", False):
        return "admin"
    return profile.role


class OrganizationMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from .models import Organization, UserProfile

        request.organization = None
        request.portal_role = None
        request.portal_profile = None
        request.wrong_portal = False
        token = None
        try:
            request.host_organization = organization_for_host(request.get_host())
        except Exception:
            request.host_organization = None
        host_org = request.host_organization

        user = getattr(request, "user", None)
        if (
            user is not None and user.is_authenticated and user.is_superuser
            and ADMIN_PATH.match(request.path_info)
            and getattr(settings, "ADMIN_REQUIRE_2FA", True)
            and not has_second_factor(request)
        ):
            messages.warning(request, "Django admin requires two-factor authentication. Set it up here first.")
            return redirect("portal:security")

        if user is not None and user.is_authenticated and not ADMIN_PATH.match(request.path_info):
            profile = (
                UserProfile.all_objects.select_related("organization").filter(user=user).first()
            )
            org = profile.organization if profile and profile.organization_id else None
            if org is not None and host_org is not None and org.pk != host_org.pk:
                # Signed in on another client's own address: show nothing.
                request.wrong_portal = True
                org = None
            if org is not None and org.is_active:
                request.organization = org
                request.portal_profile = profile
                request.portal_role = role_of(user, profile)
                token = set_current_organization(org)
            else:
                # Signed in but not (or no longer) part of an active client: see nothing.
                nobody = Organization(pk=-1, name="(none)")
                nobody._state.adding = False
                token = set_current_organization(nobody)

        try:
            return self.get_response(request)
        finally:
            if token is not None:
                reset_current_organization(token)

    def process_view(self, request, view_func, view_args, view_kwargs):
        match = getattr(request, "resolver_match", None)
        if match is None or match.namespace != "portal":
            return None
        if not request.user.is_authenticated:
            return None  # @login_required sends them to the sign-in page

        name = match.url_name
        if name in ALWAYS_ALLOWED_VIEWS:
            return None

        if request.organization is None:
            return render(
                request, "portal/no_organization.html",
                {"wrong_portal": getattr(request, "wrong_portal", False)}, status=403,
            )

        if request.organization.require_2fa and not has_second_factor(request):
            messages.info(request, f"{request.organization.name} requires two-factor authentication. Set it up to continue.")
            return redirect("portal:security")

        role = request.portal_role

        if name in SELF_SERVICE_VIEWS:
            return None

        if role == "requester":
            if request.method == "POST":
                return self._deny(request, "Your role only allows requesting access in the Provisioning Hub.")
            return redirect("portal:provisioning_hub")

        if role == "head":
            # Department heads: Reports (limited to their departments) and the Provisioning Hub.
            if name in HEAD_VIEWS and request.method == "GET":
                return None
            if request.method != "GET":
                return self._deny(request, "Department heads can view reports and use the Provisioning Hub.", "portal:reports")
            return redirect("portal:reports")

        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            if name in ADMIN_ONLY_POST_VIEWS and role != "admin":
                return self._deny(request, "Only Administrators can create or change users.")
            if role not in ("admin", "editor"):
                return self._deny(request, "Your role is read-only. Ask an Editor or Administrator to make this change.")

        return None

    @staticmethod
    def _deny(request, message, fallback=None):
        messages.error(request, message)
        if fallback:
            return redirect(fallback)
        return redirect(request.get_full_path())
