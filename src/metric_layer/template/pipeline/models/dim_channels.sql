-- Where orders come from, one row each: the dimension channel__name.
select channel_name
from {{ ref('sample_channels') }}
