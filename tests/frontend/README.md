# Frontend verification — v6

Node unit tests: `node --test tests/frontend/*.test.mjs`. They exercise exact decimal
serialization, field contracts, immutable intent behavior and guarded API receipts;
mocked fetch tests are not network/browser evidence.

Real Chromium tests are Python unittest modules test_browser_queue_v6,
test_read_vault_v6, test_browser_application_v6, test_browser_core_acceptance_v6,
test_browser_offline_application_v6, test_ui_review_v6 and
test_offline_binding_review_v6. Provide the actual executable with CHROMIUM_BIN.
The application modules start six owned HTTP processes; storage modules use a real
browser storage engine. Their tests cover lost committed replies, account changes,
cold offline reload, permission-pruned encrypted reads, three species, late reads,
mobile viewport, scoped receipts, roles and paged records. See the fresh release
JUnit for exact collected methods, skips and results.

Pending intents persist in IndexedDB by actor/tenant/farm before send. The optional
read replica is encrypted; pending operation payloads have separate durable storage.
No auth/CSRF/provider secret is persisted in either. The public service-worker shell
cache contains no authenticated API data. Read docs/FRONTEND_v6_AR.md for operator
behavior and storage limits; metadata and a mobile viewport do not qualify a
physical phone or prove power-loss/storage-eviction survival.
