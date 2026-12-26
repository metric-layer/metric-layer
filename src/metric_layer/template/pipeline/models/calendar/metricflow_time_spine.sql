-- One row per day, 2020 to 2035. dbt's metrics need it to show the days that have no data.
-- The fiscal columns follow ml.yml's calendar: (ordinary months, quarters and years without one).
with days as (
    select cast({{ dbt.dateadd("day", "generated_number - 1", "cast('2020-01-01' as date)") }} as date) as date_day
    from ({{ dbt.generate_series(5844) }}) as series
)

select date_day, {{ ml_fiscal_columns('date_day') }}
from days
