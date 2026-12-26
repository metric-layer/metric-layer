-- What each customer is predicted to pay in total, one row each. predictions/customer_ltv/model.py makes it.
select
    customers.customer_id,
    customers.channel_id,
    customers.started_on,
    cast(predicted.paid_so_far as decimal(12, 2)) as paid_so_far,
    cast(predicted.predicted_ltv as decimal(12, 2)) as predicted_ltv
from {{ source('predictions', 'customer_ltv') }} as predicted
inner join {{ ref('dim_customers') }} as customers
    on customers.customer_id = predicted.customer_id
