# Generated v6 API inventory

From the source root:

```bash
python -B tools/export_contracts.py --output docs/openapi --query-output services/web/static/read-queries.mjs
python -B tools/export_ui_trace.py --output docs/FIELD_TRACE_v6.csv
```

The exporter uses all seven actual factories (Access, Core, Supply, Economics,
Tracking, optional adapter and Web), temporary databases, no running service and
no network call. Operation IDs are checked for uniqueness per service and local
schema references must resolve. Canonical and legacy BFF aliases reuse typed owner
models. The generated read-query contract governs UI filtering/paging and vault
admission. The UI trace checks reachable pages, owner mapping and filter parity.

Counts include health routes and repeated domain operations at their service/BFF
boundaries. They are an inventory, not distinct product features or executed tests.
Dynamic authorization, CSRF, cookie policy and some dictionary responses require
reading IMPLEMENTATION_CONTRACT.md and the owner implementations. Automatic client
generation and full OpenAPI specification conformance are not claimed.
