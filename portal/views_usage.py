# portal/views_usage.py
"""Licence usage: upload vendor usage reports and review unused licences."""
from __future__ import annotations

import os

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from .models import Service, ServiceAssignment, UsageUpload, Vendor
from .usage import import_usage, licence_review

MAX_BYTES = 20 * 1024 * 1024
ALLOWED = (".csv", ".txt", ".xlsx", ".xlsm")


def _audit(request, object_type, object_id, description, action="update"):
    from .views import _audit_log_event
    _audit_log_event(request=request, object_type=object_type, object_id=object_id, action=action, description=description)


@login_required
def licence_usage(request):
    if request.method == "POST" and request.POST.get("action") == "remove_access":
        a = get_object_or_404(ServiceAssignment.objects.select_related("user", "service"), pk=request.POST.get("assignment_id") or 0)
        label = f"{a.user.username} → {a.service}"
        a.delete()
        _audit(request, "ServiceAssignment", a.service_id, f"Removed unused licence {label} (licence usage review).", action="delete")
        messages.success(request, f"Access removed: {label}. Remember to cancel the licence with the vendor.")
        return redirect("portal:licence_usage")

    review = licence_review(organization=request.organization)
    uploads = UsageUpload.objects.select_related("vendor", "uploaded_by").all()[:20]
    return render(request, "portal/licence_usage.html", {"review": review, "uploads": uploads})


@login_required
def licence_usage_upload(request):
    vendors = Vendor.objects.order_by("name")
    services = Service.objects.filter(is_active=True).select_related("vendor").order_by("vendor__name", "name")

    if request.method == "POST":
        f = request.FILES.get("file")
        vendor = vendors.filter(pk=request.POST.get("vendor") or 0).first()
        service = services.filter(pk=request.POST.get("service") or 0).first()
        error = None
        if vendor is None:
            error = "Choose the vendor the report comes from."
        elif service is not None and service.vendor_id != vendor.pk:
            error = "The default service must belong to the chosen vendor."
        elif not f:
            error = "Choose the report file (CSV or Excel)."
        elif os.path.splitext(f.name or "")[1].lower() not in ALLOWED:
            error = "Upload the report as CSV or Excel (.xlsx)."
        elif f.size > MAX_BYTES:
            error = "The file is larger than 20 MB."
        if error:
            messages.error(request, error)
            return redirect("portal:licence_usage_upload")

        from .usage import _date
        try:
            result = import_usage(
                organization=request.organization, vendor=vendor, default_service=service,
                data=f.read(), file_name=f.name,
                period_start=_date(request.POST.get("period_start")),
                period_end=_date(request.POST.get("period_end")),
                uploaded_by=request.user,
            )
        except ValueError as exc:
            messages.error(request, str(exc))
            return redirect("portal:licence_usage_upload")
        except Exception:
            messages.error(request, "The file could not be read. Save it as CSV or .xlsx and try again.")
            return redirect("portal:licence_usage_upload")

        _audit(request, "UsageUpload", result.upload.pk,
               f"Imported {vendor.name} usage report '{f.name}': {result.accounts} accounts, {result.matched} matched to users.",
               action="create")
        msg = f"{vendor.name} usage imported: {result.accounts} account{'s' if result.accounts != 1 else ''}, {result.matched} matched to portal users."
        messages.success(request, msg)
        if result.unknown_products:
            messages.warning(
                request,
                "Products not found under " + vendor.name + ": " + ", ".join(result.unknown_products[:8])
                + ". Add them as services (same name) or pick a default service, then upload again.",
            )
        if result.unmatched_names:
            messages.info(
                request,
                f"{len(result.unmatched_names)} account(s) have no portal user (e.g. {', '.join(result.unmatched_names[:5])}). "
                "They are listed under “Accounts without a portal user”.",
            )
        return redirect("portal:licence_usage")

    return render(request, "portal/licence_usage_upload.html", {
        "vendors": vendors, "services": services,
        "uploads": UsageUpload.objects.select_related("vendor", "default_service", "uploaded_by").all()[:50],
    })


@login_required
@require_POST
def licence_usage_delete(request, pk: int):
    up = get_object_or_404(UsageUpload, pk=pk)
    label = str(up)
    up.delete()
    _audit(request, "UsageUpload", pk, f"Deleted usage report {label}.", action="delete")
    messages.success(request, f"Usage report deleted: {label}.")
    return redirect("portal:licence_usage_upload")


@login_required
def licence_usage_template(request):
    body = (
        "Email,Login ID,Name,Product,Last login,Logins,Hours\r\n"
        "anna.petrova@bank.example,APETROVA1,Anna Petrova,Terminal,2026-11-28,41,63.5\r\n"
    )
    resp = HttpResponse(body, content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = 'attachment; filename="usage_report_template.csv"'
    return resp
