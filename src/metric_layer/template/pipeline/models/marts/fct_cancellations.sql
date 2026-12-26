-- Customers who left, one row each, on the day their next payment was due.
select
    customer_id,
    channel_id,
    cancelled_on
from {{ ref('dim_customers') }}
where cancelled_on is not null
