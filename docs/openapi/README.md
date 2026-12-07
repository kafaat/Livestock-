# Generated API inventory

Run `python -B tools/export_contracts.py --output docs/openapi` from the project
root. The exporter uses the actual four application factories and temporary
databases, then removes those databases. It starts no service and makes no
network call. Each service has unique operation IDs and resolved local schema
references. These checks do not prove full OpenAPI specification conformance.

The framework currently describes typed request models for the owning services.
The web service is a transparent, allowlisted BFF; its forwarded domain request
bodies refer to the owning herd or operations service contract rather than a
duplicated model in the BFF schema. Response dictionaries and dynamically checked
authorization, CSRF and idempotency headers are not fully represented by generated
OpenAPI schemas. Read `IMPLEMENTATION_CONTRACT.md`, the service READMEs and the
field trace for those runtime requirements. Automatic client generation is not a
completed acceptance gate.

Counts include health routes and repeat domain operations at their service and
BFF boundaries. They are an inventory, not a count of distinct product features.
