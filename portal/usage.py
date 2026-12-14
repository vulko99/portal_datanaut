# portal/usage.py
"""
Vendor usage reports: import and licence review.

Vendors export usage in their own formats (Bloomberg, LSEG Workspace, FactSet,
S&P, ...). Rather than one parser per vendor, the importer recognises the
usual column names (e-mail, login / UUID, name, product, last login, logins,
hours / minutes), finds the header row even below title lines, and accepts
CSV (comma, semicolon or tab) and Excel.

The review compares the report with the portal's licence assignments:

  * Unused      – assigned, but no activity in the last USAGE_UNUSED_DAYS
                  before the report date, or not in the report at all.
  * Low use     – active, but at most USAGE_LOW_LOGINS logins or
                  USAGE_LOW_MINUTES minutes in the report.
  * Unknown     – accounts in the vendor report that have no matching
                  portal user or no assignment: possibly billed licences
                  nobody manages.

The review covers licences held per person (terminals, analytics, software seats, mobile plans, and
services without a category); shared feeds and index licences are left out.
Only unused named-user licences (terminals, analytics, software, mobile) of active users carry a
saving, priced from the organization's own invoices / list prices
(portal.kpi.annual_unit_costs). Deactivated users are covered by the leaver
KPI, so they are not counted twice.
"""
from __future__ import annotations

import csv
import io
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q

from .models import Service, ServiceAssignment, UsageRecord, UsageUpload, UserProfile
from .reconcile import PER_USER_CATEGORIES

# ---------------------------------------------------------------- columns

COLUMN_SYNONYMS = {
    "email": ["email", "e mail", "email address", "user email", "mail", "e mail address", "user principal name", "upn"],
    "account_id": ["uuid", "login", "login name", "login id", "user id", "userid", "username", "user name id",
                   "account", "account id", "account name", "terminal id", "subscriber id", "user login"],
    "name": ["name", "user", "full name", "display name", "user full name", "subscriber", "subscriber name", "user name"],
    "first_name": ["first name", "firstname", "given name"],
    "last_name": ["last name", "lastname", "surname", "family name"],
    "product": ["product", "service", "application", "app", "package", "entitlement", "product name", "service name", "subscription",
                "assigned products", "licence", "license", "sku", "plan"],
    "last_active": ["last login", "last login date", "last logon", "last access", "last access date", "last activity",
                    "last activity date", "last used", "last seen", "last active", "last usage date", "last login time",
                    "last sign in", "last sign in date", "last sign in date time", "last signin", "last interactive sign in"],
    "logins": ["logins", "login count", "number of logins", "no of logins", "sessions", "session count",
               "number of sessions", "days used", "active days", "days active", "logon count"],
    "minutes": ["minutes", "usage minutes", "time min", "duration min", "minutes used", "total minutes"],
    "hours": ["hours", "usage hours", "time hours", "hours used", "total hours", "duration hours"],
    "date": ["date", "usage date", "period end", "report date", "month", "period"],
}


def _norm(h: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(h or "").lower()).strip()


_LOOKUP = {}
for _field, _names in COLUMN_SYNONYMS.items():
    for _n in _names:
        _LOOKUP.setdefault(_n, _field)


def map_header(cells: list) -> dict[int, str]:
    """Column index -> field for the recognised columns of a header row."""
    out: dict[int, str] = {}
    used = set()
    for i, c in enumerate(cells):
        f = _LOOKUP.get(_norm(c))
        if f and f not in used:
            out[i] = f
            used.add(f)
    return out


def _is_header(mapping: dict[int, str]) -> bool:
    fields = set(mapping.values())
    has_identity = bool(fields & {"email", "account_id", "name", "last_name"})
    has_usage = bool(fields & {"last_active", "logins", "minutes", "hours"})
    return has_identity and has_usage


# ---------------------------------------------------------------- reading

def read_grid(data: bytes, file_name: str) -> list[list]:
    name = (file_name or "").lower()
    if name.endswith((".xlsx", ".xlsm")):
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
        ws = wb.active
        return [list(r) for r in ws.iter_rows(values_only=True)]
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", errors="replace")
    sample = "\n".join(text.splitlines()[:30])
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        delim = dialect.delimiter
    except csv.Error:
        delim = ","
    return [row for row in csv.reader(io.StringIO(text), delimiter=delim)]


def _date(v) -> date | None:
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip()
    if not s or s.lower() in ("never", "n/a", "-", "none", "null"):
        return None
    s = re.split(r"[T ]\d{1,2}:\d{2}", s)[0].strip()
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%d-%m-%Y", "%m/%d/%Y", "%d-%b-%Y", "%d %b %Y",
                "%b %d, %Y", "%b %d %Y", "%d-%b-%y", "%Y/%m/%d", "%Y%m%d", "%b %Y", "%B %Y", "%Y-%m"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _num(v) -> Decimal | None:
    if v is None or v == "":
        return None
    if isinstance(v, (int, float, Decimal)):
        return Decimal(str(v))
    s = str(v).strip().replace(" ", "").replace(" ", "")
    if re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d+)?", s):
        s = s.replace(",", "")
    elif re.fullmatch(r"\d+,\d+", s):
        s = s.replace(",", ".")
    if re.fullmatch(r"\d+:\d{2}(:\d{2})?", s):  # h:mm(:ss)
        parts = [int(p) for p in s.split(":")]
        return Decimal(parts[0]) + Decimal(parts[1]) / 60
    try:
        return Decimal(s)
    except Exception:
        return None


@dataclass
class ParsedRow:
    email: str = ""
    account_id: str = ""
    name: str = ""
    product: str = ""
    last_active: date | None = None
    logins: int | None = None
    minutes: int | None = None
    row_date: date | None = None


def parse_report(data: bytes, file_name: str) -> tuple[list[ParsedRow], dict[int, str]]:
    grid = read_grid(data, file_name)
    header_at, mapping = None, {}
    for i, row in enumerate(grid[:40]):
        m = map_header(row)
        if _is_header(m):
            header_at, mapping = i, m
            break
    if header_at is None:
        raise ValueError(
            "Could not find the columns. The report needs a user column (E-mail, Login / UUID or Name) "
            "and a usage column (Last login, Logins, Hours or Minutes)."
        )

    rows: list[ParsedRow] = []
    for raw in grid[header_at + 1:]:
        if not raw or all(c in (None, "") for c in raw):
            continue
        rec = {f: (raw[i] if i < len(raw) else None) for i, f in mapping.items()}
        text = {k: ("" if v is None else str(v).strip()) for k, v in rec.items()}
        name = text.get("name") or " ".join(p for p in (text.get("first_name"), text.get("last_name")) if p)
        email = text.get("email", "")
        if "@" not in email:
            email = ""
        account_id = text.get("account_id", "")
        if not (email or account_id or name):
            continue
        if _norm(name) in ("total", "grand total", "totals"):
            continue
        minutes = None
        if rec.get("minutes") not in (None, ""):
            n = _num(rec["minutes"])
            minutes = int(n) if n is not None else None
        elif rec.get("hours") not in (None, ""):
            n = _num(rec["hours"])
            minutes = int(n * 60) if n is not None else None
        logins = None
        if rec.get("logins") not in (None, ""):
            n = _num(rec["logins"])
            logins = int(n) if n is not None else None
        rows.append(ParsedRow(
            email=email.lower(), account_id=account_id, name=name, product=text.get("product", ""),
            last_active=_date(rec.get("last_active")), logins=logins, minutes=minutes,
            row_date=_date(rec.get("date")),
        ))
    return rows, mapping


# ---------------------------------------------------------------- matching & import

def _user_index(organization):
    """Lookups for the organization's users: e-mail, username, full name."""
    User = get_user_model()
    users = User.objects.filter(profile__organization=organization)
    by_email, by_username, by_name = {}, {}, defaultdict(list)
    for u in users:
        if u.email:
            by_email[u.email.lower()] = u
        by_username[u.username.lower()] = u
        full = _norm(u.get_full_name())
        if full:
            by_name[full].append(u)
    for p in UserProfile.all_objects.filter(organization=organization).exclude(full_name="").select_related("user"):
        key = _norm(p.full_name)
        if p.user not in by_name[key]:
            by_name[key].append(p.user)
    return by_email, by_username, by_name


def _match_user(row: ParsedRow, index):
    by_email, by_username, by_name = index
    if row.email and row.email in by_email:
        return by_email[row.email]
    aid = row.account_id.lower()
    if aid:
        if aid in by_email:
            return by_email[aid]
        if aid in by_username:
            return by_username[aid]
        local = aid.split("@")[0]
        if local in by_username:
            return by_username[local]
    if row.email and row.email.split("@")[0] in by_username:
        return by_username[row.email.split("@")[0]]
    if row.name:
        cands = by_name.get(_norm(row.name), [])
        if len(cands) == 1:
            return cands[0]
        # "Petrova, Anna" -> "anna petrova"
        if "," in row.name:
            last, _, first = row.name.partition(",")
            cands = by_name.get(_norm(f"{first} {last}"), [])
            if len(cands) == 1:
                return cands[0]
    return None


def _match_service(product: str, vendor, default_service):
    if not product:
        return default_service
    services = list(Service.objects.filter(vendor=vendor))
    p = _norm(product)
    for s in services:
        if _norm(s.name) == p or (s.service_code and _norm(s.service_code) == p):
            return s
    for s in services:
        n = _norm(s.name)
        if n and (n in p or p in n):
            return s
    return default_service


@dataclass
class ImportResult:
    upload: UsageUpload
    rows: int = 0
    accounts: int = 0
    matched: int = 0
    unmatched_names: list = field(default_factory=list)
    unknown_products: list = field(default_factory=list)


@transaction.atomic
def import_usage(*, organization, vendor, default_service, data: bytes, file_name: str,
                 period_start=None, period_end=None, uploaded_by=None) -> ImportResult:
    rows, _ = parse_report(data, file_name)
    if not rows:
        raise ValueError("The report has no data rows.")

    row_dates = [r.row_date for r in rows if r.row_date] + [r.last_active for r in rows if r.last_active]
    if period_end is None:
        period_end = max((r.row_date for r in rows if r.row_date), default=None) or \
            max(row_dates, default=None) or date.today()

    upload = UsageUpload.objects.create(
        organization=organization, vendor=vendor, default_service=default_service, file_name=file_name[:255],
        period_start=period_start, period_end=period_end, uploaded_by=uploaded_by,
    )

    index = _user_index(organization)
    service_cache: dict[str, Any] = {}
    agg: dict[tuple, dict] = {}
    unknown_products = set()
    for r in rows:
        if r.product not in service_cache:
            service_cache[r.product] = _match_service(r.product, vendor, default_service)
        service = service_cache[r.product]
        if service is None and r.product:
            unknown_products.add(r.product)
        user = _match_user(r, index)
        account_key = (user.pk if user else None, r.email or r.account_id.lower() or _norm(r.name))
        key = (service.pk if service else None, r.product if service is None else "", account_key)
        a = agg.get(key)
        if a is None:
            a = agg[key] = {"service": service, "product": r.product if service is None else "", "user": user,
                            "account_id": r.account_id or r.email, "name": r.name,
                            "last_active": None, "logins": None, "minutes": None}
        if r.last_active and (a["last_active"] is None or r.last_active > a["last_active"]):
            a["last_active"] = r.last_active
        for k in ("logins", "minutes"):
            v = getattr(r, k)
            if v is not None:
                a[k] = (a[k] or 0) + v
        # a day row with activity counts as "active that day"
        if r.row_date and ((r.logins or 0) > 0 or (r.minutes or 0) > 0):
            if a["last_active"] is None or r.row_date > a["last_active"]:
                a["last_active"] = r.row_date

    records = []
    matched = 0
    unmatched = []
    for a in agg.values():
        if a["user"] is not None:
            matched += 1
        else:
            unmatched.append(a["name"] or a["account_id"])
        records.append(UsageRecord(
            organization=organization, upload=upload, service=a["service"], product_label=a["product"][:255],
            user=a["user"], account_id=(a["account_id"] or "")[:255], account_name=(a["name"] or "")[:255],
            period_end=period_end, last_active=a["last_active"],
            logins=a["logins"], minutes=a["minutes"],
        ))
    UsageRecord.objects.bulk_create(records)
    upload.rows_read = len(rows)
    upload.rows_matched = matched
    upload.save(update_fields=["rows_read", "rows_matched"])
    return ImportResult(upload=upload, rows=len(rows), accounts=len(records), matched=matched,
                        unmatched_names=sorted(set(unmatched))[:50], unknown_products=sorted(unknown_products))


# ---------------------------------------------------------------- review

def unused_days() -> int:
    return int(getattr(settings, "USAGE_UNUSED_DAYS", 90))


def _is_active(rec: UsageRecord) -> bool:
    return (rec.logins or 0) > 0 or (rec.minutes or 0) > 0


def _activity_date(rec: UsageRecord) -> date | None:
    if rec.last_active:
        return rec.last_active
    if _is_active(rec):
        return rec.period_end
    return None


def licence_review(*, organization, costs: dict | None = None) -> dict:
    """Compare the latest usage report per service with the licence assignments."""
    if costs is None:
        from .kpi import annual_unit_costs
        costs = annual_unit_costs(organization=organization)
    threshold = unused_days()
    low_logins = int(getattr(settings, "USAGE_LOW_LOGINS", 2))
    low_minutes = int(getattr(settings, "USAGE_LOW_MINUTES", 60))

    # latest upload per service = the report that describes the service "now"
    # Only licences held per person: shared feeds, index and connectivity licences
    # do not show up per user in vendor reports and do not get cheaper per user.
    latest_upload: dict[int, UsageUpload] = {}
    per_person = Q(service__category__in=PER_USER_CATEGORIES) | Q(service__category="")
    for rec in (UsageRecord.objects.filter(per_person, organization=organization, service__isnull=False)
                .select_related("upload").order_by("-upload__period_end", "-upload__uploaded_at")):
        latest_upload.setdefault(rec.service_id, rec.upload)

    by_service_user: dict[tuple, UsageRecord] = {}
    unknown = []
    for sid, up in latest_upload.items():
        for rec in UsageRecord.objects.filter(upload=up, service_id=sid).select_related("user", "service__vendor"):
            if rec.user_id is None:
                unknown.append({"record": rec, "reason": "No portal user with this e-mail, login or name"})
                continue
            prev = by_service_user.get((sid, rec.user_id))
            if prev is None or (_activity_date(rec) or date.min) > (_activity_date(prev) or date.min):
                by_service_user[(sid, rec.user_id)] = rec

    assigned = set()
    unused, low, active = [], [], []
    total = Decimal("0")
    unpriced = 0
    assignments = (ServiceAssignment.objects
                   .filter(organization=organization, service_id__in=latest_upload.keys(),
                           user__is_active=True, service__is_active=True)
                   .select_related("user", "service__vendor"))
    for a in assignments:
        assigned.add((a.service_id, a.user_id))
        up = latest_upload[a.service_id]
        report_date = up.period_end or up.uploaded_at.date()
        rec = by_service_user.get((a.service_id, a.user_id))
        last = _activity_date(rec) if rec else None
        cost = costs.get(a.service_id) if a.service.category in PER_USER_CATEGORIES else None
        item = {"assignment": a, "record": rec, "last_active": last, "report_date": report_date,
                "days": (report_date - last).days if last else None, "cost": cost,
                "named": a.service.category in PER_USER_CATEGORIES}
        if rec is None or last is None or last < report_date - timedelta(days=threshold):
            item["reason"] = "Not in the vendor report" if rec is None else (
                "No activity recorded" if last is None else f"No activity for {(report_date - last).days} days")
            unused.append(item)
            if item["named"]:
                if cost:
                    total += cost
                else:
                    unpriced += 1
        elif rec is not None and (
            (rec.logins is not None and rec.logins <= low_logins) or
            (rec.minutes is not None and rec.minutes <= low_minutes)
        ):
            low.append(item)
        else:
            active.append(item)

    for (sid, uid), rec in by_service_user.items():
        if (sid, uid) not in assigned:
            reason = "Portal user is deactivated" if not rec.user.is_active else "Not assigned in the portal"
            unknown.append({"record": rec, "reason": reason})

    unused.sort(key=lambda i: (-(i["cost"] or 0), i["assignment"].user.username))
    low.sort(key=lambda i: i["assignment"].user.username)
    return {
        "services_covered": len(latest_upload),
        "unused": unused,
        "low": low,
        "active": active,
        "unknown": unknown,
        "unused_cost": total,
        "unused_named": sum(1 for i in unused if i["named"]),
        "unused_unpriced": unpriced,
        "threshold_days": threshold,
    }
