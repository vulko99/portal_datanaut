# portal/views_exchanges.py
"""Exchange entitlements and monthly exchange declarations."""
from __future__ import annotations

import io
import os
from datetime import date, timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from functools import wraps

from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from .declarations import (
    IMPORT_HEADERS, compute, import_entitlements, month_overview, parse_month, previous_month, snapshot,
)
from .models import Exchange, ExchangeDeclaration, ExchangeEntitlement, Vendor


def _audit(request, object_type, object_id, description, action="update"):
    from .views import _audit_log_event
    _audit_log_event(request=request, object_type=object_type, object_id=object_id, action=action, description=description)


def trading_only(view):
    """Exchange declarations are a module for trading firms; hidden when the client has it off."""
    @wraps(view)
    def inner(request, *args, **kwargs):
        org = getattr(request, "organization", None)
        if org is not None and not org.trading_features:
            raise Http404("Exchange declarations are not enabled for this organization.")
        return view(request, *args, **kwargs)
    return inner


def _back(month):
    return redirect(f"{reverse('portal:exchange_declarations')}?month={month:%Y-%m}")


@login_required
@trading_only
def exchange_declarations(request):
    month = parse_month(request.GET.get("month") or request.POST.get("month"))

    if request.method == "POST":
        action = request.POST.get("action")
        exchange = get_object_or_404(Exchange, pk=request.POST.get("exchange_id") or 0)
        if action == "submit":
            res = compute(exchange, month)
            try:
                with transaction.atomic():
                    decl = ExchangeDeclaration.objects.create(
                        exchange=exchange, month=month, total_users=res["total_users"], data=snapshot(res),
                        submitted_by=request.user, reference=(request.POST.get("reference") or "")[:255],
                    )
            except IntegrityError:
                messages.error(request, f"{exchange.code} {month:%B %Y} is already marked as submitted.")
                return _back(month)
            _audit(request, "ExchangeDeclaration", decl.pk,
                   f"Marked {exchange.code} declaration for {month:%B %Y} as submitted: {res['total_users']} users.", action="create")
            messages.success(request, f"{exchange.code} {month:%B %Y} marked as submitted ({res['total_users']} users). The user list is kept as evidence.")
        elif action == "reopen":
            decl = ExchangeDeclaration.objects.filter(exchange=exchange, month=month).first()
            if decl:
                decl.delete()
                _audit(request, "ExchangeDeclaration", exchange.pk,
                       f"Reopened {exchange.code} declaration for {month:%B %Y}.", action="delete")
                messages.success(request, f"{exchange.code} {month:%B %Y} reopened.")
        return _back(month)

    overview = month_overview(month)
    return render(request, "portal/exchange_declarations.html", {
        "month": month,
        "prev_month": previous_month(month),
        "next_month": (month.replace(day=28) + timedelta(days=4)).replace(day=1),
        "overview": overview,
        "warnings": [w for o in overview for w in o["warnings"]],
    })


@login_required
@trading_only
def exchange_declaration_export(request):
    import openpyxl
    from openpyxl.styles import Font

    month = parse_month(request.GET.get("month"))
    overview = month_overview(month)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Summary"
    org = getattr(request, "organization", None)
    ws.append([f"Exchange declarations – {month:%B %Y}" + (f" – {org.name}" if org else "")])
    ws["A1"].font = Font(bold=True, size=13)
    ws.append([])
    ws.append(["Exchange", "Code", "Users", "Categories", "By platform", "New this month", "Ended", "Status"])
    for c in ws[3]:
        c.font = Font(bold=True)
    for o in overview:
        d = o["declaration"]
        ws.append([
            o["exchange"].name, o["exchange"].code, o["total_users"],
            "; ".join(f"{k}: {v}" for k, v in o["categories"]),
            "; ".join(f"{k}: {v}" for k, v in o["by_vendor"]),
            ", ".join(o["added"]), ", ".join(o["removed"]),
            f"Submitted {d.submitted_at:%Y-%m-%d}" if d else "Draft",
        ])
    for o in overview:
        sh = wb.create_sheet(o["exchange"].code[:31] or "Exchange")
        sh.append(["Username", "Name", "E-mail", "Platform(s)", "Category", "Access from", "Access until"])
        for c in sh[1]:
            c.font = Font(bold=True)
        for r in o["users"]:
            sh.append([r["username"], r["name"], r["email"], ", ".join(r["vendors"]), ", ".join(r["categories"]),
                       r["start"], r["end"]])
    for sheet in wb.worksheets:
        for col in sheet.columns:
            width = max((len(str(c.value)) for c in col if c.value is not None), default=8)
            sheet.column_dimensions[col[0].column_letter].width = min(max(width + 2, 10), 60)
    buf = io.BytesIO()
    wb.save(buf)
    resp = HttpResponse(buf.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = f'attachment; filename="exchange_declarations_{month:%Y_%m}.xlsx"'
    return resp


@login_required
@trading_only
def exchange_entitlements(request):
    from .views import org_users

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "add_exchange":
            name = (request.POST.get("name") or "").strip()
            code = (request.POST.get("code") or "").strip().upper()
            if not name or not code:
                messages.error(request, "Enter the exchange name and code.")
            elif Exchange.objects.filter(code__iexact=code).exists():
                messages.error(request, f"Exchange code {code} already exists.")
            else:
                ex = Exchange.objects.create(name=name[:255], code=code[:30], notes=(request.POST.get("notes") or "").strip())
                _audit(request, "Exchange", ex.pk, f"Added exchange {ex}.", action="create")
                messages.success(request, f"Exchange {ex} added.")
        elif action == "add":
            from .usage import _date
            user = org_users().filter(pk=request.POST.get("user") or 0).first()
            exchange = Exchange.objects.filter(pk=request.POST.get("exchange") or 0).first()
            vendor = Vendor.objects.filter(pk=request.POST.get("vendor") or 0).first()
            start, end = _date(request.POST.get("start_date")), _date(request.POST.get("end_date"))
            if not (user and exchange and vendor and start):
                messages.error(request, "Choose user, exchange, platform and start date.")
            elif end and end < start:
                messages.error(request, "The end date is before the start date.")
            else:
                e = ExchangeEntitlement.objects.create(
                    user=user, exchange=exchange, vendor=vendor, start_date=start, end_date=end,
                    subscriber_type=request.POST.get("subscriber_type") if request.POST.get("subscriber_type") in dict(ExchangeEntitlement.SUBSCRIBER_CHOICES) else ExchangeEntitlement.PROFESSIONAL,
                    use_type=request.POST.get("use_type") if request.POST.get("use_type") in dict(ExchangeEntitlement.USE_CHOICES) else ExchangeEntitlement.DISPLAY,
                    created_by=request.user,
                )
                _audit(request, "ExchangeEntitlement", e.pk, f"Added {e} from {start}.", action="create")
                messages.success(request, f"Added: {e}.")
        elif action == "end":
            from .usage import _date
            e = get_object_or_404(ExchangeEntitlement, pk=request.POST.get("entitlement_id") or 0)
            end = _date(request.POST.get("end_date")) or date.today()
            if end < e.start_date:
                messages.error(request, "The end date is before the start date.")
            else:
                e.end_date = end
                e.save(update_fields=["end_date"])
                _audit(request, "ExchangeEntitlement", e.pk, f"Ended {e} on {end}.")
                messages.success(request, f"Ended: {e} on {end:%d %b %Y}.")
        elif action == "import":
            f = request.FILES.get("file")
            if not f or os.path.splitext(f.name or "")[1].lower() not in (".csv", ".txt", ".xlsx", ".xlsm") or f.size > 20 * 1024 * 1024:
                messages.error(request, "Upload a CSV or Excel file (max 20 MB).")
            else:
                try:
                    res = import_entitlements(organization=request.organization, data=f.read(), file_name=f.name, created_by=request.user)
                except ValueError as exc:
                    messages.error(request, str(exc))
                except Exception:
                    messages.error(request, "The file could not be read. Save it as CSV or .xlsx and try again.")
                else:
                    _audit(request, "ExchangeEntitlement", 0, f"Imported exchange entitlements from '{f.name}': {res['created']} added.", action="create")
                    messages.success(request, f"Import done: {res['created']} added.")
                    if res["new_exchanges"]:
                        messages.info(request, "New exchanges created: " + ", ".join(res["new_exchanges"]) + ". Give them full names below.")
                    for err in res["errors"][:10]:
                        messages.warning(request, err)
                    if len(res["errors"]) > 10:
                        messages.warning(request, f"… and {len(res['errors']) - 10} more rows skipped.")
        return redirect(request.get_full_path())

    show_ended = request.GET.get("ended") == "1"
    ents = ExchangeEntitlement.objects.select_related("user", "exchange", "vendor")
    if not show_ended:
        from django.db.models import Q
        ents = ents.filter(Q(end_date__isnull=True) | Q(end_date__gte=date.today()))
    ex_filter = request.GET.get("exchange")
    if ex_filter and ex_filter.isdigit():
        ents = ents.filter(exchange_id=int(ex_filter))
    return render(request, "portal/exchange_entitlements.html", {
        "entitlements": ents[:1000],
        "exchanges": Exchange.objects.all(),
        "vendors": Vendor.objects.order_by("name"),
        "users": org_users().filter(is_active=True).order_by("username"),
        "subscriber_choices": ExchangeEntitlement.SUBSCRIBER_CHOICES,
        "use_choices": ExchangeEntitlement.USE_CHOICES,
        "show_ended": show_ended,
        "ex_filter": int(ex_filter) if ex_filter and ex_filter.isdigit() else None,
        "import_headers": IMPORT_HEADERS,
        "today": date.today(),
    })


@login_required
@trading_only
def exchange_import_template(request):
    body = ",".join(IMPORT_HEADERS) + "\r\nanna.petrova@meridian.example,NWX,Northwind Data,Professional,Display,2026-01-01,\r\n"
    resp = HttpResponse(body, content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = 'attachment; filename="exchange_entitlements_template.csv"'
    return resp
