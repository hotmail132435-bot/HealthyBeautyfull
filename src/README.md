# Source Code

Five target layers: `domain` (business rules), `application` (use cases),
`infrastructure` (external connectors and storage), `interfaces` (CLI/API/UI),
and `shared` (planned; not created yet). Keep business rules inside `domain`
rather than duplicating them across `interfaces` or `infrastructure`.
