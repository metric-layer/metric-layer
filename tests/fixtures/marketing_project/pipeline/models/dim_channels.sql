-- Channel dimension. `channel_name` is the entity key; `group_name` is the
-- higher-level grouping surfaced as the `channel__group_name` dimension.
select
    channel_id,
    channel_name,
    group_name
from {{ ref('sample_channels') }}
