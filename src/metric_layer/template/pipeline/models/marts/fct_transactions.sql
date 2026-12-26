-- Every payment, one row each: a new subscription, a renewal or an add-on.
select
    transaction_id,
    paid_at,
    paid_on,
    customer_id,
    channel_id,
    transaction_type,
    status,
    amount,
    refunded_amount
from {{ ref('sample_payments') }}
