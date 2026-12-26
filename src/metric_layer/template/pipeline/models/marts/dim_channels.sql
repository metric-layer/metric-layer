-- Where customers come from, one row per channel and medium: search ads are Search and Paid.
select
    channel_id,
    channel_name,
    medium
from {{ ref('sample_channels') }}
