with ranked as (
    select
        *,
        count(*) over (partition by set_id) as label_version_count,
        row_number() over (
            partition by set_id
            order by
                version_num desc nulls last,
                effective_date desc nulls last,
                fetched_at desc,
                record_key desc
        ) as _row_num
    from {{ ref('stg_openfda_drug_labels') }}
)
select
    md5(set_id) as drug_label_sk,
    set_id,
    record_key as latest_record_key,
    spl_id as latest_spl_id,
    version as latest_version,
    version_num as latest_version_num,
    label_version_count,
    effective_date,
    brand_name,
    generic_name,
    coalesce(nullif(trim(manufacturer_name), ''), 'unknown') as manufacturer_name,
    coalesce(nullif(trim(product_type), ''), 'unknown') as product_type,
    coalesce(nullif(trim(route), ''), 'unknown') as route,
    substance_names,
    coalesce(len(substance_names), 0) as substance_count,
    product_ndc_list,
    purpose_text,
    active_ingredient_section_count,
    warnings_text,
    indications_text,
    spl_product_data_text,
    has_openfda_metadata,
    has_warnings,
    source_url,
    fetched_at,
    ingest_date,
    payload_sha256
from ranked
where _row_num = 1
