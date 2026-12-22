-- warns: the sample has more than three brands
{{ config(severity='warn') }}
select * from {{ ref('dim_brands') }} where brand_id > 3
