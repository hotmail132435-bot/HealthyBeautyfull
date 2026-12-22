with staging_max as (
    select
        set_id,
        max(version_num) as max_version_num,
        count(*) as version_count
    from {{ ref('stg_openfda_drug_labels') }}
    group by set_id
)
select
    m.set_id,
    m.latest_version_num,
    s.max_version_num,
    m.label_version_count,
    s.version_count
from {{ ref('mart_drug_labels') }} m
join staging_max s on m.set_id = s.set_id
where m.latest_version_num is distinct from s.max_version_num
   or m.label_version_count <> s.version_count
