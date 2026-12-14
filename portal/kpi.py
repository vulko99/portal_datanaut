# portal/kpi.py
"""
Dashboard KPIs.

Every figure here is derived from data that exists in the portal. There are no
assumed factors or industry averages: when something cannot be priced from the
data, it is counted as "unpriced" instead of being estimated. Amounts are in
EUR, converted with portal.fx.

  * Leaver licences   – licences still assigned to deactivated users
                         (cost only for named-user licences).
  * Overlapping access – users holding named-user services (terminals,
                         analytics) of one category from more than one
                         vendor, e.g. two terminals. These are
                         review candidates, not confirmed savings.
  * Invoice issues     – findings from portal.reconcile (duplicates, billing
                         after contract end, price increases, ...).

  * Unused licences   – named-user licences of active users with no activity
                         in the vendor's own usage report (portal.usage).

"Identified savings" only adds up hard findings (leaver licences, unused
licences from vendor usage data, invoice amounts at risk). Overlaps are shown separately because they need a business
decision before they are a saving.
"""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from typing import Any, Dict, Optional

from .fx import to_eur
from .models import InvoiceLine, Service, ServiceAssignment
from .reconcile import PER_USER_CATEGORIES, reconcile_invoices, summarise

PERIODS_PER_YEAR = {
    Service.BILLING_MONTHLY: Decimal("12"),
    Service.BILLING_QUARTERLY: Decimal("4"),
    Service.BILLING_YEARLY: Decimal("1"),
}


def _dec(v) -> Decimal:
    if v is None:
        return Decimal("0")
    if isinstance(v, Decimal):
        return v
    try:
        return Decimal(str(v))
    except Exception:
        return Decimal("0")


def _periods_per_year(line: InvoiceLine, service: Service) -> Optional[Decimal]:
    inv = line.invoice
    if inv.period_start and inv.period_end and inv.period_end > inv.period_start:
        days = (inv.period_end - inv.period_start).days + 1
        # Snap to the nearest common billing cycle to avoid 365/91 noise.
        if days <= 45:
            return Decimal("12")
        if days <= 135:
            return Decimal("4")
        if days <= 270:
            return Decimal("2")
        return Decimal("1")
    return PERIODS_PER_YEAR.get(service.default_billing_frequency or "")


def annual_unit_costs(*, organization) -> Dict[int, Decimal]:
    """
    Annual cost in EUR of one licence per service, from the organization's own data:
      1. the latest invoiced unit price for that service, annualised by the
         invoice period (or the service's billing frequency);
      2. otherwise the service list price (stored as an annual price).
    Services that cannot be priced or converted are left out.
    """
    costs: Dict[int, Decimal] = {}

    lines = (
        InvoiceLine.objects
        .filter(invoice__organization=organization, service__isnull=False, unit_price__gt=0)
        .select_related("invoice", "service")
        .order_by("service_id", "-invoice__invoice_date", "-id")
    )
    seen = set()
    for line in lines:
        if line.service_id in seen:
            continue
        seen.add(line.service_id)
        ppy = _periods_per_year(line, line.service)
        if not ppy:
            continue
        eur = to_eur(_dec(line.unit_price) * ppy, line.currency or line.invoice.currency)
        if eur is not None:
            costs[line.service_id] = eur

    for s in Service.objects.filter(organization=organization, list_price__gt=0).exclude(id__in=costs.keys()):
        eur = to_eur(_dec(s.list_price), s.default_currency)
        if eur is not None:
            costs[s.id] = eur

    return costs


def _leaver_licences(costs: Dict[int, Decimal], organization) -> Dict[str, Any]:
    """
    Access still assigned to deactivated users. Only named-user licences
    (terminals, analytics, software seats, mobile plans) carry a saving; shared feeds and index licences do
    not get cheaper when one user leaves, so they are counted as access to
    revoke without a cost.
    """
    qs = (
        ServiceAssignment.objects
        .filter(organization=organization, user__is_active=False, service__is_active=True)
        .values_list("service_id", "service__category")
    )
    count = 0
    named = 0
    unpriced = 0
    total = Decimal("0")
    for service_id, category in qs:
        count += 1
        if category not in PER_USER_CATEGORIES:
            continue
        named += 1
        c = costs.get(service_id)
        if c:
            total += c
        else:
            unpriced += 1
    return {"count": count, "named": named, "cost": total, "unpriced": unpriced}


def _overlapping_access(costs: Dict[int, Decimal], organization) -> Dict[str, Any]:
    """
    For each active user: services grouped by category. If one category holds
    services from more than one vendor, everything except the most expensive
    service counts as overlap.
    """
    per_user: Dict[int, Dict[str, Dict[int, list]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    rows = (
        ServiceAssignment.objects
        .filter(organization=organization, user__is_active=True, service__is_active=True)
        .filter(service__category__in=PER_USER_CATEGORIES)
        .values_list("user_id", "service__category", "service__vendor_id", "service_id")
    )
    for user_id, category, vendor_id, service_id in rows:
        per_user[user_id][category][vendor_id].append(service_id)

    users = 0
    licences = 0
    unpriced = 0
    total = Decimal("0")
    for by_cat in per_user.values():
        user_flagged = False
        for by_vendor in by_cat.values():
            if len(by_vendor) < 2:
                continue
            user_flagged = True
            services = [sid for sids in by_vendor.values() for sid in sids]
            services.sort(key=lambda sid: costs.get(sid, Decimal("0")), reverse=True)
            for sid in services[1:]:
                licences += 1
                c = costs.get(sid)
                if c:
                    total += c
                else:
                    unpriced += 1
        if user_flagged:
            users += 1
    return {"users": users, "licences": licences, "cost": total, "unpriced": unpriced}


def compute_dashboard_kpis(*, organization, total_spend_12m: Decimal) -> Dict[str, Any]:

    total_spend_12m = _dec(total_spend_12m)
    costs = annual_unit_costs(organization=organization)

    leavers = _leaver_licences(costs, organization)
    overlap = _overlapping_access(costs, organization)

    findings = reconcile_invoices(organization=organization)
    summary = summarise(findings)

    at_risk_eur = Decimal("0")
    for ccy, amt in summary["at_risk_by_currency"]:
        eur = to_eur(amt, ccy)
        if eur is not None:
            at_risk_eur += eur
    summary["at_risk_eur"] = at_risk_eur

    from .usage import licence_review
    review = licence_review(organization=organization, costs=costs)
    unused = {
        "count": review["unused_named"],
        "cost": review["unused_cost"],
        "unpriced": review["unused_unpriced"],
        "services": review["services_covered"],
        "unknown": len(review["unknown"]),
    }

    identified = leavers["cost"] + at_risk_eur + unused["cost"]
    identified_pct = None
    if total_spend_12m > 0 and identified > 0:
        identified_pct = min(identified / total_spend_12m * Decimal("100"), Decimal("100"))

    return {
        "kpi_leavers": leavers,
        "kpi_overlap": overlap,
        "kpi_unused": unused,
        "kpi_licence_cleanup_cost": leavers["cost"] + unused["cost"],
        "kpi_invoice_issues": summary,
        "kpi_identified_savings": identified,
        "kpi_identified_pct": identified_pct,
    }
