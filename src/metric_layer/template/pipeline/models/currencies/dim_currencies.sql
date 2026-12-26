-- Currencies: the European Central Bank's reference currencies and the US
-- dollar, one row each. `code` is the `currency` entity, so the dimension
-- currency__code (label "Currency") filters every currency metric at once.
select
    code,
    name
from {{ ref('currencies') }}
