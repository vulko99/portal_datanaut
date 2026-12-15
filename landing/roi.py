"""
Savings estimate for the public ROI calculator.

The same model runs in the browser (roi_calculator.html) and here, for the
Excel and PDF exports. The server always recomputes from the inputs, so an
export never shows numbers the model did not produce.

Inputs, all in EUR per year:
  * spend on four kinds of recurring spend (software, market data &
    information, mobile & telecom, subscriptions & cloud);
  * number of employees (for the per-employee figure);
  * how licences are tracked today (no central list / spreadsheet / tool).

Exposure = unused licences + the same product bought twice + invoices above
the contracted price. Recovery scenarios take 50 / 70 / 90 % of it.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from io import BytesIO
from pathlib import Path

from django.conf import settings
from django.utils.translation import get_language, gettext as _

# ---------------------------------------------------------------- assumptions

CATEGORIES = [
    # key, unused share, can be bought twice
    ("software", 0.15, True),
    ("data", 0.12, True),
    ("mobile", 0.08, False),
    ("subscriptions", 0.10, True),
]
DUPLICATE_RATE = 0.04      # of spend where the same product is often bought twice
OVERBILLING_RATE = 0.02    # of all spend: invoices above the contracted price
METHOD_FACTOR = {"none": 1.3, "spreadsheet": 1.0, "tool": 0.6}
SCENARIOS = (("conservative", 0.5), ("target", 0.7), ("optimistic", 0.9))
MAX_SPEND = 100_000_000
MAX_EMPLOYEES = 200_000


def category_labels():
    return {
        "software": _("Software & SaaS licences"),
        "data": _("Market data & information"),
        "mobile": _("Mobile & telecom plans"),
        "subscriptions": _("Subscriptions & cloud"),
    }


def method_labels():
    return {
        "none": _("No central list"),
        "spreadsheet": _("Spreadsheet"),
        "tool": _("A dedicated tool"),
    }


def _num(value, default=0, top=None):
    try:
        n = float(str(value).replace(",", "").replace(" ", ""))
    except (TypeError, ValueError):
        return default
    n = max(0.0, n)
    return min(n, top) if top is not None else n


@dataclass
class Estimate:
    company: str
    employees: int
    method: str
    spend: dict
    unused: dict
    duplicates: float
    overbilling: float
    total_spend: float
    exposure: float
    scenarios: dict

    @property
    def target(self):
        return self.scenarios["target"]

    @property
    def share(self):
        return self.exposure / self.total_spend if self.total_spend else 0.0

    @property
    def per_employee(self):
        return self.target / self.employees if self.employees else 0.0


def estimate(data: dict) -> Estimate:
    method = data.get("method") if data.get("method") in METHOD_FACTOR else "spreadsheet"
    factor = METHOD_FACTOR[method]
    spend = {k: round(_num(data.get(f"spend_{k}"), top=MAX_SPEND)) for k, _r, _d in CATEGORIES}
    unused = {k: spend[k] * rate * factor for k, rate, _d in CATEGORIES}
    dup_base = sum(spend[k] for k, _r, dup in CATEGORIES if dup)
    duplicates = dup_base * DUPLICATE_RATE * factor
    total = sum(spend.values())
    overbilling = total * OVERBILLING_RATE * factor
    exposure = sum(unused.values()) + duplicates + overbilling
    return Estimate(
        company=(str(data.get("company") or "").strip()[:120]) or _("Your company"),
        employees=int(_num(data.get("employees"), top=MAX_EMPLOYEES)),
        method=method,
        spend=spend,
        unused=unused,
        duplicates=duplicates,
        overbilling=overbilling,
        total_spend=total,
        exposure=exposure,
        scenarios={name: exposure * rate for name, rate in SCENARIOS},
    )


def eur(value) -> str:
    return "€ " + f"{round(value):,}".replace(",", " ")


def _rows(est: Estimate):
    labels = category_labels()
    rows = []
    for k, rate, _d in CATEGORIES:
        rows.append((_("Unused licences – %(category)s") % {"category": labels[k]}, est.unused[k]))
    rows.append((_("The same product bought twice"), est.duplicates))
    rows.append((_("Invoices above the contracted price"), est.overbilling))
    return rows


def _assumptions(est: Estimate):
    f = METHOD_FACTOR[est.method]
    labels = category_labels()
    lines = [_("Unused share of spend: %(list)s.") % {"list": ", ".join(
        f"{labels[k]} {round(rate * 100)}%" for k, rate, _d in CATEGORIES)}]
    lines.append(_("The same product bought twice: %(p)s%% of software, data and subscription spend.") % {"p": round(DUPLICATE_RATE * 100)})
    lines.append(_("Invoices above the contracted price: %(p)s%% of all spend.") % {"p": round(OVERBILLING_RATE * 100)})
    lines.append(_("Tracking today: %(m)s, so the rates above are multiplied by %(f)s.") % {"m": method_labels()[est.method], "f": f})
    lines.append(_("Recovery scenarios: 50%, 70% and 90% of the exposure."))
    lines.append(_("This is a directional estimate. An assessment of your own contracts, invoices and user lists gives the real figure."))
    return lines


def export_text() -> dict:
    """Translated labels for the browser-side exports of the static website (roi-export.js)."""
    labels = category_labels()
    assumptions = {}
    for method in METHOD_FACTOR:
        probe = estimate({"method": method})
        assumptions[method] = _assumptions(probe)
    return {
        "title": _("DataNaut – savings estimate"),
        "pdf_title": _("Savings estimate"),
        "sheet": _("Estimate")[:31],
        "annual_spend": _("Annual spend"),
        "total": _("Total"),
        "employees": _("Employees"),
        "tracking": _("Tracking today"),
        "leaks": _("Where the money leaks"),
        "unused": _("Unused licences – %(category)s"),
        "dup": _("The same product bought twice"),
        "over": _("Invoices above the contracted price"),
        "exposure": _("Estimated annual exposure"),
        "exposure_line": _("Estimated annual exposure %(amount)s – %(share)s of annual spend"),
        "share": _("Share of annual spend"),
        "recoverable": _("Recoverable in 12 months"),
        "recoverable_target": _("Recoverable in 12 months (target)"),
        "scenarios": {
            "conservative": _("Conservative (50%)"),
            "target": _("Target (70%)"),
            "optimistic": _("Optimistic (90%)"),
        },
        "per_employee": _("Per employee per year (target)"),
        "assumptions_title": _("Assumptions"),
        "assumptions": assumptions,
        "categories": labels,
        "methods": method_labels(),
        "default_company": _("Your company"),
        "contact": settings.PUBLIC_CONTACT_EMAIL,
    }


# ---------------------------------------------------------------- Excel

def to_xlsx(est: Estimate) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = _("Estimate")[:31]
    ws.sheet_view.showGridLines = False
    ws.column_dimensions["A"].width = 62
    ws.column_dimensions["B"].width = 18
    money = '#,##0 "€"'
    bold = Font(bold=True)
    head_fill = PatternFill("solid", fgColor="121212")

    ws["A1"] = _("DataNaut – savings estimate")
    ws["A1"].font = Font(bold=True, size=14)
    ws["A2"] = f"{est.company} · {date.today():%d.%m.%Y}"
    r = 4

    def header(title):
        nonlocal r
        ws.cell(r, 1, title).font = Font(bold=True, color="FFFFFF")
        ws.cell(r, 2).fill = head_fill
        ws.cell(r, 1).fill = head_fill
        r += 1

    def line(label, value, fmt=money, strong=False):
        nonlocal r
        ws.cell(r, 1, label)
        c = ws.cell(r, 2, value)
        c.number_format = fmt
        if strong:
            ws.cell(r, 1).font = bold
            c.font = bold
        r += 1

    header(_("Annual spend"))
    labels = category_labels()
    for k, _rate, _d in CATEGORIES:
        line(labels[k], est.spend[k])
    line(_("Total"), est.total_spend, strong=True)
    line(_("Employees"), est.employees, fmt="#,##0")
    ws.cell(r, 1, _("Tracking today"))
    ws.cell(r, 2, method_labels()[est.method])
    r += 2

    header(_("Where the money leaks"))
    for label, value in _rows(est):
        line(label, round(value))
    line(_("Estimated annual exposure"), round(est.exposure), strong=True)
    line(_("Share of annual spend"), est.share, fmt="0.0%")
    r += 1

    header(_("Recoverable in 12 months"))
    names = {"conservative": _("Conservative (50%)"), "target": _("Target (70%)"), "optimistic": _("Optimistic (90%)")}
    for name, _rate in SCENARIOS:
        line(names[name], round(est.scenarios[name]), strong=(name == "target"))
    if est.employees:
        line(_("Per employee per year (target)"), round(est.per_employee))
    r += 1

    header(_("Assumptions"))
    for text in _assumptions(est):
        c = ws.cell(r, 1, text)
        c.alignment = Alignment(wrap_text=True, vertical="top")
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=2)
        ws.row_dimensions[r].height = 30
        r += 1

    out = BytesIO()
    wb.save(out)
    return out.getvalue()


# ---------------------------------------------------------------- PDF

FONT_DIR = Path(__file__).resolve().parent / "fonts"


def _fonts():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    if "DN" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("DN", str(FONT_DIR / "DejaVuSans.ttf")))
        pdfmetrics.registerFont(TTFont("DN-Bold", str(FONT_DIR / "DejaVuSans-Bold.ttf")))


def to_pdf(est: Estimate) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.pdfbase.pdfmetrics import stringWidth
    from reportlab.pdfgen import canvas

    _fonts()
    buf = BytesIO()
    pdf = canvas.Canvas(buf, pagesize=A4)
    w, h = A4
    mx = 20 * mm
    right = w - mx
    y = h - 22 * mm
    ink = colors.HexColor("#121212")
    mute = colors.HexColor("#5f6368")
    red = colors.HexColor("#e3120b")

    def text(s, size=10, font="DN", color=ink, x=mx):
        pdf.setFont(font, size)
        pdf.setFillColor(color)
        pdf.drawString(x, y, s)

    def wrap(s, size=9.5, color=ink, width=None):
        nonlocal y
        width = width or (right - mx)
        words, cur = s.split(), ""
        for word in words:
            cand = f"{cur} {word}".strip()
            if stringWidth(cand, "DN", size) > width and cur:
                text(cur, size, color=color)
                y -= size * 1.45
                cur = word
            else:
                cur = cand
        if cur:
            text(cur, size, color=color)
            y -= size * 1.45

    def row(label, value, strong=False):
        nonlocal y
        font = "DN-Bold" if strong else "DN"
        text(label, 10, font)
        pdf.setFont(font, 10)
        pdf.drawRightString(right, y, value)
        y -= 4 * mm
        pdf.setStrokeColor(colors.HexColor("#e2e4e7"))
        pdf.setLineWidth(0.5)
        pdf.line(mx, y + 2.2 * mm, right, y + 2.2 * mm)
        y -= 2.5 * mm

    def section(title):
        nonlocal y
        y -= 4 * mm
        text(title, 12, "DN-Bold")
        y -= 7 * mm

    pdf.setTitle("DataNaut")
    pdf.setFillColor(red)
    pdf.rect(mx, y + 1 * mm, 3 * mm, 3 * mm, fill=1, stroke=0)
    text("DataNaut", 11, "DN-Bold", x=mx + 5 * mm)
    y -= 12 * mm
    text(_("Savings estimate"), 20, "DN-Bold")
    y -= 7 * mm
    text(f"{est.company} · {date.today():%d.%m.%Y}", 10, color=mute)
    y -= 12 * mm

    # headline box
    pdf.setFillColor(ink)
    pdf.rect(mx, y - 18 * mm, right - mx, 24 * mm, fill=1, stroke=0)
    pdf.setFillColor(red)
    pdf.rect(mx, y - 18 * mm, 2.5 * mm, 24 * mm, fill=1, stroke=0)
    text(_("Recoverable in 12 months (target)"), 10, color=colors.HexColor("#c9ccd0"), x=mx + 8 * mm)
    y -= 11 * mm
    text(eur(est.target), 22, "DN-Bold", color=colors.white, x=mx + 8 * mm)
    y -= 5.5 * mm
    share = f"{est.share * 100:.1f}%"
    if (get_language() or "").startswith(("bg", "de")):
        share = share.replace(".", ",")
    text(_("Estimated annual exposure %(amount)s – %(share)s of annual spend") % {"amount": eur(est.exposure), "share": share},
         9, color=colors.HexColor("#c9ccd0"), x=mx + 8 * mm)
    y -= 14 * mm

    section(_("Annual spend"))
    labels = category_labels()
    for k, _rate, _d in CATEGORIES:
        row(labels[k], eur(est.spend[k]))
    row(_("Total"), eur(est.total_spend), strong=True)

    section(_("Where the money leaks"))
    for label, value in _rows(est):
        row(label, eur(value))
    row(_("Estimated annual exposure"), eur(est.exposure), strong=True)

    section(_("Recoverable in 12 months"))
    names = {"conservative": _("Conservative (50%)"), "target": _("Target (70%)"), "optimistic": _("Optimistic (90%)")}
    for name, _rate in SCENARIOS:
        row(names[name], eur(est.scenarios[name]), strong=(name == "target"))
    if est.employees:
        row(_("Per employee per year (target)"), eur(est.per_employee))

    section(_("Assumptions"))
    for line in _assumptions(est):
        wrap("– " + line, 9, color=mute)

    pdf.setFont("DN", 8)
    pdf.setFillColor(mute)
    pdf.drawString(mx, 12 * mm, f"DataNaut · {settings.PUBLIC_CONTACT_EMAIL}")
    pdf.showPage()
    pdf.save()
    return buf.getvalue()
