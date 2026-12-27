from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.ledger import Currency, ExchangeRate

NBRB_API_BASE_URL = "https://api.nbrb.by/exrates/rates"
RATE_QUANTUM = Decimal("0.000000000001")


class NBRBRateProviderError(RuntimeError):
    pass


@dataclass(frozen=True)
class NBRBRate:
    currency_code: str
    rate: Decimal
    rate_date: date
    source: str


@dataclass(frozen=True)
class RateSyncSummary:
    received: int
    inserted: int
    updated: int
    skipped: int
    latest_rate_date: date | None


def _fetch_periodicity(periodicity: int) -> list[dict[str, Any]]:
    url = f"{NBRB_API_BASE_URL}?{urlencode({'periodicity': periodicity})}"
    request = Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "FinCore/0.1 (+https://github.com/ArtemU1453/FinCore)",
        },
    )
    try:
        with urlopen(request, timeout=20) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (OSError, URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise NBRBRateProviderError(
            f"Не удалось получить курсы НБРБ (periodicity={periodicity})."
        ) from exc

    if not isinstance(payload, list):
        raise NBRBRateProviderError("НБРБ вернул неожиданный формат списка курсов.")
    return [row for row in payload if isinstance(row, dict)]


def fetch_nbrb_rates(supported_codes: set[str]) -> tuple[list[NBRBRate], int]:
    if not supported_codes:
        return [], 0

    # Daily rates take precedence if a currency appears in both periodicity feeds.
    selected: dict[tuple[str, date], NBRBRate] = {}
    skipped = 0
    for periodicity in (1, 0):
        rows = _fetch_periodicity(periodicity)
        for row in rows:
            code = str(row.get("Cur_Abbreviation", "")).upper()
            if code not in supported_codes:
                skipped += 1
                continue
            try:
                scale = int(row["Cur_Scale"])
                official_rate = Decimal(str(row["Cur_OfficialRate"]))
                rate_day = date.fromisoformat(str(row["Date"])[:10])
                if scale <= 0 or not official_rate.is_finite() or official_rate <= 0:
                    raise ValueError("Invalid scale or official rate")
                rate = (official_rate / Decimal(scale)).quantize(RATE_QUANTUM)
            except (KeyError, TypeError, ValueError, InvalidOperation, ArithmeticError):
                skipped += 1
                continue
            selected[(code, rate_day)] = NBRBRate(
                currency_code=code,
                rate=rate,
                rate_date=rate_day,
                source=f"NBRB periodicity={periodicity}",
            )

    if not selected:
        raise NBRBRateProviderError(
            "НБРБ не вернул курсы ни для одной из поддерживаемых валют."
        )
    return sorted(selected.values(), key=lambda item: (item.rate_date, item.currency_code)), skipped


def sync_nbrb_rates(db: Session) -> RateSyncSummary:
    supported_codes = set(
        db.scalars(
            select(Currency.code).where(
                Currency.code != "BYN",
                Currency.is_active.is_(True),
            )
        ).all()
    )
    rates, skipped = fetch_nbrb_rates(supported_codes)
    inserted = 0
    updated = 0

    try:
        for item in rates:
            rate_date = datetime.combine(item.rate_date, time.min, tzinfo=timezone.utc)
            existing = db.scalar(
                select(ExchangeRate)
                .where(
                    ExchangeRate.base_currency == item.currency_code,
                    ExchangeRate.quote_currency == "BYN",
                    ExchangeRate.rate_date == rate_date,
                    ExchangeRate.is_manual_override.is_(False),
                )
                .order_by(ExchangeRate.created_at.desc())
                .limit(1)
            )
            if existing is None:
                db.add(
                    ExchangeRate(
                        base_currency=item.currency_code,
                        quote_currency="BYN",
                        rate=item.rate,
                        rate_date=rate_date,
                        source=item.source,
                        is_manual_override=False,
                    )
                )
                inserted += 1
            else:
                existing.rate = item.rate
                existing.source = item.source
                updated += 1
        db.commit()
    except Exception:
        db.rollback()
        raise

    return RateSyncSummary(
        received=len(rates),
        inserted=inserted,
        updated=updated,
        skipped=skipped,
        latest_rate_date=max((item.rate_date for item in rates), default=None),
    )


def _find_pair_rate(
    db: Session,
    base_currency: str,
    quote_currency: str,
    on_date: date,
) -> Decimal | None:
    end_exclusive = datetime.combine(
        on_date + timedelta(days=1),
        time.min,
        tzinfo=timezone.utc,
    )
    item = db.scalar(
        select(ExchangeRate)
        .where(
            ExchangeRate.base_currency == base_currency,
            ExchangeRate.quote_currency == quote_currency,
            ExchangeRate.rate_date < end_exclusive,
        )
        .order_by(
            ExchangeRate.rate_date.desc(),
            ExchangeRate.is_manual_override.desc(),
            ExchangeRate.created_at.desc(),
        )
        .limit(1)
    )
    return item.rate if item is not None else None


def get_effective_rate(
    db: Session,
    base_currency: str,
    quote_currency: str,
    on_date: date,
) -> Decimal | None:
    """Return quote units per one base unit, using direct, inverse or BYN cross rates."""
    base = base_currency.upper()
    quote = quote_currency.upper()
    if base == quote:
        return Decimal("1")

    direct = _find_pair_rate(db, base, quote, on_date)
    if direct is not None:
        return direct

    inverse = _find_pair_rate(db, quote, base, on_date)
    if inverse is not None and inverse != 0:
        return Decimal("1") / inverse

    if base == "BYN":
        quote_to_byn = _find_pair_rate(db, quote, "BYN", on_date)
        return Decimal("1") / quote_to_byn if quote_to_byn else None
    if quote == "BYN":
        return _find_pair_rate(db, base, "BYN", on_date)

    base_to_byn = _find_pair_rate(db, base, "BYN", on_date)
    quote_to_byn = _find_pair_rate(db, quote, "BYN", on_date)
    if base_to_byn is None or quote_to_byn is None or quote_to_byn == 0:
        return None
    return base_to_byn / quote_to_byn
