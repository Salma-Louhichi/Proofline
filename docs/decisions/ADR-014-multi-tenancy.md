# ADR-014: Organizations are separated in the database, at sign-in and on the network

Status: accepted · 2026-12-05

## Context

Proofline was built for one team: one shared API token, one list of targets in
`targets.yaml`, one sandbox network. Serving several companies means that a
company must never see, change or test another company's data or applications,
even if a page, a query or a test has a bug. A single check in the web layer
would not be enough. The separation has to hold in each layer that could leak:
the database, sign-in, what may be tested, and the network the tests run on.

## Decision

- **Organizations own everything.** `organizations`, `users`, `memberships`
  (roles: owner, admin, reviewer, viewer), `invitations`, `projects` and
  `api_keys` are new tables. Every run table (`runs`, `run_events`,
  `story_work`, `test_files`, `failures`, `bug_reports`, `approvals`) has an
  `org_id`. Existing data moves to a default organization.
- **One scope per request, enforced twice.** Each request or run sets a scope
  (`proofline/tenancy.py`): the signed-in person's organization, the API key's
  organization, or the run's organization in the worker. Requests start with
  no scope, which denies everything. The repository adds `org_id = <scope>`
  to every query on a tenant table and stamps it on every insert, refusing a
  write for another organization. PostgreSQL then checks the same thing:
  row-level security policies on every tenant table compare `org_id` with a
  setting the session sets at the start of each transaction, under a role
  without `BYPASSRLS`. A query that forgets the filter still returns nothing.
- **Sign-in through the customer's identity provider.** OpenID Connect
  (authorization code with PKCE; state, nonce and signature checked against the
  provider's keys) replaces the shared token for people. Sessions are
  server-side: the cookie holds a random id, the database only its hash, and
  sign-out deletes it. Invitations are accepted only for addresses the
  provider says are verified. Approvals now carry the user's id and the
  organization, inside the signed token (ADR-009).
- **API keys per organization.** CI uses `pl_…` keys, stored as SHA-256,
  shown once and revocable. The old API token still works and acts for the
  default organization (local use, the benchmark).
- **Projects instead of `targets.yaml` for customers.** An owner or admin
  creates a project in the app (base URL, stories, OpenAPI). It cannot run
  until the organization proves it controls the host: a DNS TXT record
  `_proofline.<host>` or a file at `/.well-known/proofline-verification.txt`.
  Private, loopback and link-local addresses are refused. A run freezes the
  project as it was. The engine checks again, before starting, that the
  domain is still verified for that host.
- **One sandbox network per run.** Each run gets its own internal Docker
  network, labelled with the organization and the run. Only that run's test
  containers, its browser and one route to its target join it. A registered
  container target is connected under its host name. A customer's application
  is reached through a small forwarder that answers to the application's host
  name and connects to one address and port, which is resolved and checked
  against private ranges when the run starts. The network is removed when the
  run stops or waits for a human.

## Options considered

- **A database per organization.** This is the strongest separation, but it
  means migrations, connection pools and backups multiplied by the number of
  customers, which is heavy for a product at this size. Row-level security
  gives a database-enforced boundary with one schema. Moving one large
  customer to their own database later is still possible.
- **The application filter alone.** It is simpler, but one forgotten `where`
  clause leaks data. With RLS, that bug returns no rows instead.
- **Building sign-in in-house (passwords, MFA, recovery).** Companies already
  run an identity provider and expect single sign-on. OIDC means Proofline
  never stores a password.
- **One shared sandbox network with per-test firewall rules.** Docker
  networks are cheap and give the same separation with no extra rules to get
  wrong.

## Consequences

- Each layer was tested by trying to cross the boundary:
  - SQLite tests for the ORM scope;
  - a PostgreSQL integration test that reads and writes across organizations
    with raw SQL;
  - web tests with a fake identity provider (forged state, nonce and
    signature; one organization opening another's run, project or key);
  - a Docker test where a run reaches its own target but not the application
    next to it.
- The table owner and migrations bypass RLS (the policies are not `FORCE`d).
  The application connects as the owner but switches to the `proofline_app`
  role in every transaction. A deployment that wants stronger separation can
  connect as a separate login role.
- Projects keep their inputs in the database, and runs copy them, so a worker
  on another machine can run them without a shared file system.
- On Azure, the sandbox is a Container Apps Job per test batch (ADR-012) and
  the per-run Docker network does not apply. Isolation there comes from the
  job and the subnet.
- The forwarder resolves the host once per run, so a DNS change during a run
  does not move the tests to another address.
