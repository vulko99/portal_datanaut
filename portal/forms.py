# portal/forms.py
from django import forms

from .models import Contract, Invoice, Vendor


class DateInput(forms.DateInput):
    input_type = "date"


def _bootstrapize_fields(form: forms.Form) -> None:
    """
    Apply consistent Bootstrap classes to all fields in a form,
    without changing templates/design structure.
    """
    for name, field in form.fields.items():
        w = field.widget

        existing = w.attrs.get("class", "").strip()

        if isinstance(w, (forms.Select, forms.SelectMultiple)):
            base = "form-select form-select-sm"
        else:
            base = "form-control form-control-sm"

        w.attrs["class"] = (existing + " " + base).strip()

        if isinstance(w, forms.TextInput) and not w.attrs.get("placeholder"):
            w.attrs["placeholder"] = ""
        if isinstance(w, forms.NumberInput) and not w.attrs.get("placeholder"):
            w.attrs["placeholder"] = ""


# ---------- CONTRACT UPLOAD ----------

# ---------- UPLOADED FILES ----------
# Only document and image formats are accepted. HTML, SVG and scripts are
# refused because a browser could run them under the portal's address.
ALLOWED_UPLOAD_EXTENSIONS = {
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".csv", ".txt",
    ".msg", ".eml", ".png", ".jpg", ".jpeg", ".zip",
}
MAX_UPLOAD_BYTES = 20 * 1024 * 1024  # 20 MB


def validate_upload(f):
    """Raise ValidationError for a file type or size the portal does not accept."""
    if not f:
        return
    import os
    ext = os.path.splitext(f.name or "")[1].lower()
    if ext not in ALLOWED_UPLOAD_EXTENSIONS:
        raise forms.ValidationError(
            "This file type is not accepted. Upload PDF, Word, Excel, CSV, e-mail (.msg/.eml), image or ZIP."
        )
    if f.size and f.size > MAX_UPLOAD_BYTES:
        raise forms.ValidationError("The file is larger than 20 MB.")
    if not _content_matches(f, ext):
        raise forms.ValidationError(
            "The file content does not match its type (%s). Save it again in the right format and upload it." % ext
        )


_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"   # .doc, .xls, .msg
_ZIP = (b"PK\x03\x04", b"PK\x05\x06")          # .docx, .xlsx, .zip
_SIGNATURES = {
    ".pdf": (b"%PDF-",),
    ".doc": (_OLE,), ".xls": (_OLE,), ".msg": (_OLE,),
    ".docx": _ZIP, ".xlsx": _ZIP, ".zip": _ZIP,
    ".png": (b"\x89PNG\r\n\x1a\n",),
    ".jpg": (b"\xff\xd8\xff",), ".jpeg": (b"\xff\xd8\xff",),
}
_TEXT_TYPES = {".csv", ".txt", ".eml"}


def _content_matches(f, ext) -> bool:
    """Check the first bytes, so a renamed executable or HTML page is refused."""
    try:
        pos = f.tell()
    except Exception:
        pos = 0
    try:
        f.seek(0)
        head = f.read(4096) or b""
    finally:
        try:
            f.seek(pos)
        except Exception:
            pass
    if isinstance(head, str):
        head = head.encode("utf-8", "replace")
    if ext in _SIGNATURES:
        return head.startswith(_SIGNATURES[ext])
    if ext in _TEXT_TYPES:
        if b"\x00" in head and not head.startswith((b"\xff\xfe", b"\xfe\xff")):
            return False  # binary content (UTF-16 text with a BOM is fine)
        lowered = head.lstrip()[:200].lower()
        return not lowered.startswith((b"<!doctype html", b"<html", b"<script", b"mz"))
    return True


class ContractUploadForm(forms.ModelForm):
    class Meta:
        model = Contract
        fields = [
            "vendor",
            "contract_name",
            "contract_id",
            "contract_type",
            "entity",
            "annual_value",
            "currency",
            "start_date",
            "end_date",
            "renewal_date",
            # NEW:
            "notice_period_days",
            "notice_date",
            "file",
        ]
        widgets = {
            "start_date": DateInput(),
            "end_date": DateInput(),
            "renewal_date": DateInput(),
            # NEW:
            "notice_date": DateInput(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _bootstrapize_fields(self)

        self.fields["vendor"].queryset = Vendor.objects.order_by("name")

        # Optional UX: keep empty option for notice_period_days (since field is nullable)
        if "notice_period_days" in self.fields:
            self.fields["notice_period_days"].required = False

        if "notice_date" in self.fields:
            self.fields["notice_date"].required = False

    def clean(self):
        cleaned = super().clean()

        end_date = cleaned.get("end_date")
        notice_period_days = cleaned.get("notice_period_days")
        notice_date = cleaned.get("notice_date")

        start_date = cleaned.get("start_date")
        if start_date and end_date and end_date < start_date:
            self.add_error("end_date", "End date must be on or after Start date.")

        annual_value = cleaned.get("annual_value")
        if annual_value is not None and annual_value < 0:
            self.add_error("annual_value", "Annual value cannot be negative.")

        # Rule: if notice_date is set, must have end_date
        if notice_date and not end_date:
            self.add_error("notice_date", "Notice date requires End date to be set.")

        # Rule: notice_date must be <= end_date
        if notice_date and end_date and notice_date > end_date:
            self.add_error("notice_date", "Notice date must be on or before End date.")

        # Optional: if both are present, allow manual override (no error)
        # Optional: if notice_period_days set but end_date missing -> no hard error (user may fill later)
        # If you want to enforce end_date when notice_period_days is selected, uncomment:
        # if notice_period_days and not end_date:
        #     self.add_error("end_date", "End date is required when Notice period is set.")

        return cleaned

    def clean_file(self):
        f = self.cleaned_data.get("file")
        if f and not hasattr(f, "url"):  # a new upload, not the stored file
            validate_upload(f)
        return f

    def save(self, owner, uploaded_by, commit=True):
        obj = super().save(commit=False)
        obj.owner = owner
        obj.uploaded_by = uploaded_by
        if commit:
            obj.save()
            self.save_m2m()
        return obj


# ---------- INVOICE UPLOAD ----------

class InvoiceUploadForm(forms.ModelForm):
    class Meta:
        model = Invoice
        fields = [
            "vendor",
            "contract",
            "invoice_number",
            "invoice_date",
            "currency",
            "total_amount",
            "tax_amount",
            "period_start",
            "period_end",
            "file",
        ]
        widgets = {
            "invoice_date": DateInput(),
            "period_start": DateInput(),
            "period_end": DateInput(),
        }

    def __init__(self, *args, organization=None, **kwargs):
        super().__init__(*args, **kwargs)
        _bootstrapize_fields(self)

        # Only contracts of the user's own organization can be linked.
        contracts = Contract.objects.select_related("vendor").order_by("vendor__name", "contract_name")
        self.fields["contract"].queryset = (
            contracts.filter(organization=organization) if organization is not None else contracts.none()
        )
        self.fields["vendor"].queryset = Vendor.objects.order_by("name")

        # Helpful placeholders (keeps design; only UX)
        self.fields["invoice_number"].widget.attrs.setdefault("placeholder", "Invoice number…")
        self.fields["currency"].widget.attrs.setdefault("placeholder", "e.g. USD, EUR, GBP")
        self.fields["total_amount"].widget.attrs.setdefault("placeholder", "0.00")
        self.fields["tax_amount"].widget.attrs.setdefault("placeholder", "0.00")

    def clean_file(self):
        f = self.cleaned_data.get("file")
        if f and not hasattr(f, "url"):
            validate_upload(f)
        return f

    def clean(self):
        cleaned = super().clean()
        contract, vendor = cleaned.get("contract"), cleaned.get("vendor")
        if contract and vendor and contract.vendor_id != vendor.pk:
            self.add_error("contract", f"This contract belongs to {contract.vendor.name}, not {vendor.name}.")
        ps, pe = cleaned.get("period_start"), cleaned.get("period_end")
        if ps and pe and pe < ps:
            self.add_error("period_end", "Period end must be on or after Period start.")
        return cleaned

    def save(self, owner, commit=True):
        obj = super().save(commit=False)
        obj.owner = owner
        if commit:
            obj.save()
            self.save_m2m()
        return obj


# ---------- VENDOR CREATE (PORTAL) ----------

class VendorCreateForm(forms.ModelForm):
    class Meta:
        model = Vendor
        fields = [
            "name",
            "vendor_type",
            "tags",
            "primary_contact_name",
            "primary_contact_email",
            "website",
            "notes",
        ]
        widgets = {
            "name": forms.TextInput(attrs={
                "class": "form-control form-control-sm",
                "placeholder": "e.g. Northwind Data, Meridian Feeds…",
            }),
            "vendor_type": forms.Select(attrs={
                "class": "form-select form-select-sm",
            }),
            "tags": forms.TextInput(attrs={
                "class": "form-control form-control-sm",
                "placeholder": "Comma-separated (e.g. Tier1, FX, EMEA)",
            }),
            "primary_contact_name": forms.TextInput(attrs={
                "class": "form-control form-control-sm",
                "placeholder": "Name…",
            }),
            "primary_contact_email": forms.EmailInput(attrs={
                "class": "form-control form-control-sm",
                "placeholder": "email@company.com",
            }),
            "website": forms.URLInput(attrs={
                "class": "form-control form-control-sm",
                "placeholder": "https://vendor.com",
            }),
            "notes": forms.Textarea(attrs={
                "class": "form-control form-control-sm",
                "placeholder": "Commercial focus, coverage, strategic notes…",
                "rows": 2,
            }),
        }

    def clean_name(self):
        name = (self.cleaned_data.get("name") or "").strip()
        qs = Vendor.objects.filter(name__iexact=name)
        if self.instance and self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if name and qs.exists():
            raise forms.ValidationError(f"A vendor named '{qs.first().name}' already exists.")
        return name

