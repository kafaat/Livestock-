# Frontend verification

Run the dependency-free module tests from the project root:

```sh
node --test tests/frontend/*.test.mjs
```

These are Node built-in unit tests of the real API client, immutable intent ledger,
epoch invalidation, exact decimal serialization/display and request contracts.
The API tests inject an in-memory fetch function. They are **not browser tests,
TCP tests, Docker tests or end-to-end acceptance evidence**.

## Browser checks to run against actual services

- Log in and out using a provisioned local account; verify the browser receives
  no bearer token and that a viewer has no write actions.
- At 320, 768, 1024 and 1440 CSS pixels, inspect overflow, Arabic RTL order,
  keyboard focus, dialog focus, labels, loading/error/empty states and console.
- Create known, estimated and unknown ages, including required null optional
  fields; choose valid same-species parents and record an individual weight.
- Receive feed, issue feed to an animal, void with an explicit reason/version,
  and inspect currency-separated acquisition and expense totals.
- Drop a mutation response after the service commits. Confirm the UI offers
  the frozen request for explicit retry with the identical key/body. Confirm
  that editing/recreating the action is blocked until retry or warned cancellation.
- Delay an old farm's read and then switch farms; confirm the late response is
  discarded. Repeat across session expiry/login and animal selection.

## Intent lifecycle

Pending requests live in memory only, bound to a session generation and farm.
Farm switching preserves pending requests for that farm. Session changes retire
them and cannot replay them into another account. The interface warns before
unloading an unresolved request and before discarding one. A browser crash or
forced reload loses in-memory requests; the operator must inspect the durable
server records before entering the operation again. No password, bearer token,
CSRF token or request body is saved in browser localStorage/sessionStorage.

The browser converts datetime-local input to an explicit offset timestamp and
shows that exact timestamp beside the field. Local dates in a daylight-saving
gap are rejected. During a repeated daylight-saving hour, the browser's earlier
occurrence is used and its explicit offset is shown before submission.

## Deliberate scope limits

This UI implements only local login, farms, animals, individual weights, feed
receipts, animal feed issues, explicit issue reversal and currency-separated
costs. There are no clinical, device ingest, group measurement, group feeding,
milk, ration optimization, Sahool, OIDC or currency conversion controls.
Supported receipt currencies are SAR, YER, USD, EUR, AED and QAR, using the local
slice's two-decimal money contract. Unknown age is never converted into a
fabricated birth date. Currency and decimal display do not use binary money math.
