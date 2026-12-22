-- fails: brand 1 exists
select * from {{ ref('dim_brands') }} where brand_id = 1
