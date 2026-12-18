-- Brand dimension. `brand_name` is both the entity key (joined from the fact)
-- and the human label surfaced as the `brand__name` dimension.
select
    brand_id,
    brand_name
from {{ ref('sample_brands') }}
