{#- ml_fiscal_columns(day): the fiscal columns of a daily time spine (contract D11.4).
    ml writes this file (in new projects, and in ml init projects when it is missing);
    ml's own calendar code (metric_layer/calendar.py) works out the same days, and its
    tests check that the two agree for every day from 2000 to 2040.

    Put it in the select of the project's daily time spine,
        select date_day, {{ ml_fiscal_columns('date_day') }} from ...
    and it writes three columns, each the first day (a date) of the period holding
    `day`: fiscal_month_start, fiscal_quarter_start and fiscal_year_start. The
    spine's entry in the metrics YAML declares them as the custom granularities
    fiscal_month, fiscal_quarter and fiscal_year (docs/calendars.md).

    ml build passes ml.yml's calendar: as the variable ml_fiscal:
    - a year of months, {"kind": "months", "start_month": 2}: quarters of three
      months from the fiscal year's first month; fiscal months are calendar months.
    - a year of weeks, {"kind": "weeks", "weeks": [4, 4, 5], "year_starts": [...],
      "last_day": ...}: the first day of every fiscal year holding a day of 1990 to
      2100. A year has 52 or 53 weeks; its quarters are 13 weeks, its months follow
      the pattern, and a 53rd week joins the last month. Days outside the years
      given are null.
    Without the variable (plain dbt), the columns are calendar months, quarters and
    years, so plain dbt still builds.

    The SQL is portable: dbt's cross-database macros, extract and mod for a year of
    months; for a year of weeks, the week arithmetic is done here and the SQL only
    compares the day with the first days it gives. -#}
{% macro ml_fiscal_columns(day) -%}
{%- set fiscal = var('ml_fiscal', {}) -%}
{%- set wrong = "ml build sets ml_fiscal from ml.yml's calendar:. " -%}
{%- if fiscal is not mapping -%}
    {{ exceptions.raise_compiler_error(wrong ~ "It is a mapping, like {kind: months, start_month: 2}.") }}
{%- endif -%}
{%- set kind = fiscal.get('kind', 'calendar') -%}
{%- set month = dbt.date_trunc('month', day) -%}

{%- if kind == 'weeks' -%}
    {%- set pattern = fiscal.get('weeks') -%}
    {%- if pattern not in ([4, 4, 5], [4, 5, 4], [5, 4, 4])
          or not fiscal.get('year_starts') or not fiscal.get('last_day') -%}
        {{ exceptions.raise_compiler_error(wrong ~ "A year of weeks has weeks, year_starts and last_day.") }}
    {%- endif -%}
    {#- Each period's first day: quarters every 13 weeks from the year's first day,
        months by the pattern. The next year's first day ends the last month, so a
        53rd week joins it. -#}
    {%- set week = modules.datetime.timedelta(days=7) -%}
    {%- set years = [] -%}
    {%- set quarters = [] -%}
    {%- set months = [] -%}
    {%- for text in fiscal['year_starts'] -%}
        {%- set first = modules.datetime.date.fromisoformat(text | string) -%}
        {%- do years.append(first) -%}
        {%- for quarter in range(4) -%}
            {%- set opens = first + week * (13 * quarter) -%}
            {%- do quarters.append(opens) -%}
            {%- do months.append(opens) -%}
            {%- do months.append(opens + week * pattern[0]) -%}
            {%- do months.append(opens + week * (pattern[0] + pattern[1])) -%}
        {%- endfor -%}
    {%- endfor -%}
    {%- set last = modules.datetime.date.fromisoformat(fiscal['last_day'] | string) -%}
    {%- set columns = [('fiscal_month_start', months), ('fiscal_quarter_start', quarters),
                       ('fiscal_year_start', years)] -%}
    {%- for name, starts in columns %}
    case
        when {{ day }} > cast('{{ last }}' as date) then null
        {%- for start in starts | reverse %}
        when {{ day }} >= cast('{{ start }}' as date) then cast('{{ start }}' as date)
        {%- endfor %}
    end as {{ name }}{{ ',' if not loop.last else '' }}
    {%- endfor %}

{%- elif kind == 'months' and (fiscal.get('start_month', 1) | int) != 1 -%}
    {%- set first_month = fiscal.get('start_month') | int -%}
    {%- if first_month < 1 or first_month > 12 -%}
        {{ exceptions.raise_compiler_error(wrong ~ "Its start_month is a month from 1 to 12.") }}
    {%- endif -%}
    {#- months since the fiscal year's first month, 0 to 11 -#}
    {%- set into_year = "mod(extract(month from " ~ day ~ ") + " ~ (12 - first_month) ~ ", 12)" %}
    cast({{ month }} as date) as fiscal_month_start,
    cast({{ dbt.dateadd('month', "0 - mod(" ~ into_year ~ ", 3)", month) }} as date) as fiscal_quarter_start,
    cast({{ dbt.dateadd('month', "0 - " ~ into_year, month) }} as date) as fiscal_year_start

{%- elif kind in ('calendar', 'months') %}
    cast({{ month }} as date) as fiscal_month_start,
    cast({{ dbt.date_trunc('quarter', day) }} as date) as fiscal_quarter_start,
    cast({{ dbt.date_trunc('year', day) }} as date) as fiscal_year_start

{%- else -%}
    {{ exceptions.raise_compiler_error(wrong ~ "Its kind is months or weeks, not " ~ kind ~ ".") }}
{%- endif %}
{%- endmacro %}
