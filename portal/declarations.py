# portal/declarations.py
"""
Monthly exchange declarations.

Exchanges (LSE, Eurex, Nasdaq, ...) charge per user who can see their data and
audit the monthly declarations. For each exchange and month this module lists
every user with access at any time during the month (the usual rule: access
on any day of the month makes the month billable), counted once per user and
category (professional / non-professional, display / non-display), plus
access per delivery platform, the changes against the previous month and
warnings that typically cause audit findings.
"""
from __future__ import annotations

import calendar
from collections import defaultdict
from datetime import date, timedelta

from django.db import transaction
from django.db.models import Q

from .models import Exchange, ExchangeDeclaration, ExchangeEntitlement, Vendor

CATEGORY_LABELS = {
    ("professional", "display"): "Professional · display",
    ("non_professional", "display"): "Non-professional · display",
    ("professional", "non_display"): "Professional · non-display",
    ("non_professional", "non_display"): "Non-professional · non-display",
}


def month_start(d: date) -> date:
    return d.replace(day=1)


def month_end(d: date) -> date:
    return d.replace(day=calendar.monthrange(d.year, d.month)[1])


def previous_month(d: date) -> date:
    return month_start(month_start(d) - timedelta(days=1))


def parse_month(value, default: date | None = None) -> date:
    try:
        y, m = str(value).split("-")[:2]
        return date(int(y), int(m), 1)
    except Exception:
        return default or previous_month(date.today())


def _active_in(qs, first: date, last: date):
    return qs.filter(start_date__lte=last).filter(Q(end_date__isnull=True) | Q(end_date__gte=first))


def compute(exchange: Exchange, month: date) -> dict:
    first, last = month_start(month), month_end(month)
    ents = list(
        _active_in(ExchangeEntitlement.objects.filter(exchange=exchange), first, last)
        .select_related("user", "vendor")
    )
    users: dict[int, dict] = {}
    by_vendor: dict[str, set] = defaultdict(set)
    categories: dict[tuple, set] = defaultdict(set)
    warnings = []
    for e in ents:
        u = users.setdefault(e.user_id, {
            "user_id": e.user_id, "username": e.user.username, "name": e.user.get_full_name(),
            "email": e.user.email, "vendors": set(), "categories": set(),
            "start": e.start_date, "end": e.end_date,
        })
        u["vendors"].add(e.vendor.name)
        u["categories"].add((e.subscriber_type, e.use_type))
        u["start"] = min(u["start"], e.start_date)
        u["end"] = None if (u["end"] is None or e.end_date is None) else max(u["end"], e.end_date)
        by_vendor[e.vendor.name].add(e.user_id)
        categories[(e.subscriber_type, e.use_type)].add(e.user_id)
        if not e.user.is_active and e.end_date is None:
            warnings.append(f"{e.user.username}: deactivated user still has {exchange.code} access via {e.vendor.name} – set an end date.")

    prev_first, prev_last = previous_month(first), month_end(previous_month(first))
    prev_ids = set(
        _active_in(ExchangeEntitlement.objects.filter(exchange=exchange), prev_first, prev_last)
        .values_list("user_id", flat=True)
    )
    ids = set(users)
    rows = sorted(users.values(), key=lambda r: r["username"])
    for r in rows:
        r["vendors"] = sorted(r["vendors"])
        r["categories"] = [CATEGORY_LABELS[c] for c in sorted(r["categories"])]
        r["multi_platform"] = len(r["vendors"]) > 1
    return {
        "exchange": exchange,
        "month": first,
        "users": rows,
        "total_users": len(ids),
        "categories": [(CATEGORY_LABELS[k], len(v)) for k, v in sorted(categories.items())],
        "by_vendor": sorted((k, len(v)) for k, v in by_vendor.items()),
        "added": sorted(users[i]["username"] for i in ids - prev_ids),
        "removed_ids": prev_ids - ids,
        "warnings": warnings,
        "multi_platform": sum(1 for r in rows if r["multi_platform"]),
    }


def snapshot(result: dict) -> dict:
    return {
        "total_users": result["total_users"],
        "categories": result["categories"],
        "by_vendor": result["by_vendor"],
        "users": [
            {"username": r["username"], "name": r["name"], "email": r["email"], "vendors": r["vendors"],
             "categories": r["categories"]}
            for r in result["users"]
        ],
    }


def month_overview(month: date) -> list[dict]:
    """One line per active exchange: live figures and the submitted declaration, if any."""
    from django.contrib.auth import get_user_model
    User = get_user_model()
    submitted = {d.exchange_id: d for d in ExchangeDeclaration.objects.filter(month=month_start(month))}
    out = []
    for ex in Exchange.objects.filter(is_active=True):
        res = compute(ex, month)
        res["removed"] = sorted(User.objects.filter(pk__in=res.pop("removed_ids")).values_list("username", flat=True))
        decl = submitted.get(ex.pk)
        res["declaration"] = decl
        res["changed_since_submission"] = bool(decl) and (
            sorted(u["username"] for u in decl.data.get("users", [])) != sorted(u["username"] for u in res["users"])
        )
        out.append(res)
    return out


# ---------------------------------------------------------------- import

SUBSCRIBER_WORDS = {"professional": "professional", "pro": "professional", "p": "professional",
                    "non professional": "non_professional", "nonprofessional": "non_professional",
                    "non pro": "non_professional", "np": "non_professional"}
USE_WORDS = {"display": "display", "d": "display", "non display": "non_display", "nondisplay": "non_display", "nd": "non_display"}

IMPORT_HEADERS = ["Email", "Exchange", "Vendor", "Subscriber type", "Use", "Start date", "End date"]


@transaction.atomic
def import_entitlements(*, organization, data: bytes, file_name: str, created_by=None) -> dict:
    from django.contrib.auth import get_user_model
    from .usage import _date, _norm, read_grid

    User = get_user_model()
    grid = read_grid(data, file_name)
    header_at = None
    for i, row in enumerate(grid[:20]):
        cells = [_norm(c) for c in row]
        if "exchange" in cells and ("email" in cells or "username" in cells or "user" in cells):
            header_at = i
            break
    if header_at is None:
        raise ValueError("Columns not found. Use: " + ", ".join(IMPORT_HEADERS) + ".")
    cols = {_norm(c): i for i, c in enumerate(grid[header_at])}

    def cell(row, *names):
        for n in names:
            i = cols.get(n)
            if i is not None and i < len(row) and row[i] not in (None, ""):
                return str(row[i]).strip() if not isinstance(row[i], date) else row[i]
        return ""

    users = User.objects.filter(profile__organization=organization)
    created, errors, new_exchanges = 0, [], []
    for n, row in enumerate(grid[header_at + 1:], start=header_at + 2):
        if not row or all(c in (None, "") for c in row):
            continue
        who = str(cell(row, "email", "username", "user")).lower()
        code = str(cell(row, "exchange", "exchange code", "venue")).upper()
        vname = str(cell(row, "vendor", "platform", "source"))
        user = users.filter(Q(email__iexact=who) | Q(username__iexact=who)).first() if who else None
        vendor = Vendor.objects.filter(name__iexact=vname).first() if vname else None
        start = _date(cell(row, "start date", "start", "from"))
        end = _date(cell(row, "end date", "end", "to"))
        if user is None:
            errors.append(f"Row {n}: no user '{who}'.")
            continue
        if not code:
            errors.append(f"Row {n}: exchange missing.")
            continue
        if vendor is None:
            errors.append(f"Row {n}: no vendor '{vname}' (add it under Vendors first).")
            continue
        if start is None:
            errors.append(f"Row {n}: start date missing or not a date.")
            continue
        if end and end < start:
            errors.append(f"Row {n}: end date before start date.")
            continue
        exchange = Exchange.objects.filter(code__iexact=code).first()
        if exchange is None:
            exchange = Exchange.objects.create(organization=organization, name=code, code=code)
            new_exchanges.append(code)
        sub = SUBSCRIBER_WORDS.get(_norm(cell(row, "subscriber type", "subscriber", "user type", "status")), "professional")
        use = USE_WORDS.get(_norm(cell(row, "use", "use type", "display")), "display")
        exists = ExchangeEntitlement.objects.filter(
            user=user, exchange=exchange, vendor=vendor, start_date=start,
        ).first()
        if exists:
            exists.end_date, exists.subscriber_type, exists.use_type = end, sub, use
            exists.save()
            continue
        ExchangeEntitlement.objects.create(
            organization=organization, user=user, exchange=exchange, vendor=vendor,
            subscriber_type=sub, use_type=use, start_date=start, end_date=end, created_by=created_by,
        )
        created += 1
    return {"created": created, "errors": errors, "new_exchanges": new_exchanges}
