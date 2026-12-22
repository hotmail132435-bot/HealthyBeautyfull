select
    record_key,
    source_url
from {{ ref('stg_openfda_drug_labels') }}
where lower(source_url) like '%api_key=%'
