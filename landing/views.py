from io import BytesIO
import json
from pathlib import Path
from datetime import datetime

from django.conf import settings
from django.core.mail import send_mail
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_noop
import logging

from .models import ContactRequest

# Bump when the wording of the consent checkbox or the privacy policy changes.
CONSENT_VERSION = "privacy-2026-12-14"

logger = logging.getLogger(__name__)

# Labels of ContactRequest.PERSONA_CHOICES, marked here so makemessages picks them up;
# contact.html translates them with {% trans label %}.
PERSONA_LABELS = [
    gettext_noop("Trading / dealing desks"),
    gettext_noop("CFO / finance"),
    gettext_noop("Investor / board"),
    gettext_noop("Other / not specified"),
]

from . import roi


def home(request):
    return render(request, "landing/home.html")


def demo(request):
    return render(request, "landing/demo.html")


def pricing(request):
    return render(request, "landing/pricing.html")


def about(request):
    return render(request, "landing/about.html")


def roi_calculator(request):
    return render(request, "landing/roi_calculator.html", {
        "categories": [(k, roi.category_labels()[k], round(rate * 100)) for k, rate, _d in roi.CATEGORIES],
        "methods": roi.method_labels(),
        "factors": roi.METHOD_FACTOR,
        "dup_rate": roi.DUPLICATE_RATE,
        "over_rate": roi.OVERBILLING_RATE,
        "export_text": roi.export_text(),
        "js_text": {
            "unused": _("Unused licences – %(category)s"),
            "exposure": _("Estimated annual exposure %(amount)s – %(share)s of annual spend"),
        },
    })


def contact(request):
    """
    Request demo / assessment form.
    Every valid request is stored as a ContactRequest (visible in Django admin)
    and an email notification is sent to CONTACT_NOTIFY_EMAIL.
    """
    if request.GET.get("sent") == "1":
        return render(request, "landing/contact.html", {"success": True})

    data = {}
    errors = {}

    if request.method == "POST":
        data = {k: request.POST.get(k, "").strip() for k in ("name", "company", "role", "email", "persona", "message")}
        data["consent"] = bool(request.POST.get("consent"))
        data["marketing"] = bool(request.POST.get("marketing"))

        # simple honeypot: real visitors never see or fill this field
        if request.POST.get("website", "").strip():
            return redirect(f"{request.path}?sent=1")

        if not data["name"]:
            errors["name"] = _("Please enter your name.")
        if not data["company"]:
            errors["company"] = _("Please enter your company.")
        try:
            validate_email(data["email"])
        except ValidationError:
            errors["email"] = _("Please enter a valid work email.")
        if not request.POST.get("consent"):
            errors["consent"] = _("Please confirm that you have read the Privacy Policy.")
        valid_personas = {c[0] for c in ContactRequest.PERSONA_CHOICES}
        if data["persona"] not in valid_personas:
            data["persona"] = ContactRequest.PERSONA_OTHER

        if not errors:
            lead = ContactRequest.objects.create(
                name=data["name"][:200],
                company=data["company"][:200],
                role=data["role"][:200],
                email=data["email"],
                message=data["message"][:5000],
                persona=data["persona"],
                source="website",
                consent_at=timezone.now(),
                consent_version=f"{CONSENT_VERSION}/{request.LANGUAGE_CODE}",
                marketing_opt_in=data["marketing"],
            )
            body = (
                f"Name: {lead.name}\n"
                f"Company: {lead.company}\n"
                f"Role: {lead.role}\n"
                f"Email: {lead.email}\n"
                f"Persona: {lead.get_persona_display()}\n"
                f"Product updates: {'yes' if lead.marketing_opt_in else 'no'}\n\n"
                f"Message:\n{lead.message}\n"
            )
            try:
                send_mail(
                    f"[DataNaut] {lead.name} – {lead.company}",
                    body,
                    settings.DEFAULT_FROM_EMAIL,
                    [settings.CONTACT_NOTIFY_EMAIL],
                    fail_silently=False,
                )
            except Exception:  # the lead is already saved; never lose it because of SMTP
                logger.exception("Contact notification email failed for lead %s", lead.pk)
            return redirect(f"{request.path}?sent=1")

    return render(request, "landing/contact.html", {
        "success": False,
        "data": data,
        "errors": errors,
        "persona_choices": ContactRequest.PERSONA_CHOICES,
    })


def privacy(request):
    return render(request, "landing/privacy.html")


def terms(request):
    return render(request, "landing/terms.html")


def dpa(request):
    return render(request, "landing/dpa.html")


def security_overview(request):
    return render(request, "landing/security.html")


def security_txt_body(base: str) -> str:
    """RFC 9116 contact file; `base` is the public address of the website."""
    from datetime import timedelta
    expires = (timezone.now() + timedelta(days=365)).replace(microsecond=0)
    return (
        f"Contact: mailto:{settings.PUBLIC_CONTACT_EMAIL}\n"
        f"Expires: {expires.strftime('%Y-%m-%dT%H:%M:%SZ')}\n"
        "Preferred-Languages: en, bg\n"
        f"Policy: {base}/en/security/\n"
        f"Canonical: {base}/.well-known/security.txt\n"
    )


def security_txt(request):
    """RFC 9116 contact file for security researchers: /.well-known/security.txt"""
    body = security_txt_body(f"{request.scheme}://{request.get_host()}")
    return HttpResponse(body, content_type="text/plain; charset=utf-8")


def not_found_static(request):
    """404 page of the static website (export_static only; not routed in Django)."""
    return render(request, "landing/404.html", status=404)


def industries(request):
    return render(request, "landing/industries.html")


def for_trading_desks(request):
    return render(request, "landing/for_trading_desks.html")


def for_cfo(request):
    return render(request, "landing/for_cfo.html")


def for_investors(request):
    return render(request, "landing/for_investors.html")


def how_it_works(request):
    return render(request, "landing/how_it_works.html")


def _roi_input(request):
    try:
        data = json.loads(request.body.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        data = {}
    return roi.estimate(data if isinstance(data, dict) else {})


@require_POST
def export_report_pdf(request):
    response = HttpResponse(roi.to_pdf(_roi_input(request)), content_type="application/pdf")
    response["Content-Disposition"] = 'attachment; filename="datanaut-savings-estimate.pdf"'
    return response


@require_POST
def export_report_xlsx(request):
    response = HttpResponse(
        roi.to_xlsx(_roi_input(request)),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = 'attachment; filename="datanaut-savings-estimate.xlsx"'
    return response
