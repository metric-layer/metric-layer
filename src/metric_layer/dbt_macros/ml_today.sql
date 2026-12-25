{#- Today, as ml sees it: ml build passes --vars '{"ml_today": "YYYY-MM-DD"}', the
    day in the project's time zone (ML_TODAY in tests), so sample data ends on the
    same day on every warehouse. Plain dbt falls back to this computer's today. -#}
{% macro ml_today() -%}
cast('{{ var("ml_today", modules.datetime.date.today().isoformat()) }}' as date)
{%- endmacro %}
