with staging_summary as (
    select count(distinct set_id) as expected_count
    from {{ ref('stg_openfda_drug_labels') }}
),
mart_summary as (
    select count(*) as actual_count
    from {{ ref('mart_drug_labels') }}
),
mismatched_keys as (
    select coalesce(s.set_id, m.set_id) as set_id
    from (select distinct set_id from {{ ref('stg_openfda_drug_labels') }}) s
    full outer join {{ ref('mart_drug_labels') }} m
        on s.set_id = m.set_id
    where s.set_id is null or m.set_id is null
)
select 'count_or_empty_mismatch' as issue, null as set_id
from staging_summary, mart_summary
where staging_summary.expected_count = 0
   or staging_summary.expected_count <> mart_summary.actual_count
union all
select 'missing_or_extra_set_id' as issue, set_id
from mismatched_keys
