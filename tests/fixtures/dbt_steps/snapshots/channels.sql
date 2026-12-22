{% snapshot channels_snapshot %}
{{ config(database=ml_snapshot_database(), target_schema=ml_snapshot_schema(), unique_key='channel_id',
          strategy='check', check_cols='all') }}
select * from {{ ref('dim_channels') }}
{% endsnapshot %}
