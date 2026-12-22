select
    set_id,
    product_type,
    route,
    manufacturer_name
from {{ ref('mart_drug_labels') }}
where product_type is null
   or trim(product_type) = ''
   or route is null
   or trim(route) = ''
   or manufacturer_name is null
   or trim(manufacturer_name) = ''
