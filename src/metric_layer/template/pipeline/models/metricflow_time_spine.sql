-- MetricFlow time spine: a dense daily calendar MetricFlow uses to reason about
-- time grains (day/week/month/quarter/year). Covers a generous range so any
-- date filter resolves.
select cast(gs as date) as date_day
from generate_series(
    date '2020-01-01',
    {{ ml_today() }} + interval 365 day,
    interval 1 day
) as t(gs)
