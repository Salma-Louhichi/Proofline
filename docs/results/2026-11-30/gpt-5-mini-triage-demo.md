# Proofline run 20261130-205000-68f41e

- Target: `shoplite-demo` · model `gpt-5-mini` · status **awaiting_approval**
- Cost: **$0.1388** in 92 LLM calls (author $0.0712, author-ui $0.0160, explorer $0.0128, planner $0.0151, repair $0.0070, reporter $0.0085, triage $0.0082)
- Duration: 6.5 min
- Plan: 40 test cases; tests authored in 16 modules
- Authoring failed for: US-11
- Execution: 31 passed, 6 failed, 0 errors, 0 skipped in 28.7s · network violations: 0

## Triage (6 failures)

Each failure was rerun 3 times before any model looked at it; rules decide flakiness and environment problems, the Triage Analyst decides the rest, and verdicts below 0.7 confidence go to a human.

| Test | Verdict | Confidence | Decided by | Status | Repairs |
| --- | --- | --- | --- | --- | --- |
| `us02_ui.test_us02_ui::test_tc007_failed_login_shows_message_and_stays_on_login_page[chromium]` | product_bug | 0.92 | analyst | confirmed | 0 |
| `us05_ui.test_us05_ui::test_tc039_no_results_shows_empty_message[chromium]` | product_bug | 0.88 | analyst | confirmed | 0 |
| `us08.test_us08_cart_totals::test_tc022_applying_save10_gives_10_percent_discount` | product_bug | 0.90 | analyst | confirmed | 0 |
| `us08.test_us08_cart_totals::test_tc023_discount_rounding_half_up_1999_to_200` | product_bug | 0.92 | analyst | confirmed | 0 |
| `us09.test_us09_checkout::test_tc027_checkout_reduces_stock_and_rejects_when_insufficient` | product_bug | 0.90 | analyst | confirmed | 0 |
| `us09.test_us09_checkout::test_tc028_order_created_at_is_current_utc` | test_bug | 0.90 | analyst | repaired ✅ | 1 |

## Bug reports (5)

- **Failed login shows 'Login failed.' instead of required message** (major, AC-02.4): draft
- **Products list not empty when search yields no matches** (major, AC-05.2): draft
- **SAVE10 discount rounded incorrectly (returns 399 cents instead of half-up 400)** (major, AC-08.2): draft
- **SAVE10 yields 199¢ discount for 1999¢ subtotal (should round to 200¢)** (major, AC-08.3): draft
- **Checkout does not reduce product stock after successful order** (major, AC-09.3): draft

## Requirement coverage

29 of 37 acceptance criteria have at least one passing test.

| Criterion | Cases | Result |
| --- | --- | --- |
| AC-01.1 Registering with a new email and a password of at least 8 characters … | 1 | ✅ |
| AC-01.2 Registering an email that already exists, in any letter case, is reje… | 1 | ✅ |
| AC-01.3 A password shorter than 8 characters is rejected with 422. | 1 | ✅ |
| AC-02.1 Valid credentials return a bearer token that identifies the user on G… | 1 | ✅ |
| AC-02.2 A wrong password returns 401 with the message "invalid credentials" a… | 1 | ✅ |
| AC-02.3 Requests to protected endpoints without a valid token return 401. | 1 | ✅ |
| AC-02.4 In the web UI, a failed login shows "Invalid email or password." and … | 1 | ❌ |
| AC-03.1 Products are listed in id order with page and page_size (default 10, … | 1 | ✅ |
| AC-03.2 Filtering by category returns only that category; the match is case-i… | 1 | ✅ |
| AC-03.3 A page_size above 50 or a page below 1 is rejected with 422. | 1 | ✅ |
| AC-04.1 GET /api/products/{id} returns the product's name, description, categ… | 1 | ✅ |
| AC-04.2 An unknown product id returns 404 with the message "product not found… | 2 | ✅ ✅ |
| AC-05.1 The q parameter matches any part of the product name, ignoring letter… | 1 | ✅ |
| AC-05.2 A search with no match returns an empty list and total 0 (the UI show… | 2 | ✅ ❌ |
| AC-06.1 Adding a product returns the cart with the line's quantity and line t… | 1 | ✅ |
| AC-06.2 A quantity below 1 or above 10 is rejected with 422 and the cart is u… | 1 | ✅ |
| AC-06.3 Adding a product already in the cart increases its quantity; more tha… | 1 | ✅ |
| AC-06.4 Each user has their own cart; anonymous users get 401 (the UI redirec… | 2 | ✅ ✅ |
| AC-07.1 PATCH /api/cart/items/{product_id} sets the quantity (same 1–10 and s… | 1 | ✅ |
| AC-07.2 DELETE /api/cart/items/{product_id} removes the line; removing a prod… | 1 | ✅ |
| AC-08.1 The subtotal is the sum of all line totals (unit price × quantity). | 1 | ✅ |
| AC-08.2 The code SAVE10 (any letter case) takes 10% off the subtotal; the tot… | 1 | ❌ |
| AC-08.3 The discount is rounded half up to the nearest cent (10% of 1999 cent… | 1 | ❌ |
| AC-08.4 An unknown code is rejected with 422 "unknown discount code"; removin… | 1 | ✅ |
| AC-09.1 Checkout creates a pending order with the cart's lines and totals (20… | 1 | ✅ |
| AC-09.2 Checkout with an empty cart is rejected with 409 "cart is empty" and … | 1 | ✅ |
| AC-09.3 Checkout reduces each product's stock by the ordered quantity; if sto… | 1 | ❌ |
| AC-09.4 The order's created_at is the current time in UTC. | 1 | ❌ |
| AC-09.5 In the UI, the "Place order" button is disabled while the cart is emp… | 1 | ✅ |
| AC-10.1 GET /api/orders lists only the current user's orders, newest first. | 1 | ✅ |
| AC-10.2 Reading another user's order by id returns 404. | 1 | ✅ |
| AC-11.1 Cancelling a pending order sets its status to cancelled and returns i… | 1 | not run |
| AC-11.2 Cancelling an order that is already cancelled is rejected with 409 an… | 1 | not run |
| AC-11.3 Cancelling another user's order returns 404. | 1 | not run |
| AC-12.1 An admin can create a product (201) and update its fields with PATCH;… | 1 | ✅ |
| AC-12.2 Customers get 403 and anonymous users get 401 on product creation and… | 1 | ✅ |
| AC-12.3 A price of 0 or less, or negative stock, is rejected with 422. | 1 | ✅ |
