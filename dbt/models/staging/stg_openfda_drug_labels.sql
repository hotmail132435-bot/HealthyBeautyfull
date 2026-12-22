with raw_source as (
    select
        source_id,
        record_key,
        identity,
        source_url,
        fetched_at,
        ingest_date,
        payload_sha256,
        payload
    from read_json(
        '{{ var("raw_records_path") }}',
        format='newline_delimited',
        ignore_errors=true,
        columns={
            source_id: 'VARCHAR',
            record_key: 'VARCHAR',
            identity: 'STRUCT(set_id VARCHAR, version VARCHAR)',
            source_url: 'VARCHAR',
            fetched_at: 'VARCHAR',
            ingest_date: 'VARCHAR',
            payload_sha256: 'VARCHAR',
            payload: 'JSON'
        }
    )
    where record_key is not null
),
parsed as (
    select
        trim(record_key) as record_key,
        trim(source_id) as source_id,
        coalesce(
            nullif(trim(identity.set_id), ''),
            nullif(trim(json_extract_string(payload, '$.set_id')), '')
        ) as set_id,
        coalesce(
            nullif(trim(identity.version), ''),
            nullif(trim(json_extract_string(payload, '$.version')), '')
        ) as version,
        nullif(trim(json_extract_string(payload, '$.id')), '') as spl_id,
        nullif(trim(json_extract_string(payload, '$.effective_time')), '') as effective_time_raw,
        nullif(trim(json_extract_string(payload, '$.openfda.brand_name[0]')), '') as brand_name,
        nullif(trim(json_extract_string(payload, '$.openfda.generic_name[0]')), '') as generic_name,
        nullif(
            trim(json_extract_string(payload, '$.openfda.manufacturer_name[0]')),
            ''
        ) as manufacturer_name,
        nullif(trim(json_extract_string(payload, '$.openfda.product_type[0]')), '') as product_type,
        nullif(trim(json_extract_string(payload, '$.openfda.route[0]')), '') as route,
        cast(json_extract(payload, '$.openfda.substance_name') as varchar[]) as substance_names,
        cast(json_extract(payload, '$.openfda.product_ndc') as varchar[]) as product_ndc_list,
        nullif(
            trim(array_to_string(cast(json_extract(payload, '$.purpose') as varchar[]), chr(10))),
            ''
        ) as purpose_text,
        cast(json_extract(payload, '$.active_ingredient') as varchar[]) as active_ingredient_list,
        nullif(
            trim(array_to_string(cast(json_extract(payload, '$.warnings') as varchar[]), chr(10))),
            ''
        ) as warnings_text,
        nullif(
            trim(
                array_to_string(
                    cast(json_extract(payload, '$.indications_and_usage') as varchar[]),
                    chr(10)
                )
            ),
            ''
        ) as indications_text,
        nullif(
            trim(
                array_to_string(
                    cast(json_extract(payload, '$.spl_product_data_elements') as varchar[]),
                    chr(10)
                )
            ),
            ''
        ) as spl_product_data_text,
        trim(source_url) as source_url,
        (try_cast(fetched_at as timestamptz) at time zone 'UTC') as fetched_at,
        try_cast(ingest_date as date) as ingest_date,
        trim(payload_sha256) as payload_sha256
    from raw_source
)
select
    record_key,
    source_id,
    set_id,
    version,
    try_cast(version as integer) as version_num,
    spl_id,
    effective_time_raw,
    try_strptime(effective_time_raw, '%Y%m%d')::date as effective_date,
    brand_name,
    generic_name,
    manufacturer_name,
    product_type,
    route,
    substance_names,
    product_ndc_list,
    purpose_text,
    active_ingredient_list,
    coalesce(len(active_ingredient_list), 0) as active_ingredient_section_count,
    warnings_text,
    indications_text,
    spl_product_data_text,
    (
        brand_name is not null
        or generic_name is not null
        or manufacturer_name is not null
        or product_type is not null
        or route is not null
        or coalesce(len(substance_names), 0) > 0
        or coalesce(len(product_ndc_list), 0) > 0
    ) as has_openfda_metadata,
    (warnings_text is not null) as has_warnings,
    source_url,
    fetched_at,
    ingest_date,
    payload_sha256
from parsed
