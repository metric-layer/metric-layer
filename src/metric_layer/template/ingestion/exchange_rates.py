"""Daily exchange rates, so revenue can be shown in other currencies.

Exchange rates: European Central Bank reference rates via Frankfurter
(frankfurter.dev), rebased to US dollars by ml. Weekends and holidays use the
previous business day.

The ECB publishes once per business day, around 16:00 CET; Frankfurter serves
those rates with no key, free for commercial use. The ECB's terms ask that it be
cited as the source and that changes, like rebasing to US dollars, be stated.

`ml ingest` loads them into the table exchange_rates.rates: one row per business
day and currency (date, base, quote, rate). The first run asks for the last
`history_days`; each later run asks only for days after the last one it has.
Until then, ml build uses the offline sample in samples/exchange_rates/.
"""

from datetime import date, timedelta

import dlt
from dlt.sources.helpers import requests

API = "https://api.frankfurter.dev/v2/providers/ecb/rates"


@dlt.source(name="exchange_rates")
def exchange_rates(base: str = "USD", history_days: int = 400, until: str | None = None):
    """Rates from `base` to every ECB currency, from `history_days` ago on the
    first run, then incrementally. `until` (YYYY-MM-DD) stops early; tests use it."""
    first_day = (date.today() - timedelta(days=history_days - 1)).isoformat()

    @dlt.resource(
        name="rates",
        primary_key=("date", "quote"),
        write_disposition="merge",
        columns={"date": {"data_type": "date"}, "rate": {"data_type": "double"}},
    )
    def rates(day=dlt.sources.incremental("date", initial_value=first_day)):
        params = {"base": base, "from": day.last_value}
        if day.end_value:  # a backfill (ml ingest --start/--end): dlt's end is exclusive, the API's `to` isn't
            params["to"] = (date.fromisoformat(str(day.end_value)[:10]) - timedelta(days=1)).isoformat()
        elif until:
            params["to"] = until  # left open otherwise: the API's cache then ends at midnight UTC
        response = requests.get(API, params=params, timeout=30)
        response.raise_for_status()
        # A list of {"date", "base", "quote", "rate"}. A start day with no rate
        # (a weekend) begins with the latest earlier rate; the cursor drops it.
        yield response.json()

    return rates
