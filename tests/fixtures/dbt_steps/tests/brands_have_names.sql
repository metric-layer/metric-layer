-- passes: every brand has a name
select * from {{ ref('dim_brands') }} where brand_name is null
