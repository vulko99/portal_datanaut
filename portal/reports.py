"""
Reports center: ready-made reports in EUR, each exportable to Excel and CSV.

Every report is built as a plain table (columns + rows + totals) so the page,
the Excel file and the CSV file always show the same numbers.

Scope
  The market data team (Administrators, Editors) and Viewers see the whole
  organization. Department heads see only their departments (the cost
  centers set on their profile): their people, the services those people
  hold, the contracts their departments own or use, and the costs allocated
  to their departments.
"""
from __future__ import annotations

import csv
import io
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from django.db.models import Q
from django.http import HttpResponse
from django.utils import timezone

from .fx import to_eur
from .models import Contract, CostCenter, Invoice, Service, ServiceAssignment, UserProfile
from .reconcile import PER_USER_CATEGORIES

ZERO = Decimal("0")


# ---------- scope ----------

@dataclass
class Scope:
    full: bool
    cost_centers: list = field(default_factory=list)
    user_ids: set = field(default_factory=set)

    @property
    def cc_ids(self) -> set:
        return {cc.pk for cc in self.cost_centers}

    @property
    def label(self) -> str:
        if self.full:
            return "Whole organization"
        if not self.cost_centers:
            return "No departments assigned"
        return ", ".join(f"{cc.code} {cc.name}" for cc in self.cost_centers)

    def users(self, qs):
        return qs if self.full else qs.filter(pk__in=self.user_ids)


def scope_for(request) -> Scope:
    if getattr(request, "portal_role", None) != UserProfile.ROLE_HEAD:
        return Scope(full=True)
    profile = UserProfile.objects.filter(user=request.user).first()
    ccs = list(profile.report_departments.order_by("code")) if profile else []
    user_ids = set(UserProfile.objects.filter(cost_center__in=ccs).values_list("user_id", flat=True))
    return Scope(full=False, cost_centers=ccs, user_ids=user_ids)


# ---------- report structure ----------

@dataclass
class Col:
    key: str
    label: str
    kind: str = "text"      # text | eur | int | date | pct | muted
    web: bool = True        # False: only in the Excel/CSV export


@dataclass
class Report:
    code: str
    title: str
    eyebrow: str
    description: str
    columns: list
    rows: list
    totals: dict | None = None
    notes: list = field(default_factory=list)
    empty: str = "Nothing to show yet."
    filters: dict = field(default_factory=dict)
    summary: list = field(default_factory=list)   # [(label, value, kind)]

    @property
    def web_columns(self) -> list:
        return [c for c in self.columns if c.web]


CATALOG = [
    ("users_cost", "Access cost by user", "Who holds which services and what that costs per year, in EUR."),
    ("services_catalog", "Services & prices", "Every service with its price, how many people hold it and the annual cost."),
    ("contracts_renewals", "Renewals & notice deadlines", "Contracts ordered by the date notice must be given, with annual value in EUR."),
    ("vendor_spend_year", "Spend by vendor and year", "Invoiced spend per vendor per year in EUR, with the change on the year before."),
    ("licence_usage", "Licence usage by user", "Who really uses their licences, from the vendors' usage reports."),
    ("builder", "Report builder", "Pick columns from users, services and access and export your own list."),
]
CODES = {c for c, _, _ in CATALOG}
ALIASES = {"user_activity_timeline": "licence_usage"}


def person_name(user) -> str:
    profile = getattr(user, "profile", None)
    if profile and profile.full_name:
        return profile.full_name
    return user.get_full_name() or user.get_username()


def cc_label(cc) -> str:
    return f"{cc.code} {cc.name}" if cc else ""


def money_text(amount, currency) -> str:
    if amount is None:
        return ""
    return f"{amount:,.2f} {currency or ''}".strip()


# ---------- 1. access cost by user ----------

def users_cost(request, scope: Scope, unit_costs: dict) -> Report:
    assignments = (
        ServiceAssignment.objects
        .filter(user__is_active=True, service__is_active=True)
        .select_related("user__profile__cost_center", "service__vendor")
    )
    if not scope.full:
        assignments = assignments.filter(user_id__in=scope.user_ids)

    per_user: dict = {}
    for a in assignments:
        e = per_user.setdefault(a.user_id, {"user": a.user, "services": [], "cost": ZERO, "unpriced": 0})
        e["services"].append(a.service.name)
        cost = unit_costs.get(a.service_id)
        if cost is None:
            e["unpriced"] += 1
        else:
            e["cost"] += cost

    rows = []
    for e in per_user.values():
        u = e["user"]
        rows.append({
            "username": u.username,
            "name": person_name(u),
            "cost_center": cc_label(getattr(u.profile, "cost_center", None)),
            "count": len(e["services"]),
            "services": ", ".join(sorted(e["services"])),
            "cost": e["cost"],
            "unpriced": e["unpriced"] or "",
        })
    rows.sort(key=lambda r: (-r["cost"], r["username"]))
    unpriced = sum(r["unpriced"] or 0 for r in rows)
    notes = ["Annual cost per licence: the latest invoiced unit price, otherwise the service list price; converted to EUR."]
    if unpriced:
        notes.append(f"{unpriced} licence(s) have no price yet and are not in the totals (column “No price”).")
    return Report(
        code="users_cost", title="Access cost by user", eyebrow="Users",
        description="Active users, the services they hold and the annual cost of those licences.",
        columns=[
            Col("username", "User", web=False), Col("name", "Name"), Col("cost_center", "Cost center", "muted"),
            Col("count", "Services", "int"), Col("services", "Service list", "muted"),
            Col("cost", "Annual cost (EUR)", "eur"), Col("unpriced", "No price", "int"),
        ],
        rows=rows,
        totals={"name": "Total", "username": "Total", "count": sum(r["count"] for r in rows), "cost": sum((r["cost"] for r in rows), ZERO),
                "unpriced": unpriced or ""},
        notes=notes,
        empty="No active users with services in this scope.",
        summary=[("Users", len(rows), "int"), ("Annual cost", sum((r["cost"] for r in rows), ZERO), "eur")],
    )


# ---------- 2. services & prices ----------

def services_catalog(request, scope: Scope, unit_costs: dict) -> Report:
    q = (request.GET.get("q") or "").strip()
    status = (request.GET.get("status") or "active").strip().lower()

    services = Service.objects.select_related("vendor").order_by("vendor__name", "name")
    if q:
        services = services.filter(Q(name__icontains=q) | Q(service_code__icontains=q) | Q(vendor__name__icontains=q))
    if status == "active":
        services = services.filter(is_active=True)
    elif status == "closed":
        services = services.filter(is_active=False)

    holders = ServiceAssignment.objects.filter(user__is_active=True)
    if not scope.full:
        holders = holders.filter(user_id__in=scope.user_ids)
    count_by_service: dict = defaultdict(int)
    for sid in holders.values_list("service_id", flat=True):
        count_by_service[sid] += 1

    rows = []
    for s in services:
        users = count_by_service.get(s.pk, 0)
        if not scope.full and not users:
            continue
        unit = unit_costs.get(s.pk)
        per_user = s.category in PER_USER_CATEGORIES or not s.category
        if unit is None:
            annual = None
        elif per_user:
            annual = unit * users
        else:
            annual = unit if scope.full else None
        rows.append({
            "vendor": s.vendor.name if s.vendor else "",
            "service": s.name,
            "code": s.service_code,
            "category": s.get_category_display() if s.category else "",
            "status": "Active" if s.is_active else "Closed",
            "list_price": money_text(s.list_price, s.default_currency),
            "unit": unit,
            "users": users,
            "annual": annual,
        })
    notes = [
        "Per licence: annual cost in EUR from the latest invoice unit price, otherwise the list price.",
        "Annual cost: per licence × users for licences held per person; shared feeds and index licences count once.",
    ]
    if not scope.full:
        notes.append("Only services held by people in your departments. Shared feeds are split in Cost allocation.")
    return Report(
        code="services_catalog", title="Services & prices", eyebrow="Services",
        description="Every service with its list price, the cost per licence in EUR and how many people hold it.",
        columns=[
            Col("vendor", "Vendor"), Col("service", "Service"), Col("code", "Code", "muted", web=False),
            Col("category", "Category", "muted"), Col("status", "Status", "muted", web=False),
            Col("list_price", "List price", "muted"), Col("unit", "Per licence (EUR/yr)", "eur"),
            Col("users", "Users", "int"), Col("annual", "Annual cost (EUR)", "eur"),
        ],
        rows=rows,
        totals={"vendor": "Total", "users": sum(r["users"] for r in rows),
                "annual": sum((r["annual"] or ZERO for r in rows), ZERO)},
        notes=notes,
        filters={"q": q, "status": status},
        empty="No services match.",
    )


# ---------- 3. renewals & notice deadlines ----------

def contracts_renewals(request, scope: Scope) -> Report:
    show = (request.GET.get("show") or "upcoming").strip().lower()
    today = timezone.localdate()

    contracts = Contract.objects.select_related("vendor", "owning_cost_center").order_by("end_date")
    if not scope.full:
        held = ServiceAssignment.objects.filter(user_id__in=scope.user_ids).values_list("service_id", flat=True)
        contracts = contracts.filter(Q(owning_cost_center_id__in=scope.cc_ids) | Q(related_services__in=held)).distinct()
    if show != "all":
        contracts = contracts.exclude(status__in=[Contract.STATUS_EXPIRED, Contract.STATUS_CANCELLED]) \
                             .filter(Q(end_date__isnull=True) | Q(end_date__gte=today))

    rows = []
    for c in contracts:
        owned = scope.full or c.owning_cost_center_id in scope.cc_ids
        notice = c.effective_notice_date
        renewal = c.renewal_date or c.end_date
        days = (notice - today).days if notice else None
        if c.status in (Contract.STATUS_EXPIRED, Contract.STATUS_CANCELLED) or (c.end_date and c.end_date < today):
            action = "Ended"
        elif notice is None:
            action = "No notice date"
        elif days < 0:
            action = "Notice date passed"
        elif days <= 30:
            action = "Decide now"
        elif days <= 90:
            action = "Plan review"
        else:
            action = "OK"
        rows.append({
            "contract": c.contract_name,
            "contract_id": c.contract_id,
            "vendor": c.vendor.name,
            "owner": cc_label(c.owning_cost_center) if owned or not c.owning_cost_center
                     else f"{cc_label(c.owning_cost_center)} (used by your people)",
            "end": c.end_date,
            "renewal": renewal if renewal != c.end_date else None,
            "notice": notice,
            "days": days,
            "action": action,
            "value": to_eur(c.annual_value, c.currency) if c.annual_value and owned else None,
            "value_orig": money_text(c.annual_value, c.currency) if c.currency and c.currency != "EUR" else "",
            "_sort": (notice or renewal or date.max),
        })
    rows.sort(key=lambda r: (r["action"] == "Ended", r["_sort"]))
    due = [r for r in rows if r["action"] in ("Decide now", "Notice date passed")]
    return Report(
        code="contracts_renewals", title="Renewals & notice deadlines", eyebrow="Contracts",
        description="Contracts ordered by the date notice must be given. Miss it and most market data contracts renew automatically.",
        columns=[
            Col("contract", "Contract"), Col("contract_id", "Contract ID", "muted", web=False), Col("vendor", "Vendor"),
            Col("owner", "Owning cost center", "muted"), Col("notice", "Notice by", "date"),
            Col("days", "Days left", "int"), Col("action", "Action"), Col("end", "Ends", "date"),
            Col("value", "Annual value (EUR)", "eur"), Col("value_orig", "Contract currency", "muted", web=False),
        ],
        rows=rows,
        totals={"contract": "Total", "value": sum((r["value"] or ZERO for r in rows), ZERO)},
        notes=["Notice by: the contract's notice date, otherwise end date minus the notice period.",
               "Decide now: 30 days or less to the notice date. Plan review: 31–90 days."]
              + ([] if scope.full else ["Contracts your departments own, plus contracts for services your people use. "
                                        "Annual value counts only the contracts your departments own."]),
        filters={"show": show},
        empty="No contracts in this scope.",
        summary=[("Contracts", len(rows), "int"), ("Notice due ≤ 30 days", len(due), "int"),
                 ("Annual value", sum((r["value"] or ZERO for r in rows), ZERO), "eur")],
    )


# ---------- 4. spend by vendor and year ----------

def vendor_spend_year(request, scope: Scope) -> Report:
    from .chargeback import allocate

    org = request.organization
    dates = Invoice.objects.filter(organization=org).exclude(invoice_date__isnull=True)
    first = dates.order_by("invoice_date").values_list("invoice_date", flat=True).first()
    last = dates.order_by("-invoice_date").values_list("invoice_date", flat=True).first()
    if not first:
        return Report(code="vendor_spend_year", title="Spend by vendor and year", eyebrow="Spend",
                      description="Invoiced spend per vendor and year in EUR.", columns=[], rows=[],
                      empty="No invoices yet.")
    years = list(range(max(first.year, last.year - 3), last.year + 1))

    spend: dict = defaultdict(lambda: defaultdict(Decimal))
    skipped = []
    for y in years:
        result = allocate(organization=org, start=date(y, 1, 1), end=date(y, 12, 31))
        skipped += result["skipped"]
        for a in result["allocations"]:
            if not scope.full and (a.cost_center is None or a.cost_center.pk not in scope.cc_ids):
                continue
            spend[a.vendor][y] += a.amount

    cols = [Col("vendor", "Vendor")] + [Col(f"y{y}", str(y), "eur") for y in years]
    if len(years) > 1:
        cols.append(Col("change", f"{years[-1]} vs {years[-2]}", "pct"))
    rows = []
    for vendor, by_year in spend.items():
        row = {"vendor": vendor}
        for y in years:
            row[f"y{y}"] = by_year.get(y) or None
        if len(years) > 1:
            prev, cur = by_year.get(years[-2]), by_year.get(years[-1])
            row["change"] = ((cur or ZERO) - prev) / prev * 100 if prev else None
        rows.append(row)
    rows.sort(key=lambda r: -(r.get(f"y{years[-1]}") or ZERO))
    totals = {"vendor": "Total"}
    for y in years:
        totals[f"y{y}"] = sum((r[f"y{y}"] or ZERO for r in rows), ZERO)
    if len(years) > 1 and totals[f"y{years[-2]}"]:
        totals["change"] = (totals[f"y{years[-1]}"] - totals[f"y{years[-2]}"]) / totals[f"y{years[-2]}"] * 100

    notes = ["Invoices by invoice date, net of tax, converted to EUR – the same figures as Cost allocation."]
    if not scope.full:
        notes.append("Only the part of each invoice allocated to your departments.")
    if years[-1] == timezone.localdate().year:
        notes.append(f"{years[-1]} is the year to date.")
    if skipped:
        notes.append(f"{len(skipped)} invoice amount(s) left out: no EUR rate for their currency.")
    return Report(
        code="vendor_spend_year", title="Spend by vendor and year", eyebrow="Spend",
        description="Invoiced spend per vendor per year in EUR, with the change on the year before.",
        columns=cols, rows=rows, totals=totals, notes=notes,
        empty="No spend in this scope.",
    )


# ---------- 5. licence usage by user ----------

def licence_usage(request, scope: Scope, unit_costs: dict) -> Report:
    from .usage import licence_review

    status = (request.GET.get("status") or "all").strip().lower()
    review = licence_review(organization=request.organization, costs=unit_costs)
    labels = (("unused", "Unused"), ("low", "Low use"), ("active", "Active"))

    rows = []
    for key, label in labels:
        if status not in ("all", key):
            continue
        for item in review[key]:
            a = item["assignment"]
            if not scope.full and a.user_id not in scope.user_ids:
                continue
            rec = item["record"]
            rows.append({
                "status": label,
                "username": a.user.username,
                "name": person_name(a.user),
                "cost_center": cc_label(getattr(getattr(a.user, "profile", None), "cost_center", None)),
                "vendor": a.service.vendor.name if a.service.vendor else "",
                "service": a.service.name,
                "last": item["last_active"],
                "days": item["days"],
                "logins": rec.logins if rec else None,
                "report": item["report_date"],
                "cost": item["cost"] if item["named"] else None,
                "reason": item.get("reason", ""),
            })
    order = {label: i for i, (_, label) in enumerate(labels)}
    rows.sort(key=lambda r: (order[r["status"]], -(r["cost"] or ZERO), r["username"]))
    unused_cost = sum((r["cost"] or ZERO for r in rows if r["status"] == "Unused"), ZERO)
    return Report(
        code="licence_usage", title="Licence usage by user", eyebrow="Usage",
        description=(f"Licences compared with the latest usage report from each vendor. Unused: no activity for "
                     f"{review['threshold_days']} days or not in the vendor's report."),
        columns=[
            Col("status", "Status"), Col("username", "User", web=False), Col("name", "Name"),
            Col("cost_center", "Cost center", "muted"), Col("vendor", "Vendor"), Col("service", "Service"),
            Col("last", "Last active", "date"), Col("days", "Days idle", "int"), Col("logins", "Logins", "int"),
            Col("report", "Report date", "date", web=False), Col("cost", "Annual cost (EUR)", "eur"),
            Col("reason", "Why", "muted"),
        ],
        rows=rows,
        totals={"username": "Unused licences", "name": "Unused licences", "cost": unused_cost} if rows else None,
        notes=["Only services with an uploaded vendor usage report (Licence usage → Upload usage report).",
               "Total = annual cost of the unused licences: the saving if they are cancelled."],
        filters={"status": status},
        empty="No usage reports for these licences yet. Upload a vendor usage report under Licence usage.",
        summary=[("Unused", sum(1 for r in rows if r["status"] == "Unused"), "int"),
                 ("Low use", sum(1 for r in rows if r["status"] == "Low use"), "int"),
                 ("Possible saving", unused_cost, "eur")],
    )


def build(code: str, request, scope: Scope) -> Report:
    from .kpi import annual_unit_costs

    unit_costs = annual_unit_costs(organization=request.organization)
    if code == "users_cost":
        return users_cost(request, scope, unit_costs)
    if code == "services_catalog":
        return services_catalog(request, scope, unit_costs)
    if code == "contracts_renewals":
        return contracts_renewals(request, scope)
    if code == "vendor_spend_year":
        return vendor_spend_year(request, scope)
    if code == "licence_usage":
        return licence_usage(request, scope, unit_costs)
    raise KeyError(code)


# ---------- export ----------

def _cell(value, kind):
    if value is None or value == "":
        return None
    if kind in ("eur", "pct") and isinstance(value, Decimal):
        return float(round(value, 2 if kind == "eur" else 1))
    return value


def export_xlsx(report: Report, scope: Scope, organization) -> HttpResponse:
    import openpyxl
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = report.title[:31]
    bold = Font(bold=True)
    ws.append([report.title])
    ws["A1"].font = Font(bold=True, size=13)
    ws.append([f"{organization.name} · {scope.label} · {timezone.localdate():%d %b %Y}"])
    ws.append([])
    header_row = ws.max_row + 1
    ws.append([c.label for c in report.columns])
    for cell in ws[header_row]:
        cell.font = bold
        cell.fill = PatternFill("solid", fgColor="EEEEEE")
    for r in report.rows:
        ws.append([_cell(r.get(c.key), c.kind) for c in report.columns])
    if report.totals:
        ws.append([_cell(report.totals.get(c.key), c.kind) for c in report.columns])
        for cell in ws[ws.max_row]:
            cell.font = bold
    for i, c in enumerate(report.columns, start=1):
        letter = get_column_letter(i)
        fmt = {"eur": "#,##0.00", "pct": '0.0"%"', "date": "dd mmm yyyy", "int": "0"}.get(c.kind)
        if fmt:
            for row in ws.iter_rows(min_row=header_row + 1, min_col=i, max_col=i):
                row[0].number_format = fmt
        width = max([len(c.label)] + [len(str(r.get(c.key) or "")) for r in report.rows[:300]])
        ws.column_dimensions[letter].width = min(max(width + 2, 10), 60)
    ws.freeze_panes = ws.cell(row=header_row + 1, column=1)
    if report.notes:
        ws.append([])
        for n in report.notes:
            ws.append([n])

    bio = io.BytesIO()
    wb.save(bio)
    resp = HttpResponse(bio.getvalue(),
                        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = f'attachment; filename="{_filename(report, "xlsx")}"'
    return resp


def export_csv(report: Report) -> HttpResponse:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([c.label for c in report.columns])

    def fmt(v, kind):
        if v is None:
            return ""
        if isinstance(v, (date, datetime)):
            return v.isoformat()
        if isinstance(v, Decimal):
            return f"{v:.2f}" if kind == "eur" else f"{v:.1f}"
        return v

    for r in report.rows:
        w.writerow([fmt(r.get(c.key), c.kind) for c in report.columns])
    if report.totals:
        w.writerow([fmt(report.totals.get(c.key), c.kind) for c in report.columns])
    resp = HttpResponse("﻿" + buf.getvalue(), content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="{_filename(report, "csv")}"'
    return resp


def _filename(report: Report, ext: str) -> str:
    return f"datanaut_{report.code}_{timezone.localdate():%Y%m%d}.{ext}"
