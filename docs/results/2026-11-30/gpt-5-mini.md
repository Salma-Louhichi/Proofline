# Proofline run 20261130-174036

- Target: `shoplite` · model `gpt-5-mini` · status **completed**
- Cost: **$0.0902** in 39 LLM calls (author $0.0765, planner $0.0137)
- Duration: 2.2 min
- Plan: 35 test cases; tests authored in 13 modules
- Execution: 34 passed, 1 failed, 0 errors, 0 skipped in 3.3s · network violations: 0

## Failures (1)

Unconfirmed: each failure is a product bug, a test bug, flakiness or an environment problem until triage (reruns, then the Triage Analyst) decides.

- **us11.test_us11_cancel_order::test_tc030_cancelling_pending_order_returns_items_to_stock** (AC-11.1 · Cancelling a pending order sets status to cancelled and returns items to stock)  
  `AssertionError: AC-11.1: product stock restored by order quantity assert 25 == (25 + 2)`

## Requirement coverage

34 of 37 acceptance criteria have at least one passing test.

| Criterion | Cases | Result |
| --- | --- | --- |
| AC-01.1 Registering with a new email and a password of at least 8 characters … | 1 | ✅ |
| AC-01.2 Registering an email that already exists, in any letter case, is reje… | 1 | ✅ |
| AC-01.3 A password shorter than 8 characters is rejected with 422. | 1 | ✅ |
| AC-02.1 Valid credentials return a bearer token that identifies the user on G… | 1 | ✅ |
| AC-02.2 A wrong password returns 401 with the message "invalid credentials" a… | 1 | ✅ |
| AC-02.3 Requests to protected endpoints without a valid token return 401. | 1 | ✅ |
| AC-02.4 In the web UI, a failed login shows "Invalid email or password." and … | 0 | **no case** |
| AC-03.1 Products are listed in id order with page and page_size (default 10, … | 1 | ✅ |
| AC-03.2 Filtering by category returns only that category; the match is case-i… | 1 | ✅ |
| AC-03.3 A page_size above 50 or a page below 1 is rejected with 422. | 1 | ✅ |
| AC-04.1 GET /api/products/{id} returns the product's name, description, categ… | 1 | ✅ |
| AC-04.2 An unknown product id returns 404 with the message "product not found… | 1 | ✅ |
| AC-05.1 The q parameter matches any part of the product name, ignoring letter… | 1 | ✅ |
| AC-05.2 A search with no match returns an empty list and total 0 (the UI show… | 1 | ✅ |
| AC-06.1 Adding a product returns the cart with the line's quantity and line t… | 1 | ✅ |
| AC-06.2 A quantity below 1 or above 10 is rejected with 422 and the cart is u… | 1 | ✅ |
| AC-06.3 Adding a product already in the cart increases its quantity; more tha… | 1 | ✅ |
| AC-06.4 Each user has their own cart; anonymous users get 401 (the UI redirec… | 1 | ✅ |
| AC-07.1 PATCH /api/cart/items/{product_id} sets the quantity (same 1–10 and s… | 1 | ✅ |
| AC-07.2 DELETE /api/cart/items/{product_id} removes the line; removing a prod… | 1 | ✅ |
| AC-08.1 The subtotal is the sum of all line totals (unit price × quantity). | 1 | ✅ |
| AC-08.2 The code SAVE10 (any letter case) takes 10% off the subtotal; the tot… | 1 | ✅ |
| AC-08.3 The discount is rounded half up to the nearest cent (10% of 1999 cent… | 1 | ✅ |
| AC-08.4 An unknown code is rejected with 422 "unknown discount code"; removin… | 1 | ✅ |
| AC-09.1 Checkout creates a pending order with the cart's lines and totals (20… | 1 | ✅ |
| AC-09.2 Checkout with an empty cart is rejected with 409 "cart is empty" and … | 1 | ✅ |
| AC-09.3 Checkout reduces each product's stock by the ordered quantity; if sto… | 1 | ✅ |
| AC-09.4 The order's created_at is the current time in UTC. | 1 | ✅ |
| AC-09.5 In the UI, the "Place order" button is disabled while the cart is emp… | 0 | **no case** |
| AC-10.1 GET /api/orders lists only the current user's orders, newest first. | 1 | ✅ |
| AC-10.2 Reading another user's order by id returns 404. | 1 | ✅ |
| AC-11.1 Cancelling a pending order sets its status to cancelled and returns i… | 1 | ❌ |
| AC-11.2 Cancelling an order that is already cancelled is rejected with 409 an… | 1 | ✅ |
| AC-11.3 Cancelling another user's order returns 404. | 1 | ✅ |
| AC-12.1 An admin can create a product (201) and update its fields with PATCH;… | 1 | ✅ |
| AC-12.2 Customers get 403 and anonymous users get 401 on product creation and… | 1 | ✅ |
| AC-12.3 A price of 0 or less, or negative stock, is rejected with 422. | 1 | ✅ |

## Seeded-bug benchmark (8 bugs)

- Detected: **8 of 8**
- Tests failing on the clean app (false alarms before triage): 1
- Test validity (pass on clean app): 34/35 = 97%

| Bug | Type | Story | Detected | Tests that caught it |
| --- | --- | --- | --- | --- |
| B01 Cart subtotal ignores quantities | api_logic | US-08 | ✅ | `test_tc020_cart_subtotal_sum_of_lines` |
| B02 Zero and negative quantities are accepted | api_logic | US-06 | ✅ | `test_tc015_invalid_quantity_rejected_and_cart_unchanged`, `test_tc018_patch_sets_quantity_and_validates` |
| B03 Checkout of an empty cart creates an order | api_logic | US-09 | ✅ | `test_tc025_checkout_empty_cart_rejected` |
| B04 Checkout does not reduce stock | api_logic | US-09 | ✅ | `test_tc026_checkout_reduces_stock_and_rejects_if_insufficient` |
| B05 Order history shows other customers' orders | auth | US-10 | ✅ | `test_tc028_get_orders_lists_only_current_users_orders_newest_first` |
| B06 Customers can create products | auth | US-12 | ✅ | `test_tc034_customer_and_anonymous_cannot_create_or_update` |
| B07 Discount is truncated instead of rounded | data | US-08 | ✅ | `test_tc021_apply_save10_gives_10_percent_off`, `test_tc022_discount_rounds_half_up_for_1999` |
| B08 Unknown product id returns 500 | error_handling | US-04 | ✅ | `test_tc011_unknown_product_returns_404_message` |

Failing on the clean app:

- `us11.test_us11_cancel_order::test_tc030_cancelling_pending_order_returns_items_to_stock`
