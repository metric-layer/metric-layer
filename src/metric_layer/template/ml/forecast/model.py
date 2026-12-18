"""Forecast gross adds per brand for the next 14 days.

The model reads the gross_adds metric through the metric engine, so it uses the
same numbers as every dashboard. Its predictions go to the table named in
@model(output=...). The dbt model fct_forecast reads that table, and
predicted_gross_adds in pipeline/models/metrics.yml is built on it.

The method is deliberately simple: the average for each brand and weekday. It
trains on everything except the last 14 days, so the dashboard can show the
prediction against actuals it never saw, then predicts 14 days ahead.
"""

from datetime import timedelta

import pandas as pd

from metric_layer import model, query

HORIZON_DAYS = 14


@model(output="gross_adds_forecast")
def forecast() -> pd.DataFrame:
    actuals = query("gross_adds", group_by=["metric_time__day", "brand__name"])
    actuals["date"] = pd.to_datetime(actuals["metric_time__day"]).dt.date
    actuals["weekday"] = pd.to_datetime(actuals["date"]).dt.day_of_week

    last_day = actuals["date"].max()
    cutoff = last_day - timedelta(days=HORIZON_DAYS)
    training = actuals[actuals["date"] <= cutoff]
    averages = training.groupby(["brand__name", "weekday"])["gross_adds"].mean()

    days = [cutoff + timedelta(days=n) for n in range(1, 2 * HORIZON_DAYS + 1)]
    rows = [
        {"date": day, "brand_name": brand, "predicted": averages[brand, day.weekday()]}
        for day in days
        for brand in sorted(actuals["brand__name"].unique())
    ]
    return pd.DataFrame(rows)
