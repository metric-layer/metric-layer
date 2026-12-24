-- The store's four brands, one row each. `brand_name` is the key orders join on,
-- and the label dashboards show as the dimension brand__name.
select brand_name
from {{ ref('sample_brands') }}
