"""Built-in prediction methods, named by `method:` in predictions/predictions.yml.

A method gets the history of one metric and the periods to predict, and returns
a prediction for every series and period. Your own method has the same shape:
put `def predict(history, periods)` in a file in predictions/ and name that file as the
method, like `method: my_forecast.py`.

history has one row per series and period:
    period    the first day of the period, as a date
    <entity>  one column per entity in `by`, like brand
    value     the metric's value
periods is the list of dates to predict. The result has the same columns.
"""

from __future__ import annotations

from datetime import date
from typing import Callable

import pandas as pd


def _keys(history: pd.DataFrame) -> list[str]:
    return [c for c in history.columns if c not in ("period", "value")]


def _per_series(history: pd.DataFrame, periods: list[date], predict_one: Callable) -> pd.DataFrame:
    """Calls predict_one(series_history, period) for every series and period."""
    keys = _keys(history)
    groups = history.groupby(keys, sort=True) if keys else [((), history)]
    rows = []
    for key, series in groups:
        key = key if isinstance(key, tuple) else (key,)
        for period in periods:
            rows.append({**dict(zip(keys, key)), "period": period, "value": predict_one(series, period)})
    return pd.DataFrame(rows, columns=[*keys, "period", "value"])


def weekday_average(history: pd.DataFrame, periods: list[date]) -> pd.DataFrame:
    """The average of each series on the same weekday. For day grain."""
    weekdays = pd.to_datetime(history["period"]).dt.day_of_week
    history = history.assign(weekday=weekdays.values)

    def predict_one(series: pd.DataFrame, period: date) -> float:
        same_day = series.loc[series["weekday"] == period.weekday(), "value"]
        return float(same_day.mean()) if len(same_day) else float(series["value"].mean())

    return _per_series(history.drop(columns="weekday"), periods, lambda s, p: predict_one(history.loc[s.index], p))


def recent_weekday_average(history: pd.DataFrame, periods: list[date], weeks: int = 6) -> pd.DataFrame:
    """The average of each series on the same weekday over its last 6 weeks, so it follows a
    metric that grows or has seasons. For day grain."""
    ordered = history.sort_values("period")
    weekdays = pd.to_datetime(ordered["period"]).dt.day_of_week.set_axis(ordered.index)

    def predict_one(series: pd.DataFrame, period: date) -> float:
        same_day = series.loc[weekdays.loc[series.index] == period.weekday(), "value"].tail(weeks)
        return float(same_day.mean()) if len(same_day) else float(series["value"].mean())

    return _per_series(ordered, periods, predict_one)


def recent_average(history: pd.DataFrame, periods: list[date], window: int = 8) -> pd.DataFrame:
    """The average of each series over its last 8 periods. For any grain."""

    def predict_one(series: pd.DataFrame, period: date) -> float:
        return float(series.sort_values("period")["value"].tail(window).mean())

    return _per_series(history, periods, predict_one)


BUILT_IN = {"weekday_average": weekday_average, "recent_weekday_average": recent_weekday_average,
            "recent_average": recent_average}
METHOD_WORDS = {  # what the page says about each
    "weekday_average": "Each day is the average of the same weekday in its history.",
    "recent_weekday_average": "Each day is the average of the same weekday over the last 6 weeks.",
    "recent_average": "Each period is the average of the last 8.",
}


def method_words(method: object) -> str | None:
    """What a forecast's method does, as a sentence: a built-in one's own, or where yours is."""
    name = str(method or "")
    return METHOD_WORDS.get(name) or (f"Worked out by predictions/{name}." if name.endswith(".py") else None)


DAILY = ("weekday_average", "recent_weekday_average")  # these compare weekdays: grain: day only
