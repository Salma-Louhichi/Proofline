# Billing with Stripe

Proofline never calls Stripe. Customers pay on Stripe's hosted pages, and
Stripe tells Proofline what happened through a signed webhook, which reaches
Proofline inbound. That is why billing works on the Azure deployment, whose
apps have no internet egress.

## The plans

Defined in [`src/proofline/usage.py`](../src/proofline/usage.py):

| Plan | Price | Runs / month | Model use included | Projects |
| --- | --- | --- | --- | --- |
| Free | $0 | 20 | $5 | 1 |
| Team | $49 | 300 | $60 | 5 |
| Business | $199 | 1,500 | $300 | 25 |

Usage is included in the plan rather than metered: over the month's runs or
model budget, runs stop until the next month or an upgrade (Settings → Usage).
Metered overage would need Proofline to report usage to Stripe's API, which
the sealed network does not allow.

## Set up Stripe (test mode first)

1. **Products and prices.** In Stripe, create a product *Proofline Team* with a
   monthly price of $49, and *Proofline Business* at $199. Copy each price id
   (`price_…`).
2. **Payment Links.** Create one Payment Link per price. Proofline opens it
   with `?client_reference_id=<organization id>`, so Stripe reports back which
   organization paid. Copy the two links (`https://buy.stripe.com/…`).
3. **Customer portal.** In *Settings → Billing → Customer portal*, turn on the
   login link and copy it (`https://billing.stripe.com/p/login/…`). Customers
   change plans, cards and see invoices there.
4. **Webhook.** In *Developers → Webhooks*, add the endpoint
   `<public address>/billing/stripe/webhook` with the events
   `checkout.session.completed`, `customer.subscription.created`,
   `customer.subscription.updated` and `customer.subscription.deleted`. Copy
   its signing secret (`whsec_…`).
5. **Give them to the deployment.** In the repository's *Settings → Secrets
   and variables → Actions*:

   | Kind | Name | Value |
   | --- | --- | --- |
   | Variable | `STRIPE_LINK_TEAM` | the Team Payment Link |
   | Variable | `STRIPE_LINK_BUSINESS` | the Business Payment Link |
   | Variable | `STRIPE_PRICE_TEAM` | the Team price id |
   | Variable | `STRIPE_PRICE_BUSINESS` | the Business price id |
   | Variable | `STRIPE_PORTAL_URL` | the customer portal login link |
   | Secret | `STRIPE_WEBHOOK_SECRET` | the webhook's signing secret |

   The next deploy passes them to the app; the secret goes to Key Vault. For a
   local run, set the same values as `PROOFLINE_STRIPE_*` in `.env`.

## What happens

- *Choose Team* on Settings → Usage opens the Payment Link. After payment,
  Stripe sends `checkout.session.completed` (the organization, its customer
  and subscription) and a subscription event (its price and status).
- The organization's plan follows the subscription's price while it is
  `active` or `trialing`; `past_due` keeps the plan while Stripe retries the
  card; `canceled`, `unpaid` or a deleted subscription return it to Free.
- Every call is checked against the signing secret, and one more than five
  minutes old is refused. Events may arrive twice or out of order: a
  subscription event for a customer not linked yet is answered *409*, and
  Stripe retries it.
