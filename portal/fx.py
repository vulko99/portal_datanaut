# portal/fx.py
"""
Conversion to the reporting currency (EUR).

Rates are set in settings.FX_RATES_TO_EUR (EUR per 1 unit of the currency)
and can be overridden without a code change through the FX_RATES_TO_EUR
environment variable, e.g.  "USD=0.86,GBP=1.15,CHF=1.07".

Amounts in a currency without a rate are not silently treated as EUR:
to_eur() returns None for them and callers count them as "unconverted".
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Optional

from django.conf import settings

REPORTING_CURRENCY = "EUR"


def rates() -> dict:
    out = {REPORTING_CURRENCY: Decimal("1")}
    for code, rate in getattr(settings, "FX_RATES_TO_EUR", {}).items():
        try:
            out[code.upper()] = Decimal(str(rate))
        except (InvalidOperation, ValueError):
            continue
    return out


def to_eur(amount, currency: str | None) -> Optional[Decimal]:
    if amount is None:
        return None
    if not isinstance(amount, Decimal):
        amount = Decimal(str(amount))
    code = (currency or REPORTING_CURRENCY).upper()
    rate = rates().get(code)
    if rate is None:
        return None
    return amount * rate


def rates_label(currencies=None) -> str:
    """Human-readable rates, limited to the given currency codes if any."""
    r = rates()
    wanted = {c.upper() for c in currencies} if currencies is not None else set(r)
    parts = [
        f"1 {c} = €{format(v.normalize(), 'f')}"
        for c, v in sorted(r.items())
        if c != REPORTING_CURRENCY and c in wanted
    ]
    as_of = getattr(settings, "FX_RATES_AS_OF", "")
    return ("; ".join(parts) + (f" (as of {as_of})" if as_of else "")) if parts else ""
