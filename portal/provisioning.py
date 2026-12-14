"""
Access requests (Provisioning Hub): two-step approval and e-mail notices.

Flow
  1. A request goes to the requester's line manager when the client has
     "Line manager approves first" switched on and the requester has a
     manager in the same organization. Otherwise, or when the manager
     makes the request for their own team member, it goes straight to
     the market data team (Editors and Administrators).
  2. The line manager approves (the request moves on to the team) or
     rejects (final).
  3. The team approves (access is granted) or rejects. The team can also
     decide a request that is still with the line manager.

Every step sends an e-mail: to the person who has to decide next, and
to the requester when the request is approved or rejected. E-mails are
sent after the database change is saved and never block the decision.
"""
from __future__ import annotations

import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from .models import ProvisioningRequest, ServiceAssignment, UserProfile

User = get_user_model()
log = logging.getLogger(__name__)

TEAM_ROLES = (UserProfile.ROLE_ADMIN, UserProfile.ROLE_EDITOR)


# ---------- who is who ----------

def display_name(user) -> str:
    if user is None:
        return "—"
    profile = UserProfile.all_objects.filter(user=user).only("full_name").first()
    if profile and profile.full_name:
        return profile.full_name
    return user.get_full_name() or user.get_username()


def portal_role(user) -> str | None:
    if not getattr(user, "is_authenticated", False):
        return None
    if user.is_superuser:
        return UserProfile.ROLE_ADMIN
    profile = UserProfile.all_objects.filter(user=user).only("role").first()
    return profile.role if profile else None


def is_team(user) -> bool:
    """Market data team: Editors and Administrators decide every request."""
    return portal_role(user) in TEAM_ROLES


def line_manager_of(user):
    """The requester's line manager, if they are an active user of the same client."""
    profile = UserProfile.all_objects.filter(user=user).select_related("manager").first()
    if not profile or not profile.manager_id or profile.manager_id == user.pk:
        return None
    manager = profile.manager
    if not manager.is_active:
        return None
    same_org = UserProfile.all_objects.filter(user=manager, organization_id=profile.organization_id).exists()
    return manager if same_org else None


def team_recipients(organization) -> list[str]:
    if organization is None:
        return []
    if organization.approvals_email:
        return [organization.approvals_email]
    emails = (
        User.objects.filter(
            is_active=True,
            profile__organization=organization,
            profile__role__in=TEAM_ROLES,
        )
        .exclude(email="")
        .values_list("email", flat=True)
    )
    return sorted({e.strip().lower() for e in emails if e and e.strip()})


# ---------- queue ----------

def approvals_queue(user):
    """Pending requests this user may decide."""
    qs = (
        ProvisioningRequest.objects
        .select_related(
            "requester", "requester__profile", "requester__profile__cost_center",
            "service", "service__vendor", "manager_approver", "manager_decided_by",
        )
        .filter(status=ProvisioningRequest.STATUS_PENDING)
        .order_by("created_at", "id")
    )
    if is_team(user):
        return qs
    return qs.filter(stage=ProvisioningRequest.STAGE_MANAGER, manager_approver=user)


def approvals_waiting_count(user) -> int:
    if not getattr(user, "is_authenticated", False):
        return 0
    if is_team(user):
        # The team's own work: requests at the team step plus any addressed to them as manager.
        return ProvisioningRequest.objects.filter(
            Q(stage=ProvisioningRequest.STAGE_TEAM) | Q(manager_approver=user),
            status=ProvisioningRequest.STATUS_PENDING,
        ).count()
    return ProvisioningRequest.objects.filter(
        status=ProvisioningRequest.STATUS_PENDING,
        stage=ProvisioningRequest.STAGE_MANAGER,
        manager_approver=user,
    ).count()


def can_see_approvals(user) -> bool:
    """Show the Approvals page to the team, to line managers and to anyone with requests waiting."""
    if not getattr(user, "is_authenticated", False):
        return False
    if is_team(user):
        return True
    if UserProfile.all_objects.filter(manager=user).exists():
        return True
    return ProvisioningRequest.objects.filter(
        status=ProvisioningRequest.STATUS_PENDING, manager_approver=user
    ).exists()


def can_decide(user, pr: ProvisioningRequest) -> bool:
    if pr.status != ProvisioningRequest.STATUS_PENDING:
        return False
    if is_team(user):
        return True
    return pr.stage == ProvisioningRequest.STAGE_MANAGER and pr.manager_approver_id == user.pk


# ---------- create ----------

def create_request(request, requester, service, reason: str = "") -> ProvisioningRequest | None:
    """
    Create a pending request and tell the next approver.
    Returns None when a pending request for the same service already exists.
    """
    organization = getattr(request, "organization", None)
    use_manager = organization is None or organization.manager_approval
    manager = line_manager_of(requester) if use_manager else None

    stage = ProvisioningRequest.STAGE_TEAM
    manager_decided_by = None
    manager_decided_at = None
    if manager is not None:
        if request.user.pk == manager.pk:
            # The manager asks for their own team member: that is their approval.
            manager_decided_by = request.user
            manager_decided_at = timezone.now()
        else:
            stage = ProvisioningRequest.STAGE_MANAGER

    try:
        with transaction.atomic():
            pr = ProvisioningRequest.objects.create(
                requester=requester,
                service=service,
                status=ProvisioningRequest.STATUS_PENDING,
                reason=reason,
                stage=stage,
                manager_approver=manager,
                manager_decided_by=manager_decided_by,
                manager_decided_at=manager_decided_at,
            )
    except IntegrityError:
        return None

    transaction.on_commit(lambda: notify_next_approver(request, pr.pk))
    return pr


# ---------- decide ----------

APPROVED = "approved"
FORWARDED = "forwarded"
REJECTED = "rejected"


def decide(request, pr_id: int, decision: str, note: str = "") -> str | None:
    """
    Record one decision. Returns APPROVED, FORWARDED (line manager approved,
    now with the team), REJECTED, or None when this user may not decide it
    or it is no longer pending.
    """
    user = request.user
    with transaction.atomic():
        pr = (
            ProvisioningRequest.objects.select_for_update()
            .filter(pk=pr_id, status=ProvisioningRequest.STATUS_PENDING)
            .first()
        )
        if pr is None or not can_decide(user, pr):
            return None

        now = timezone.now()
        fields = []
        acting_as_manager = pr.stage == ProvisioningRequest.STAGE_MANAGER and pr.manager_approver_id == user.pk

        if acting_as_manager:
            pr.manager_decided_by = user
            pr.manager_decided_at = now
            fields += ["manager_decided_by", "manager_decided_at"]

        if note:
            pr.decision_note = note
            fields.append("decision_note")

        if decision == "reject":
            pr.status = ProvisioningRequest.STATUS_REJECTED
            pr.decided_by = user
            pr.decided_at = now
            fields += ["status", "decided_by", "decided_at"]
            outcome = REJECTED
        elif acting_as_manager and not is_team(user):
            pr.stage = ProvisioningRequest.STAGE_TEAM
            fields.append("stage")
            outcome = FORWARDED
        else:
            pr.status = ProvisioningRequest.STATUS_APPROVED
            pr.stage = ProvisioningRequest.STAGE_TEAM
            pr.decided_by = user
            pr.decided_at = now
            fields += ["status", "stage", "decided_by", "decided_at"]
            ServiceAssignment.objects.get_or_create(
                user=pr.requester, service=pr.service, defaults={"assigned_by": user},
            )
            outcome = APPROVED

        pr.save(update_fields=fields)

    if outcome == FORWARDED:
        transaction.on_commit(lambda: notify_next_approver(request, pr.pk))
    else:
        transaction.on_commit(lambda: notify_requester(request, pr.pk))
    return outcome


# ---------- e-mail ----------

def _link(request, organization, url_name: str) -> str:
    path = reverse(f"portal:{url_name}")
    base = organization.portal_url() if organization else ""
    return f"{base}{path}" if base else request.build_absolute_uri(path)


def _service_label(pr) -> str:
    vendor = pr.service.vendor.name if pr.service and pr.service.vendor else ""
    return f"{vendor} – {pr.service.name}" if vendor else pr.service.name


def _price_line(pr) -> str:
    s = pr.service
    if s.list_price is None:
        return ""
    return f"List price: {s.list_price:,.2f} {s.default_currency or ''}".rstrip() + " per year\n"


def _send(subject: str, body: str, to: list[str]) -> None:
    to = [t for t in to if t]
    if not to:
        return
    try:
        send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, to, fail_silently=False)
    except Exception:  # e-mail must never break a decision
        log.exception("Provisioning e-mail failed: %s", subject)


def notify_next_approver(request, pr_id: int) -> None:
    pr = (
        ProvisioningRequest.all_objects
        .select_related("requester", "service", "service__vendor", "manager_approver", "manager_decided_by", "organization")
        .filter(pk=pr_id).first()
    )
    if pr is None or pr.status != ProvisioningRequest.STATUS_PENDING:
        return

    org = pr.organization
    who = display_name(pr.requester)
    service = _service_label(pr)
    link = _link(request, org, "provisioning_approvals")
    reason = f"Reason: {pr.reason}\n" if pr.reason else ""

    if pr.stage == ProvisioningRequest.STAGE_MANAGER:
        to = [pr.manager_approver.email] if pr.manager_approver and pr.manager_approver.email else []
        subject = f"Access request from {who}: {service}"
        body = (
            f"{who} asks for access to {service}.\n\n"
            f"{reason}{_price_line(pr)}\n"
            f"As their line manager, please approve or reject it:\n{link}\n"
        )
    else:
        to = team_recipients(org)
        subject = f"Access request waiting: {who} – {service}"
        approved_by = (
            f"Approved by line manager: {display_name(pr.manager_decided_by)}\n"
            if pr.manager_decided_by_id else ""
        )
        body = (
            f"{who} asks for access to {service}.\n\n"
            f"{approved_by}{reason}{_price_line(pr)}\n"
            f"Approve or reject it in the Provisioning Hub:\n{link}\n"
        )
    _send(subject, body, to)


def notify_requester(request, pr_id: int) -> None:
    pr = (
        ProvisioningRequest.all_objects
        .select_related("requester", "service", "service__vendor", "decided_by", "organization")
        .filter(pk=pr_id).first()
    )
    if pr is None or not pr.requester.email:
        return
    service = _service_label(pr)
    note = f"Note: {pr.decision_note}\n" if pr.decision_note else ""
    if pr.status == ProvisioningRequest.STATUS_APPROVED:
        subject = f"Access approved: {service}"
        body = f"Your request for {service} was approved by {display_name(pr.decided_by)}.\n{note}"
    elif pr.status == ProvisioningRequest.STATUS_REJECTED:
        subject = f"Access request rejected: {service}"
        body = f"Your request for {service} was rejected by {display_name(pr.decided_by)}.\n{note}"
    else:
        return
    body += f"\nYour requests: {_link(request, pr.organization, 'provisioning_my_requests')}\n"
    _send(subject, body, [pr.requester.email])
