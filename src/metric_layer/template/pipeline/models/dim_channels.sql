-- Where customers come from, one row per channel and medium: search ads are Search and Paid.
-- They are the dimensions channel__name and channel__medium.
select
    channel_id,
    channel_name,
    medium
from {{ ref('sample_channels') }}
