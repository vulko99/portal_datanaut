# portal/views_chargeback.py
"""Cost allocation by cost center (chargeback) – page and Excel export for finance."""
from __future__ import annotations

import io
from datetime import date

from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import render

from .chargeback import allocate
from .declarations import month_end, month_start, parse_month, previous_month


def _quarter_start(d: date) -> date:
    return date(d.year, 3 * ((d.month - 1) // 3) + 1, 1)


def _presets(today: date) -> list[tuple[str, date, date]]:
    lm = previous_month(today)
    q_this = _quarter_start(today)
    q_last = _quarter_start(previous_month(q_this))
    return [
        ("Last month", lm, month_end(lm)),
        ("Last quarter", q_last, month_end(previous_month(q_this))),
        ("Year to date", date(today.year, 1, 1), today),
        ("Last year", date(today.year - 1, 1, 1), date(today.year - 1, 12, 31)),
    ]


def _period(request):
    today = date.today()
    presets = _presets(today)
    if request.GET.get("from") or request.GET.get("to"):
        start = month_start(parse_month(request.GET.get("from"), presets[1][1]))
        end = month_end(parse_month(request.GET.get("to"), start))
        if end < start:
            start, end = month_start(end), month_end(start)
    else:
        _, start, end = presets[1]
    return start, end, presets


@login_required
def chargeback(request):
    start, end, presets = _period(request)
    result = allocate(organization=request.organization, start=start, end=end)
    return render(request, "portal/chargeback.html", {"r": result, "presets": presets})


@login_required
def chargeback_export(request):
    import openpyxl
    from openpyxl.styles import Font

    start, end, _ = _period(request)
    r = allocate(organization=request.organization, start=start, end=end)
    org = getattr(request, "organization", None)
    wb = openpyxl.Workbook()
    bold = Font(bold=True)

    ws = wb.active
    ws.title = "By cost center"
    ws.append([f"Cost allocation {start:%d %b %Y} – {end:%d %b %Y}" + (f" – {org.name}" if org else "") + " (EUR, by invoice date)"])
    ws["A1"].font = Font(bold=True, size=13)
    ws.append([])
    ws.append(["Cost center", "Name", "Business unit", "Amount EUR", "Share %"])
    for c in ws[3]:
        c.font = bold
    for row in r["rows"]:
        cc = row["cost_center"]
        ws.append([cc.code if cc else "UNALLOCATED", cc.name if cc else "", cc.business_unit if cc else "",
                   float(row["total"]), round(float(row["share"]), 1)])
    ws.append(["Total", "", "", float(r["total"]), 100.0 if r["total"] else 0])
    ws.cell(ws.max_row, 1).font = bold

    m = wb.create_sheet("Cost center x vendor")
    m.append(["Cost center"] + r["vendors"] + ["Total"])
    for c in m[1]:
        c.font = bold
    for row in r["rows"]:
        cc = row["cost_center"]
        vend = dict(row["vendors"])
        m.append([cc.code if cc else "UNALLOCATED"] + [float(vend.get(v, 0)) for v in r["vendors"]] + [float(row["total"])])

    d = wb.create_sheet("Detail")
    d.append(["Invoice", "Invoice date", "Vendor", "Service", "Cost center", "Cost center name", "Rule", "Amount EUR", "Note"])
    for c in d[1]:
        c.font = bold
    for a in r["allocations"]:
        d.append([a.invoice.invoice_number, a.invoice.invoice_date, a.vendor, a.service,
                  a.cost_center.code if a.cost_center else "UNALLOCATED", a.cost_center.name if a.cost_center else "",
                  a.method, float(a.amount), a.note])

    for sheet in wb.worksheets:
        for col in sheet.columns:
            width = max((len(str(c.value)) for c in col if c.value is not None and c.row > 1), default=8)
            sheet.column_dimensions[col[0].column_letter].width = min(max(width + 2, 10), 50)
        for row in sheet.iter_rows(min_row=2):
            for c in row:
                if isinstance(c.value, float):
                    c.number_format = "#,##0.00"
    buf = io.BytesIO()
    wb.save(buf)
    resp = HttpResponse(buf.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = f'attachment; filename="cost_allocation_{start:%Y%m}_{end:%Y%m}.xlsx"'
    return resp
