import json
import logging
import ssl
from calendar import monthrange
from collections import OrderedDict, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, DecimalException, localcontext
from http.client import HTTPException
from threading import Lock
from time import monotonic
from typing import get_args
from urllib.parse import urlencode
from urllib.request import urlopen

import certifi

from app.core.exceptions import APIException
from app.schemas.financial_proxy import ProxyCurrency


logger = logging.getLogger(__name__)
_quotes = set(get_args(ProxyCurrency)) - {"TWD"}
_url = "https://api.frankfurter.dev/v2/rates"
_taipei = timezone(timedelta(hours=8))


@dataclass(frozen=True)
class ExchangeRate:
    rate_to_twd: Decimal
    date: date | None

    def convert_to_twd(self, amount: Decimal) -> Decimal:
        with localcontext() as ctx:
            ctx.prec = len(amount.as_tuple().digits) + len(self.rate_to_twd.as_tuple().digits)
            return amount * self.rate_to_twd


TWD_RATE = ExchangeRate(Decimal("1"), None)
_cache: OrderedDict[date, tuple[float, dict[str, ExchangeRate]]] = OrderedDict()
_lock = Lock()


def month_end_date(month: str | None) -> date | None:
    if month is None:
        return None
    year, month_number = map(int, month.split("-"))
    return date(year, month_number, monthrange(year, month_number)[1])


def completed_month_end_date(month: str | None) -> date | None:
    last_day = month_end_date(month)
    if last_day is not None and last_day >= datetime.now(_taipei).date():
        raise APIException(400, "31001", "請選擇已結束的月份，以取得整月平均匯率。")
    return last_day


def _fetch_rates(rate_date: date) -> dict[str, ExchangeRate]:
    first_day = rate_date.replace(day=1)
    params = urlencode({
        "base": "TWD",
        "quotes": ",".join(sorted(_quotes)),
        "from": first_day.isoformat(),
        "to": rate_date.isoformat(),
    })
    context = ssl.create_default_context()
    context.load_verify_locations(certifi.where())
    with urlopen(f"{_url}?{params}", timeout=5, context=context) as response:
        rows = json.load(response, parse_float=Decimal)
    if not isinstance(rows, list):
        raise ValueError("Expected a list of exchange rates")

    observations: dict[str, dict[date, Decimal]] = defaultdict(dict)
    for row in rows:
        if not isinstance(row, dict) or row.get("base") != "TWD":
            continue
        quote = row.get("quote")
        if not isinstance(quote, str) or quote not in _quotes:
            continue
        try:
            rate = Decimal(row["rate"])
            observed = date.fromisoformat(row["date"])
            if first_day <= observed <= rate_date and rate.is_finite() and rate > 0:
                observations[quote][observed] = rate
        except (KeyError, TypeError, ValueError, DecimalException):
            continue
    with localcontext() as ctx:
        ctx.prec = 50
        # Average each day's TWD per foreign unit, after reversing the upstream quote.
        return {
            currency: ExchangeRate(
                sum(Decimal(1) / rate for rate in daily.values()) / len(daily),
                rate_date,
            )
            for currency, daily in observations.items()
        }


def get_exchange_rates(currencies: set[str], rate_date: date | None) -> dict[str, ExchangeRate]:
    if rate_date is None or rate_date >= datetime.now(_taipei).date() or currencies <= {"TWD"}:
        return {"TWD": TWD_RATE}

    with _lock:
        expiry, rates = _cache.get(rate_date, (0, {}))
        if monotonic() >= expiry:
            try:
                rates = _fetch_rates(rate_date)
            except (OSError, ValueError, HTTPException) as error:
                logger.warning("Frankfurter exchange rates unavailable for %s: %s", rate_date, error)
                rates = {}
            _cache[rate_date] = (monotonic() + (300 if rates else 15), rates)
        _cache.move_to_end(rate_date)
        if len(_cache) > 24:
            _cache.popitem(last=False)
        return {"TWD": TWD_RATE, **rates}


def require_monthly_rate(currency: str, rate_date: date) -> Decimal:
    rate = get_exchange_rates({currency}, rate_date).get(currency)
    if rate is None:
        raise APIException(400, "31002", f"目前無法取得 {currency} 在 {rate_date:%Y-%m} 的月平均匯率，請稍後重試或選擇其他月份。")
    return rate.rate_to_twd
