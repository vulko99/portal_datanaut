from allauth.account.adapter import DefaultAccountAdapter
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from allauth.socialaccount.providers.base import AuthProcess
from django.contrib.auth import get_user_model
from django.shortcuts import render


class ClosedSignupAccountAdapter(DefaultAccountAdapter):
    """Public sign-up is closed; password reset and sign-in still work."""

    def is_open_for_signup(self, request):
        return False


def _refuse(request, title, message):
    raise ImmediateHttpResponse(
        render(request, "portal/sso_error.html", {"title": title, "message": message}, status=403)
    )


class PortalSocialAccountAdapter(DefaultSocialAccountAdapter):
    """
    Microsoft sign-in only for people who already have a portal account.

    The login must come from the Microsoft tenant configured on the user's
    organization. A first login is linked to the portal user with the same
    e-mail address in that organization; later logins use that link.
    """

    def is_open_for_signup(self, request, sociallogin):
        return False

    def pre_social_login(self, request, sociallogin):
        from .models import Organization, UserProfile

        if sociallogin.state.get("process") not in (None, AuthProcess.LOGIN):
            _refuse(request, "Not available", "Linking accounts is not available. Sign in with Microsoft from the sign-in page.")

        tid = (sociallogin.account.extra_data or {}).get("tid")
        org = (
            Organization.objects.filter(microsoft_tenant_id=tid, is_active=True).first()
            if tid else None
        )
        if org is None:
            _refuse(
                request, "Microsoft sign-in is not set up",
                "Your company's Microsoft account is not connected to DataNaut. "
                "Sign in with your username and password, or ask your administrator.",
            )

        host_org = getattr(request, "host_organization", None)
        if host_org is not None and host_org.pk != org.pk:
            _refuse(request, "Wrong portal", f"This is the {host_org.name} portal. Use your own organization's portal address.")

        User = get_user_model()
        if sociallogin.is_existing:
            user = sociallogin.user
            if not UserProfile.all_objects.filter(user=user, organization=org).exists():
                _refuse(request, "No access", "This Microsoft account is not linked to a DataNaut user in your organization.")
            return

        email = (sociallogin.user.email or "").strip()
        matches = list(
            User.objects.filter(email__iexact=email, is_active=True, profile__organization=org)[:2]
        ) if email else []
        if len(matches) != 1:
            _refuse(
                request, "No DataNaut account",
                f"There is no DataNaut account for {email or 'this Microsoft account'} in {org.name}. "
                "Ask your administrator to add you (Users → + Add) with this e-mail address.",
            )
        sociallogin.connect(request, matches[0])
