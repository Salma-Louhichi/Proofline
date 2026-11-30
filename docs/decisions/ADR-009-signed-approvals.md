# ADR-009: Human approval is a signed token checked at the point of publication

Status: accepted · 2026-11-30

## Context

"Humans approve before anything goes live" is easy to claim and easy to
bypass: a status flag in a database can be flipped by any component with write
access, and an approved bug report can be edited after the approval. The
check has to happen where the side effect happens, and it has to bind the
decision to the exact content.

## Decision

- Two gates. Gate 1 (optional, `plan_review`): the run parks in `plan_review`
  until a human approves or edits the plan. Gate 2: the run parks in
  `awaiting_approval` until every drafted bug report, every uncertain triage
  verdict and the test pull request have a human decision. Parked runs are
  never claimed by workers.
- Each approval produces a token: an Ed25519 signature over the run id, the
  item kind and id, the approver, the time and the SHA-256 of the exact content
  (issue title and body, or the test files).
- Only the API (review pages, REST, `proofline review`) holds the private key.
  The worker holds the public key and passes the stored token to `tracker-mcp`,
  which verifies the signature, the item, the content hash and the age (7 days)
  before calling GitHub. Editing a report after approval, forging a token, or
  replaying one for another item is refused.
- The review pages authenticate with the API token exchanged for an
  HttpOnly, SameSite=Strict cookie, and refuse POSTs whose Origin is another
  site.

## Consequences

- A compromised worker or model cannot publish anything a human did not see.
- Rejections are recorded with a reason, which becomes training data for prompt
  changes (for example the duplicate report that led to `reporter.v2`).
- An approver can edit a report before approving; the signature covers the
  edited version.
