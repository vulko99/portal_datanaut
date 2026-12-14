from django.contrib.auth import get_user_model

User = get_user_model()

def acting_access_context(request):
    """
    Provides consistent:
      - manageable_users: direct reports only (profile.manager = request.user)
      - is_acting / acting_user: based on session
    """
    if not request.user.is_authenticated:
        return {}

    manageable_users = (
        User.objects
        .filter(profile__manager=request.user)
        .order_by("username")
    )

    acting_user_id = request.session.get("provisioning_acting_user_id")
    acting_user = None
    is_acting = False

    if acting_user_id:
        acting_user = manageable_users.filter(id=acting_user_id).first()
        if acting_user:
            is_acting = True
        else:
            # session contains invalid/unauthorized id -> clear it
            request.session.pop("provisioning_acting_user_id", None)

    return {
        "manageable_users": manageable_users,
        "acting_user": acting_user,
        "is_acting": is_acting,
    }


def portal_role_context(request):
    """
    Role flags for templates:
      can_edit         – Editors and Administrators (show Add / Edit / Delete)
      is_org_admin     – Administrators (user management)
      portal_role      – raw role code
      organization     – the signed-in user's organization
    """
    role = getattr(request, "portal_role", None)
    return {
        "portal_role": role,
        "can_edit": role in ("admin", "editor"),
        "is_org_admin": role == "admin",
        "organization": getattr(request, "organization", None),
        "host_organization": getattr(request, "host_organization", None),
    }


def provisioning_approvals_context(request):
    """Approvals link and its counter in the Provisioning Hub menu."""
    if not getattr(request, "organization", None) or not request.user.is_authenticated:
        return {}
    match = getattr(request, "resolver_match", None)
    if not match or not (match.url_name or "").startswith("provisioning"):
        return {}
    from . import provisioning as prov
    return {
        "show_approvals": prov.can_see_approvals(request.user),
        "approvals_waiting": prov.approvals_waiting_count(request.user),
    }
