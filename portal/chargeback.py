# portal/chargeback.py
"""
Cost allocation to cost centers (chargeback / showback) for finance.

Invoices dated in the chosen period are allocated in EUR (portal.fx), each
amount by the most specific rule available, and every allocation keeps its
rule so finance can see why it landed where it did:

  Invoice lines
    1. "Line cost center"   – the line's own cost center
    2. "User"               – the line's user → their cost center
    3. "Service split"      – the service's allocation split, e.g.
                              "60% Trading / 40% Research" (names or codes)
    4. "Licence holders"    – equal split over the users assigned to the service
    5. "Contract owner"     – the contract's owning cost center
  Invoices without lines (net of tax)
    4. "Licence holders"    – users assigned to the contract's services
    5. "Contract owner"
  Anything else is "Unallocated", with the reason.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from .fx import to_eur
from .models import CostCenter, Invoice, ServiceAssignment, UserProfile

CENT = Decimal("0.01")


@dataclass
class Allocation:
    cost_center: CostCenter | None
    vendor: str
    service: str
    invoice: Invoice
    method: str
    amount: Decimal          # EUR
    note: str = ""


def _split_equal(amount: Decimal, keys: list) -> list[tuple]:
    """Split amount over keys; the last key takes the rounding remainder."""
    if not keys:
        return []
    share = (amount / len(keys)).quantize(CENT, rounding=ROUND_HALF_UP)
    out, done = [], Decimal("0")
    for i, k in enumerate(keys):
        part = amount - done if i == len(keys) - 1 else share
        done += part
        out.append((k, part))
    return out


class _Context:
    def __init__(self, organization):
        self.ccs = list(CostCenter.objects.filter(organization=organization))
        self.user_cc = dict(
            UserProfile.all_objects.filter(organization=organization, cost_center__isnull=False)
            .values_list("user_id", "cost_center_id")
        )
        self.cc_by_id = {c.pk: c for c in self.ccs}
        self.holders = defaultdict(list)          # service_id -> [cost_center_id or None per user]
        for sid, uid in (ServiceAssignment.objects.filter(organization=organization, user__is_active=True)
                         .order_by("user__username").values_list("service_id", "user_id")):
            self.holders[sid].append(self.user_cc.get(uid))
        self._split_cache = {}

    def cc_named(self, text: str):
        t = text.strip().lower()
        for c in self.ccs:
            if t in (c.code.lower(), c.name.lower()):
                return c
        hits = [c for c in self.ccs if t and (t in c.name.lower() or c.name.lower() in t)]
        return hits[0] if len(hits) == 1 else None

    def service_split(self, service):
        """[(cost_center, fraction)] from Service.allocation_split, or None if it does not add up."""
        if service.pk in self._split_cache:
            return self._split_cache[service.pk]
        result = None
        parts = re.findall(r"(\d+(?:[.,]\d+)?)\s*%\s*([^/,;+&]+)", service.allocation_split or "")
        if parts:
            pairs = []
            for pct, name in parts:
                cc = self.cc_named(name)
                if cc is None:
                    pairs = None
                    break
                pairs.append((cc, Decimal(pct.replace(",", ".")) / 100))
            if pairs and abs(sum(f for _, f in pairs) - 1) <= Decimal("0.005"):
                result = pairs
        self._split_cache[service.pk] = result
        return result


def _allocate_amount(ctx, amount, *, invoice, vendor, service, services, line=None) -> list[Allocation]:
    svc_label = service.name if service else ""
    if line is not None:
        if line.cost_center_id:
            return [Allocation(ctx.cc_by_id.get(line.cost_center_id), vendor, svc_label, invoice, "Line cost center", amount)]
        if line.user_id:
            cc_id = ctx.user_cc.get(line.user_id)
            if cc_id:
                return [Allocation(ctx.cc_by_id[cc_id], vendor, svc_label, invoice, "User", amount)]
            return [Allocation(None, vendor, svc_label, invoice, "Unallocated", amount,
                               f"user {line.user.username} has no cost center")]
        if service is not None:
            split = ctx.service_split(service)
            if split:
                out, done = [], Decimal("0")
                for i, (cc, frac) in enumerate(split):
                    part = amount - done if i == len(split) - 1 else (amount * frac).quantize(CENT, rounding=ROUND_HALF_UP)
                    done += part
                    out.append(Allocation(cc, vendor, svc_label, invoice, "Service split", part))
                return out

    holders = [cc for s in services for cc in ctx.holders.get(s.pk, [])]
    if holders:
        out = []
        for cc_id, part in _split_equal(amount, holders):
            if cc_id:
                out.append(Allocation(ctx.cc_by_id[cc_id], vendor, svc_label, invoice, "Licence holders", part))
            else:
                out.append(Allocation(None, vendor, svc_label, invoice, "Unallocated", part, "licence holder without cost center"))
        return out

    owner = invoice.contract.owning_cost_center if invoice.contract_id and invoice.contract else None
    if owner is not None:
        return [Allocation(owner, vendor, svc_label, invoice, "Contract owner", amount)]
    return [Allocation(None, vendor, svc_label, invoice, "Unallocated", amount,
                       "no line user, licence holders or contract owner")]


def allocate(*, organization, start: date, end: date) -> dict:
    ctx = _Context(organization)
    invoices = (
        Invoice.objects.filter(organization=organization, invoice_date__gte=start, invoice_date__lte=end)
        .select_related("vendor", "contract__owning_cost_center")
        .prefetch_related("lines__service", "lines__user", "contract__related_services")
    )
    allocations: list[Allocation] = []
    skipped = []
    total = Decimal("0")
    for inv in invoices:
        vendor = inv.vendor.name
        lines = list(inv.lines.all())
        contract_services = list(inv.contract.related_services.all()) if inv.contract_id and inv.contract else []
        if lines:
            for line in lines:
                eur = to_eur(line.line_amount, line.currency or inv.currency)
                if eur is None:
                    skipped.append(f"{inv.invoice_number}: no EUR rate for {line.currency or inv.currency}")
                    continue
                eur = eur.quantize(CENT, rounding=ROUND_HALF_UP)
                services = [line.service] if line.service_id else contract_services
                allocations += _allocate_amount(ctx, eur, invoice=inv, vendor=vendor, service=line.service,
                                                services=services, line=line)
                total += eur
        else:
            net = (inv.total_amount or Decimal("0")) - (inv.tax_amount or Decimal("0"))
            eur = to_eur(net, inv.currency)
            if eur is None:
                skipped.append(f"{inv.invoice_number}: no EUR rate for {inv.currency}")
                continue
            eur = eur.quantize(CENT, rounding=ROUND_HALF_UP)
            allocations += _allocate_amount(ctx, eur, invoice=inv, vendor=vendor, service=None, services=contract_services)
            total += eur

    by_cc: dict = defaultdict(lambda: {"total": Decimal("0"), "vendors": defaultdict(Decimal), "methods": defaultdict(Decimal)})
    for a in allocations:
        key = a.cost_center.pk if a.cost_center else None
        row = by_cc[key]
        row["cost_center"] = a.cost_center
        row["total"] += a.amount
        row["vendors"][a.vendor] += a.amount
        row["methods"][a.method] += a.amount
    rows = []
    for key, r in by_cc.items():
        rows.append({
            "cost_center": r["cost_center"],
            "total": r["total"],
            "share": (r["total"] / total * 100) if total else Decimal("0"),
            "vendors": sorted(r["vendors"].items(), key=lambda kv: -kv[1]),
            "methods": sorted(r["methods"].items(), key=lambda kv: -kv[1]),
        })
    rows.sort(key=lambda r: (r["cost_center"] is None, -r["total"]))
    unallocated = [a for a in allocations if a.cost_center is None]
    allocated = total - sum((a.amount for a in unallocated), Decimal("0"))
    return {
        "start": start, "end": end, "total": total, "allocated": allocated,
        "allocated_pct": (allocated / total * 100) if total else None,
        "rows": rows, "allocations": allocations, "unallocated": unallocated,
        "skipped": skipped, "invoice_count": len(invoices),
        "vendors": sorted({a.vendor for a in allocations}),
    }
