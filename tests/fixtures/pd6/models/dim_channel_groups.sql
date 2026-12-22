-- Channel groups and the team that owns each: a table not in the semantic layer yet
-- (PD6's fixture). fct_marketing.group_name matches it by name and by data, so it is
-- the suggestion the tests and the page expect.
select distinct
    group_name,
    upper(group_name) as group_code,
    case when group_name in ('Social', 'Display') then 'Brand team' else 'Performance team' end as owner
from {{ ref('dim_channels') }}
