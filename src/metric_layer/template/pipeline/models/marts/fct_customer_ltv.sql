-- What each customer is predicted to pay in total, one row each. predictions/customer_ltv/model.py makes it.
select
    customers.customer_id,
    customers.channel_id,
    customers.started_on,
    predicted.paid_so_far,
    predicted.predicted_ltv
from {{ source('predictions', 'customer_ltv') }} as predicted
inner join {{ ref('dim_customers') }} as customers
    on customers.customer_id = predicted.customer_id
