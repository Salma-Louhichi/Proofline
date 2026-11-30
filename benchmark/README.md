# Benchmark

Proofline is scored on applications with bugs planted on purpose, so the right
answer is known and results can be reported as "found X of N with Y false
reports for $Z".

## ShopLite

[`shoplite/`](shoplite) is a small shop: a FastAPI REST API under `/api` and a
server-rendered UI. What the agents receive:

- [`stories.yaml`](shoplite/stories.yaml): 12 user stories, 37 acceptance criteria, test users
- [`openapi.json`](shoplite/openapi.json): the API contract
- the URL of a running instance (`http://shoplite:8000` on the sandbox network)

They never receive ShopLite's source, [`bugs.yaml`](bugs.yaml) or the patches.

Run it: `make up` (Docker), or
`cd benchmark/shoplite && SHOPLITE_TEST_MODE=1 uv run --project ../.. uvicorn shoplite.app:create_app --factory`.

`SHOPLITE_TEST_MODE=1` adds `POST /api/test/reset`, which restores the seed data
between tests.

## Seeded bugs

20 bugs, mixed as planned: 6 API logic, 4 auth, 4 UI, 3 data, 3 error-handling
regressions. Several are subtle on purpose (rounding, a time-zone offset,
overlapping pages, a permission check missing on update but not on create).

| Id | Story | Type | Bug |
| --- | --- | --- | --- |
| B01 | US-08 | api_logic | Cart subtotal ignores quantities |
| B02 | US-06 | api_logic | Zero and negative quantities are accepted |
| B03 | US-09 | api_logic | Checkout of an empty cart creates an order |
| B04 | US-09 | api_logic | Checkout does not reduce stock |
| B05 | US-10 | auth | Order history shows other customers' orders |
| B06 | US-12 | auth | Customers can create products |
| B07 | US-08 | data | Discount is truncated instead of rounded |
| B08 | US-04 | error_handling | Unknown product id returns 500 |
| B09 | US-09 | ui | Place order button enabled for an empty cart |
| B10 | US-02 | ui | Wrong login shows the wrong message |
| B11 | US-05 | ui | Catalogue search box does nothing |
| B12 | US-06 | ui | Anonymous cart visit goes to the catalogue, not the login page |
| B13 | US-12 | auth | Customers can change product prices |
| B14 | US-11 | auth | Customers can cancel other customers' orders |
| B15 | US-09 | data | Order time is in UTC+1, not UTC |
| B16 | US-03 | data | Pages overlap by one product |
| B17 | US-08 | error_handling | Unknown discount code crashes the cart |
| B18 | US-07 | error_handling | Removing a product that is not in the cart returns 500 |
| B19 | US-05 | api_logic | Product search is case-sensitive |
| B20 | US-11 | api_logic | Cancelling twice restocks twice |

How the bugs are stored and verified: [ADR-003](../docs/decisions/ADR-003-seeded-bugs-as-patches.md).

```bash
uv run proofline bench check            # all bugs
uv run proofline bench check --only B07 # one bug
uv run proofline bench branches         # create bug/* branches from main
```
