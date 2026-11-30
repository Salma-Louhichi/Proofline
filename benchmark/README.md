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

12 more (UI, auth, data, error-handling regressions) are added in week 4, for 20
in total. How the bugs are stored and verified: [ADR-003](../docs/decisions/ADR-003-seeded-bugs-as-patches.md).

```bash
uv run proofline bench check            # all bugs
uv run proofline bench check --only B07 # one bug
uv run proofline bench branches         # create bug/* branches from main
```
