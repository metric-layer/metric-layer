-- Every day from 2000-01-01 to 2040-12-31 (14,976 days) with ml's fiscal columns,
-- in the same portable SQL as the template's time spine.
with days as (
    select cast({{ dbt.dateadd("day", "generated_number - 1", "cast('2000-01-01' as date)") }} as date) as date_day
    from ({{ dbt.generate_series(14976) }}) as series
)
select date_day, {{ ml_fiscal_columns('date_day') }}
from days
