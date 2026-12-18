-- Predicted gross adds per brand and day, read from the table that the model in
-- ml/forecast writes during ml build. Declaring it as a source is what tells
-- ml build to run this model after the ML step.
select
    brand_name || '-' || cast(date as varchar) as forecast_id,
    date,
    brand_name,
    predicted
from {{ source('ml', 'gross_adds_forecast') }}
