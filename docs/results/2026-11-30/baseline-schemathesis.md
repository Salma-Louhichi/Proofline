## Schemathesis baseline

| Schemathesis baseline (no LLM) | 2 / 20 | 11 | n/a | n/a | $0.00 | 8 |

- Failing checks on the clean app (false reports): 11
- Found = the variant fails a check the clean app passes (lenient: no story mapping)

| Bug | Type | Found | New failing checks |
| --- | --- | --- | --- |
| B01 | api_logic | ❌ |  |
| B02 | api_logic | ❌ |  |
| B03 | api_logic | ❌ |  |
| B04 | api_logic | ❌ |  |
| B05 | auth | ❌ |  |
| B06 | auth | ✅ | `PATCH /api/cart/items/{product_id} · ST103` |
| B07 | data | ❌ |  |
| B08 | error_handling | ✅ | `GET /api/products/{product_id} · ST101, ST103` |
| B09 | ui | ❌ |  |
| B10 | ui | ❌ |  |
| B11 | ui | ❌ |  |
| B12 | ui | ❌ |  |
| B13 | auth | ❌ |  |
| B14 | auth | ❌ |  |
| B15 | data | ❌ |  |
| B16 | data | ❌ |  |
| B17 | error_handling | ❌ |  |
| B18 | error_handling | ❌ |  |
| B19 | api_logic | ❌ |  |
| B20 | api_logic | ❌ |  |
