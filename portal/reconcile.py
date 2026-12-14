# portal/reconcile.py
"""
Invoice ↔ contract reconciliation.

Runs a set of plain, explainable checks over an organization's invoices and returns
one Finding per (invoice, check). Each finding says what was found, why it
matters and – where it can be measured – the amount at risk in the invoice
currency. Nothing is estimated: a check that lacks the data it needs is
simply skipped.

Findings can be dismissed by the user (InvoiceCheckDismissal); dismissed
findings are returned with dismissed=True and do not count towards totals.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Dict, Iterable, List, Optional

from .models import Contract, Invoice, InvoiceCheckDismissal, InvoiceLine, ServiceAssignment

HIGH = "high"
MEDIUM = "medium"
LOW = "low"
SEVERITY_ORDER = {HIGH: 0, MEDIUM: 1, LOW: 2}

# Tolerances: small rounding and FX differences should not raise alarms.
OVER_VALUE_TOLERANCE = Decimal("0.02")      # 2 % above annual contract value
PRICE_INCREASE_TOLERANCE = Decimal("0.03")  # 3 % unit price increase
LINES_MISMATCH_TOLERANCE = Decimal("0.005")  # 0.5 % header vs lines
DUPLICATE_DATE_WINDOW = 10                  # days

# Categories licensed per named user. Feeds, index licences and connectivity
# are usually enterprise-wide, so per-user checks do not apply to them.
# Licences paid per person: one seat, one user.
PER_USER_CATEGORIES = {"terminal", "analytics", "software_license", "mobile"}

CHECKS = {
    "duplicate": "Possible duplicate invoice",
    "after_end": "Billed after contract end",
    "before_start": "Billed before contract start",
    "over_value": "Above annual contract value",
    "price_increase": "Unit price increase",
    "leaver": "Licence billed for a deactivated user",
    "unassigned": "Licence billed but not assigned",
    "lines_mismatch": "Invoice total does not match its lines",
    "currency": "Currency differs from contract",
    "no_contract": "No contract linked",
}


@dataclass
class Finding:
    invoice: Invoice
    code: str
    severity: str
    detail: str
    amount: Optional[Decimal] = None   # amount at risk, invoice currency
    dismissed: bool = False
    dismissal_note: str = ""

    @property
    def title(self) -> str:
        return CHECKS.get(self.code, self.code)

    @property
    def currency(self) -> str:
        return self.invoice.currency or ""


def _billing_date(inv: Invoice) -> date:
    return inv.period_start or inv.invoice_date


def _contract_year_start(contract: Contract, d: date) -> Optional[date]:
    start = contract.start_date
    if not start or d < start:
        return None
    years = d.year - start.year
    try:
        anniversary = start.replace(year=start.year + years)
    except ValueError:  # 29 Feb
        anniversary = start.replace(year=start.year + years, day=28)
    if anniversary > d:
        years -= 1
        try:
            anniversary = start.replace(year=start.year + years)
        except ValueError:
            anniversary = start.replace(year=start.year + years, day=28)
    return anniversary


def _fmt(amount: Decimal, currency: str) -> str:
    return f"{currency} {amount:,.2f}".strip()


def reconcile_invoices(*, organization, invoice_ids: Optional[Iterable[int]] = None) -> List[Finding]:
    """
    Run all checks for the organization's invoices. With invoice_ids, only findings for
    those invoices are returned (the checks still look at all invoices, so that
    duplicates and contract totals are judged in context).
    """
    invoices = list(
        Invoice.objects
        .filter(organization=organization)
        .select_related("vendor", "contract")
        .order_by("invoice_date", "id")
    )
    if not invoices:
        return []

    lines_by_invoice: Dict[int, List[InvoiceLine]] = defaultdict(list)
    for line in (
        InvoiceLine.objects
        .filter(invoice__organization=organization)
        .select_related("service", "user", "invoice")
        .order_by("invoice__invoice_date", "invoice_id", "id")
    ):
        lines_by_invoice[line.invoice_id].append(line)

    findings: List[Finding] = []

    def add(inv, code, severity, detail, amount=None):
        if amount is not None:
            amount = max(Decimal("0"), amount).quantize(Decimal("0.01"))
        findings.append(Finding(invoice=inv, code=code, severity=severity, detail=detail, amount=amount))

    # Active contracts per vendor – used to suggest a link for unlinked invoices.
    active_contracts = defaultdict(int)
    for vendor_id in Contract.objects.filter(organization=organization, status=Contract.STATUS_ACTIVE).values_list("vendor_id", flat=True):
        active_contracts[vendor_id] += 1

    # ---------------- 1. Duplicates ----------------
    seen: Dict[tuple, List[Invoice]] = defaultdict(list)
    for inv in invoices:
        if not inv.total_amount:
            continue
        key = (inv.vendor_id, (inv.currency or "").upper(), inv.total_amount)
        for prev in seen[key]:
            same_period = (
                inv.period_start and inv.period_end
                and prev.period_start == inv.period_start
                and prev.period_end == inv.period_end
            )
            close_dates = (
                not (inv.period_start and prev.period_start)
                and abs((inv.invoice_date - prev.invoice_date).days) <= DUPLICATE_DATE_WINDOW
            )
            if same_period or close_dates:
                why = "same billing period" if same_period else f"issued within {DUPLICATE_DATE_WINDOW} days"
                add(inv, "duplicate", HIGH,
                    f"Same vendor and amount as invoice {prev.invoice_number} ({why}).",
                    inv.total_amount)
                break
        seen[key].append(inv)

    # ---------------- 2. Contract term, value and currency ----------------
    yearly_totals: Dict[tuple, Decimal] = defaultdict(Decimal)
    over_flagged = set()
    for inv in invoices:
        c = inv.contract
        if c is None:
            n = active_contracts.get(inv.vendor_id, 0)
            hint = (f"{inv.vendor.name} has {n} active contract{'s' if n != 1 else ''} – link the right one."
                    if n else f"No active contract on file for {inv.vendor.name}.")
            add(inv, "no_contract", LOW if n else MEDIUM,
                "Without a contract the invoice cannot be checked against agreed terms. " + hint)
            continue

        billed_from = _billing_date(inv)
        billed_to = inv.period_end or inv.invoice_date

        if c.end_date and billed_from > c.end_date:
            add(inv, "after_end", HIGH,
                f"Billing starts {billed_from:%d %b %Y}; contract {c.contract_name} ended {c.end_date:%d %b %Y}.",
                inv.total_amount)
        elif c.start_date and billed_to < c.start_date:
            add(inv, "before_start", MEDIUM,
                f"Billing period ends {billed_to:%d %b %Y}, before contract start {c.start_date:%d %b %Y}.")

        inv_ccy = (inv.currency or "").upper()
        c_ccy = (c.currency or "").upper()
        if inv_ccy and c_ccy and inv_ccy != c_ccy:
            add(inv, "currency", LOW,
                f"Invoice is in {inv_ccy}, contract value is in {c_ccy}. Check the agreed billing currency.")
            continue

        if c.annual_value and c.annual_value > 0 and inv.total_amount:
            year_start = _contract_year_start(c, billed_from)
            if year_start is None:
                continue
            key = (c.id, year_start)
            net = inv.net_amount or inv.total_amount
            yearly_totals[key] += net
            limit = c.annual_value * (1 + OVER_VALUE_TOLERANCE)
            if yearly_totals[key] > limit and key not in over_flagged:
                over_flagged.add(key)
                excess = yearly_totals[key] - c.annual_value
                add(inv, "over_value", HIGH,
                    f"Invoiced {_fmt(yearly_totals[key], c_ccy)} in the contract year from "
                    f"{year_start:%d %b %Y}, against an annual value of {_fmt(c.annual_value, c_ccy)}.",
                    min(excess, net))

    # ---------------- 3. Line-level checks ----------------
    last_unit_price: Dict[tuple, tuple] = {}
    assigned = set(ServiceAssignment.objects.filter(organization=organization).values_list("user_id", "service_id"))
    today = date.today()

    for inv in invoices:
        lines = lines_by_invoice.get(inv.id, [])
        if not lines:
            continue
        inv_ccy = (inv.currency or "").upper()

        # 3a. price increase vs the previous invoice for the same service
        increases = []
        increase_amount = Decimal("0")
        per_service_price: Dict[int, Decimal] = {}
        per_service_qty: Dict[int, Decimal] = defaultdict(Decimal)
        for line in lines:
            if line.service_id and line.unit_price and line.unit_price > 0:
                # use the highest unit price on this invoice for the service
                per_service_price[line.service_id] = max(per_service_price.get(line.service_id, Decimal("0")), line.unit_price)
                per_service_qty[line.service_id] += line.quantity or Decimal("1")
        for sid, price in per_service_price.items():
            key = (sid, (inv.currency or "").upper())
            prev = last_unit_price.get(key)
            if prev:
                prev_price, prev_number = prev
                if price > prev_price * (1 + PRICE_INCREASE_TOLERANCE):
                    pct = (price / prev_price - 1) * 100
                    svc = next(l.service for l in lines if l.service_id == sid)
                    increases.append(f"{svc.name}: {prev_price:,.2f} → {price:,.2f} (+{pct:.1f}% vs {prev_number})")
                    increase_amount += (price - prev_price) * per_service_qty[sid]
            last_unit_price[key] = (price, inv.invoice_number)
        if increases:
            add(inv, "price_increase", MEDIUM,
                "Unit price above the previous invoice. " + "; ".join(increases) + ". Check against the contract price schedule.",
                increase_amount)

        # 3b/3c. licences billed for leavers / for users without an assignment
        recent = (today - inv.invoice_date).days <= 365
        leaver_lines = [l for l in lines if l.user_id and not l.user.is_active] if recent else []
        if leaver_lines:
            names = sorted({l.user.get_username() for l in leaver_lines})
            add(inv, "leaver", HIGH,
                f"{len(leaver_lines)} line(s) for deactivated user(s): {', '.join(names[:6])}"
                f"{' …' if len(names) > 6 else ''}. Cancel these licences with the vendor.",
                sum((l.line_amount or Decimal('0')) for l in leaver_lines))

        unassigned_lines = [
            l for l in lines
            if l.user_id and l.service_id and l.user.is_active
            and l.service.category in PER_USER_CATEGORIES
            and (l.user_id, l.service_id) not in assigned
        ] if recent else []
        if unassigned_lines:
            names = sorted({f"{l.user.get_username()} ({l.service.name})" for l in unassigned_lines})
            billed = sum((l.line_amount or Decimal('0')) for l in unassigned_lines)
            # Not counted as "at risk": the portal record may simply be out of date.
            add(inv, "unassigned", MEDIUM,
                f"{len(unassigned_lines)} named-user licence line(s), {_fmt(billed, inv_ccy)}, for users without that "
                f"service in the portal: {', '.join(names[:4])}{' …' if len(names) > 4 else ''}. "
                f"Assign them, or ask the vendor to remove them.")

        # 3d. header vs lines
        if inv.total_amount:
            lines_total = sum((l.line_amount or Decimal("0")) for l in lines)
            candidates = [inv.total_amount]
            if inv.net_amount is not None:
                candidates.append(inv.net_amount)
            closest = min(abs(lines_total - c) for c in candidates)
            if closest > max(Decimal("1"), inv.total_amount * LINES_MISMATCH_TOLERANCE):
                add(inv, "lines_mismatch", LOW,
                    f"Lines add up to {_fmt(lines_total, inv_ccy)}; invoice total is {_fmt(inv.total_amount, inv_ccy)}"
                    f"{f' (net {_fmt(inv.net_amount, inv_ccy)})' if inv.tax_amount else ''}. Allocation reports will be off.")

    # ---------------- dismissals ----------------
    dismissals = {
        (d.invoice_id, d.code): d.note
        for d in InvoiceCheckDismissal.objects.filter(invoice__organization=organization)
    }
    for f in findings:
        key = (f.invoice.id, f.code)
        if key in dismissals:
            f.dismissed = True
            f.dismissal_note = dismissals[key]

    if invoice_ids is not None:
        wanted = set(invoice_ids)
        findings = [f for f in findings if f.invoice.id in wanted]

    findings.sort(key=lambda f: (f.dismissed, SEVERITY_ORDER[f.severity], -(f.amount or 0), -f.invoice.invoice_date.toordinal()))
    return findings


def summarise(findings: List[Finding]) -> Dict:
    """
    Totals for open (not dismissed) findings. The amount at risk per invoice is
    the largest single finding on it, capped at the invoice total, so that one
    invoice flagged by two checks is not counted twice.
    """
    open_findings = [f for f in findings if not f.dismissed]
    per_invoice: Dict[int, Decimal] = {}
    invoice_obj: Dict[int, Invoice] = {}
    for f in open_findings:
        if f.amount:
            per_invoice[f.invoice.id] = max(per_invoice.get(f.invoice.id, Decimal("0")), f.amount)
            invoice_obj[f.invoice.id] = f.invoice

    by_currency: Dict[str, Decimal] = defaultdict(Decimal)
    for inv_id, amt in per_invoice.items():
        inv = invoice_obj[inv_id]
        if inv.total_amount:
            amt = min(amt, inv.total_amount)
        by_currency[(inv.currency or "").upper()] += amt

    return {
        "count": len(open_findings),
        "high": sum(1 for f in open_findings if f.severity == HIGH),
        "medium": sum(1 for f in open_findings if f.severity == MEDIUM),
        "low": sum(1 for f in open_findings if f.severity == LOW),
        "dismissed": len(findings) - len(open_findings),
        "invoices_flagged": len({f.invoice.id for f in open_findings}),
        "at_risk_by_currency": sorted(by_currency.items()),
        "at_risk_total": sum(by_currency.values(), Decimal("0")),
    }
