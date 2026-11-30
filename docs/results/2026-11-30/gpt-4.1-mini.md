# Proofline run 20261130-174423

- Target: `shoplite` · model `gpt-4.1-mini` · status **completed**
- Cost: **$0.0699** in 37 LLM calls (author $0.0625, planner $0.0074)
- Duration: 1.7 min
- Plan: 39 test cases; tests authored in 12 modules
- Execution: 36 passed, 3 failed, 0 errors, 0 skipped in 4.7s · network violations: 0

## Failures (3)

Unconfirmed: each failure is a product bug, a test bug, flakiness or an environment problem until triage (reruns, then the Triage Analyst) decides.

- **us06.test_us06_add_to_cart::test_tc020_adding_product_exceeding_stock_rejected_409** (AC-06.3 · Adding product exceeding stock is rejected with 409)  
  `AssertionError: AC-06.3: add exceeding stock rejected 409 assert 422 == 409 + where 422 = <Response [422 Unprocessable Entity]>.status_code`
- **us08.test_us08_cart_totals::test_tc027_unknown_discount_code_rejected_and_removal_restores_total** (AC-08.4 · Unknown discount code rejected with 422 and removing code restores full total)  
  `AssertionError: AC-08.4: discount applied assert 0 > 0`
- **us09.test_us09_checkout_orders::test_tc030_checkout_stock_reduction_and_insufficient_stock_rejected** (AC-09.3 · Checkout reduces product stock; insufficient stock rejected with 409)  
  `AssertionError: add max stock to cart failed assert 422 == 201 + where 422 = <Response [422 Unprocessable Entity]>.status_code`

## Requirement coverage

33 of 37 acceptance criteria have at least one passing test.

| Criterion | Cases | Result |
| --- | --- | --- |
| AC-01.1 Registering with a new email and a password of at least 8 characters … | 1 | ✅ |
| AC-01.2 Registering an email that already exists, in any letter case, is reje… | 1 | ✅ |
| AC-01.3 A password shorter than 8 characters is rejected with 422. | 1 | ✅ |
| AC-02.1 Valid credentials return a bearer token that identifies the user on G… | 1 | ✅ |
| AC-02.2 A wrong password returns 401 with the message "invalid credentials" a… | 1 | ✅ |
| AC-02.3 Requests to protected endpoints without a valid token return 401. | 1 | ✅ |
| AC-02.4 In the web UI, a failed login shows "Invalid email or password." and … | 0 | **no case** |
| AC-03.1 Products are listed in id order with page and page_size (default 10, … | 2 | ✅ ✅ |
| AC-03.2 Filtering by category returns only that category; the match is case-i… | 1 | ✅ |
| AC-03.3 A page_size above 50 or a page below 1 is rejected with 422. | 2 | ✅ ✅ |
| AC-04.1 GET /api/products/{id} returns the product's name, description, categ… | 1 | ✅ |
| AC-04.2 An unknown product id returns 404 with the message "product not found… | 1 | ✅ |
| AC-05.1 The q parameter matches any part of the product name, ignoring letter… | 1 | ✅ |
| AC-05.2 A search with no match returns an empty list and total 0 (the UI show… | 1 | ✅ |
| AC-06.1 Adding a product returns the cart with the line's quantity and line t… | 1 | ✅ |
| AC-06.2 A quantity below 1 or above 10 is rejected with 422 and the cart is u… | 2 | ✅ ✅ |
| AC-06.3 Adding a product already in the cart increases its quantity; more tha… | 2 | ✅ ❌ |
| AC-06.4 Each user has their own cart; anonymous users get 401 (the UI redirec… | 1 | ✅ |
| AC-07.1 PATCH /api/cart/items/{product_id} sets the quantity (same 1–10 and s… | 1 | ✅ |
| AC-07.2 DELETE /api/cart/items/{product_id} removes the line; removing a prod… | 1 | ✅ |
| AC-08.1 The subtotal is the sum of all line totals (unit price × quantity). | 1 | ✅ |
| AC-08.2 The code SAVE10 (any letter case) takes 10% off the subtotal; the tot… | 1 | ✅ |
| AC-08.3 The discount is rounded half up to the nearest cent (10% of 1999 cent… | 1 | ✅ |
| AC-08.4 An unknown code is rejected with 422 "unknown discount code"; removin… | 1 | ❌ |
| AC-09.1 Checkout creates a pending order with the cart's lines and totals (20… | 1 | ✅ |
| AC-09.2 Checkout with an empty cart is rejected with 409 "cart is empty" and … | 1 | ✅ |
| AC-09.3 Checkout reduces each product's stock by the ordered quantity; if sto… | 1 | ❌ |
| AC-09.4 The order's created_at is the current time in UTC. | 1 | ✅ |
| AC-09.5 In the UI, the "Place order" button is disabled while the cart is emp… | 0 | **no case** |
| AC-10.1 GET /api/orders lists only the current user's orders, newest first. | 1 | ✅ |
| AC-10.2 Reading another user's order by id returns 404. | 1 | ✅ |
| AC-11.1 Cancelling a pending order sets its status to cancelled and returns i… | 1 | ✅ |
| AC-11.2 Cancelling an order that is already cancelled is rejected with 409 an… | 1 | ✅ |
| AC-11.3 Cancelling another user's order returns 404. | 1 | ✅ |
| AC-12.1 An admin can create a product (201) and update its fields with PATCH;… | 1 | ✅ |
| AC-12.2 Customers get 403 and anonymous users get 401 on product creation and… | 1 | ✅ |
| AC-12.3 A price of 0 or less, or negative stock, is rejected with 422. | 1 | ✅ |

## Seeded-bug benchmark (8 bugs)

- Detected: **7 of 8**
- Tests failing on the clean app (false alarms before triage): 3
- Test validity (pass on clean app): 36/39 = 92%

| Bug | Type | Story | Detected | Tests that caught it |
| --- | --- | --- | --- | --- |
| B01 Cart subtotal ignores quantities | api_logic | US-08 | ✅ | `test_tc024_cart_subtotal_sum_of_line_totals` |
| B02 Zero and negative quantities are accepted | api_logic | US-06 | ✅ | `test_tc017_add_product_quantity_below_1_rejected_422_cart_unchanged`, `test_tc022_patch_cart_item_sets_quantity_with_validation_and_stock_rules` |
| B03 Checkout of an empty cart creates an order | api_logic | US-09 | ✅ | `test_tc029_checkout_empty_cart_rejected` |
| B04 Checkout does not reduce stock | api_logic | US-09 | ✅ | `test_tc034_cancel_pending_order_sets_status_and_returns_stock` |
| B05 Order history shows other customers' orders | auth | US-10 | ❌ |  |
| B06 Customers can create products | auth | US-12 | ✅ | `test_tc038_customer_and_anonymous_forbidden_on_create_update` |
| B07 Discount is truncated instead of rounded | data | US-08 | ✅ | `test_tc025_discount_code_save10_applies_10_percent`, `test_tc026_discount_rounds_half_up` |
| B08 Unknown product id returns 500 | error_handling | US-04 | ✅ | `test_tc013_get_unknown_product_id_returns_404_with_message` |

Failing on the clean app:

- `us06.test_us06_add_to_cart::test_tc020_adding_product_exceeding_stock_rejected_409`
- `us08.test_us08_cart_totals::test_tc027_unknown_discount_code_rejected_and_removal_restores_total`
- `us09.test_us09_checkout_orders::test_tc030_checkout_stock_reduction_and_insufficient_stock_rejected`
