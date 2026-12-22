{{ config(severity='warn') }}

select
    record_key,
    set_id,
    effective_time_raw
from {{ ref('stg_openfda_drug_labels') }}
where effective_time_raw is not null
  and effective_date is null
