# Proofline run 20261130-195402-a197b7

- Target: `shoplite` · model `gpt-5-mini` · status **completed**
- Cost: **$0.1129** in 73 LLM calls (author $0.0694, author-ui $0.0181, explorer $0.0107, planner $0.0146)
- Duration: 4.3 min
- Plan: 42 test cases; tests authored in 17 modules
- Execution: 38 passed, 4 failed, 0 errors, 0 skipped in 38.1s · network violations: 0

## Failures (4)

Unconfirmed: each failure is a product bug, a test bug, flakiness or an environment problem until triage (reruns, then the Triage Analyst) decides.

- **us05_ui.test_us05_ui::test_tc015_search_no_matches_shows_empty_list_and_message[chromium]** (AC-05.2 · Search with no matches returns empty list and total 0 and UI shows message)
  `playwright._impl._errors.TimeoutError: Locator.fill: Timeout 30000ms exceeded. Call log: - waiting for get_by_role("textbox", name="Search products")`
- **us06_ui.test_us06_ui::test_tc019_each_user_has_own_cart_and_anonymous_redirects[chromium]** (AC-06.4 · Each user has own cart and anonymous add returns 401; UI redirects anonymous to login)
  `playwright._impl._errors.Error: Page.goto: Protocol error (Page.navigate): Cannot navigate to invalid URL Call log: - navigating to "/login", waiting until "lo…`
- **us06.test_us06_add_to_cart::test_tc018_increasing_quantity_and_conflicts** (AC-06.3 · Adding a product already in cart increases quantity; exceeding 10 or stock is rejected with 409)
  `AssertionError: AC-06.3: adding more than available stock must return 409 assert 422 == 409 + where 422 = <Response [422 Unprocessable Entity]>.status_code`
- **us09.test_us09_checkout::test_tc028_checkout_reduces_stock_and_rejects_when_insufficient** (AC-09.3 · Checkout reduces stock by ordered quantity; if stock insufficient checkout returns 409)
  `AssertionError: add_item expected 201, got 422 assert 422 == 201 + where 422 = <Response [422 Unprocessable Entity]>.status_code`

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
| AC-02.4 In the web UI, a failed login shows "Invalid email or password." and … | 1 | ✅ |
| AC-03.1 Products are listed in id order with page and page_size (default 10, … | 3 | ✅ ✅ ✅ |
| AC-03.2 Filtering by category returns only that category; the match is case-i… | 1 | ✅ |
| AC-03.3 A page_size above 50 or a page below 1 is rejected with 422. | 4 | ✅ ✅ ✅ ✅ |
| AC-04.1 GET /api/products/{id} returns the product's name, description, categ… | 1 | ✅ |
| AC-04.2 An unknown product id returns 404 with the message "product not found… | 1 | ✅ |
| AC-05.1 The q parameter matches any part of the product name, ignoring letter… | 1 | ✅ |
| AC-05.2 A search with no match returns an empty list and total 0 (the UI show… | 1 | ❌ |
| AC-06.1 Adding a product returns the cart with the line's quantity and line t… | 1 | ✅ |
| AC-06.2 A quantity below 1 or above 10 is rejected with 422 and the cart is u… | 1 | ✅ |
| AC-06.3 Adding a product already in the cart increases its quantity; more tha… | 1 | ❌ |
| AC-06.4 Each user has their own cart; anonymous users get 401 (the UI redirec… | 1 | ❌ |
| AC-07.1 PATCH /api/cart/items/{product_id} sets the quantity (same 1–10 and s… | 1 | ✅ |
| AC-07.2 DELETE /api/cart/items/{product_id} removes the line; removing a prod… | 1 | ✅ |
| AC-08.1 The subtotal is the sum of all line totals (unit price × quantity). | 1 | ✅ |
| AC-08.2 The code SAVE10 (any letter case) takes 10% off the subtotal; the tot… | 1 | ✅ |
| AC-08.3 The discount is rounded half up to the nearest cent (10% of 1999 cent… | 1 | ✅ |
| AC-08.4 An unknown code is rejected with 422 "unknown discount code"; removin… | 1 | ✅ |
| AC-09.1 Checkout creates a pending order with the cart's lines and totals (20… | 1 | ✅ |
| AC-09.2 Checkout with an empty cart is rejected with 409 "cart is empty" and … | 1 | ✅ |
| AC-09.3 Checkout reduces each product's stock by the ordered quantity; if sto… | 1 | ❌ |
| AC-09.4 The order's created_at is the current time in UTC. | 1 | ✅ |
| AC-09.5 In the UI, the "Place order" button is disabled while the cart is emp… | 1 | ✅ |
| AC-10.1 GET /api/orders lists only the current user's orders, newest first. | 1 | ✅ |
| AC-10.2 Reading another user's order by id returns 404. | 1 | ✅ |
| AC-11.1 Cancelling a pending order sets its status to cancelled and returns i… | 1 | ✅ |
| AC-11.2 Cancelling an order that is already cancelled is rejected with 409 an… | 1 | ✅ |
| AC-11.3 Cancelling another user's order returns 404. | 1 | ✅ |
| AC-12.1 An admin can create a product (201) and update its fields with PATCH;… | 1 | ✅ |
| AC-12.2 Customers get 403 and anonymous users get 401 on product creation and… | 1 | ✅ |
| AC-12.3 A price of 0 or less, or negative stock, is rejected with 422. | 1 | ✅ |

## Seeded-bug benchmark (20 bugs)

- Detected: **16 of 20**
- Tests failing on the clean app (false alarms before triage): 4
- Test validity (pass on clean app): 38/42 = 90%

| Bug | Type | Story | Detected | Tests that caught it |
| --- | --- | --- | --- | --- |
| B01 Cart subtotal ignores quantities | api_logic | US-08 | ✅ | `test_tc022_cart_subtotal_sums_lines` |
| B02 Zero and negative quantities are accepted | api_logic | US-06 | ✅ | `test_tc017_invalid_quantity_rejected_and_cart_unchanged`, `test_tc020_patch_cart_item_sets_quantity` |
| B03 Checkout of an empty cart creates an order | api_logic | US-09 | ✅ | `test_tc027_checkout_with_empty_cart_rejected_409` |
| B04 Checkout does not reduce stock | api_logic | US-09 | ✅ | `test_tc033_cancelling_pending_order_restores_stock` |
| B05 Order history shows other customers' orders | auth | US-10 | ✅ | `test_tc031_get_api_orders_lists_only_current_users_orders_newest_first` |
| B06 Customers can create products | auth | US-12 | ✅ | `test_tc037_customer_and_anonymous_forbidden_create_update` |
| B07 Discount is truncated instead of rounded | data | US-08 | ✅ | `test_tc024_discount_rounds_half_up_1999_to_200` |
| B08 Unknown product id returns 500 | error_handling | US-04 | ✅ | `test_tc013_unknown_product_shows_not_found_page[chromium]` |
| B09 Place order button enabled for an empty cart | ui | US-09 | ✅ | `test_tc030_place_order_disabled_when_cart_empty[chromium]` |
| B10 Wrong login shows the wrong message | ui | US-02 | ✅ | `test_tc007_failed_login_shows_message_and_stays_on_login[chromium]` |
| B11 Catalogue search box does nothing | ui | US-05 | ❌ |  |
| B12 Anonymous cart visit goes to the catalogue, not the login page | ui | US-06 | ❌ |  |
| B13 Customers can change product prices | auth | US-12 | ✅ | `test_tc037_customer_and_anonymous_forbidden_create_update` |
| B14 Customers can cancel other customers' orders | auth | US-11 | ✅ | `test_tc035_cancelling_another_users_order_returns_404` |
| B15 Order time is in UTC+1, not UTC | data | US-09 | ❌ |  |
| B16 Pages overlap by one product | data | US-03 | ❌ |  |
| B17 Unknown discount code crashes the cart | error_handling | US-08 | ✅ | `test_tc025_unknown_code_rejected_and_removal_restores_total` |
| B18 Removing a product that is not in the cart returns 500 | error_handling | US-07 | ✅ | `test_tc021_delete_cart_item_removes_line_and_404_on_missing` |
| B19 Product search is case-sensitive | api_logic | US-05 | ✅ | `test_tc014_search_q_matches_any_part_ignoring_case` |
| B20 Cancelling twice restocks twice | api_logic | US-11 | ✅ | `test_tc034_cancelling_already_cancelled_order_is_conflict_and_no_stock_change` |

Failing on the clean app:

- `us05_ui.test_us05_ui::test_tc015_search_no_matches_shows_empty_list_and_message[chromium]`
- `us06.test_us06_add_to_cart::test_tc018_increasing_quantity_and_conflicts`
- `us06_ui.test_us06_ui::test_tc019_each_user_has_own_cart_and_anonymous_redirects[chromium]`
- `us09.test_us09_checkout::test_tc028_checkout_reduces_stock_and_rejects_when_insufficient`
