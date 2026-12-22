-- Columns with odd but valid names (a space, capitals), for the checks' quoting (D15.6).
select
    brand_name as "Brand Name",
    date as "Order Date",
    gross_adds as amount
from {{ ref('fct_marketing') }}
