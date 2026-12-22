{{ config(severity='warn') }}

with raw_lines as (
    select count(*) as raw_nonempty_line_count
    from read_csv(
        '{{ var("raw_records_path") }}',
        delim='\0',
        header=false,
        quote='',
        escape='',
        auto_detect=false,
        max_line_size=16777216,
        columns={'raw_line': 'VARCHAR'}
    )
    where length(trim(coalesce(raw_line, ''))) > 0
),
staging_rows as (
    select count(*) as valid_staging_count
    from {{ ref('stg_openfda_drug_labels') }}
)
select
    raw_nonempty_line_count,
    valid_staging_count,
    raw_nonempty_line_count - valid_staging_count as skipped_malformed_count
from raw_lines, staging_rows
where raw_nonempty_line_count <> valid_staging_count
