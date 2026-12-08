# ADR-015: Sign-in works without the server calling the identity provider

Status: accepted · 2026-12-08

## Context

ADR-014 added sign-in through each organization's identity provider, using the
authorization code flow. The server calls the provider three times: it reads
the provider's metadata, fetches its signing keys, and exchanges the code for
an ID token. On Azure the apps share a subnet whose network rules deny internet
egress except Azure service tags (ADR-012). That keeps generated tests from
reaching the internet. It also keeps the API from reaching Auth0, Okta or any
provider outside Azure, so sign-in timed out (`ConnectTimeout`).

## Decision

- **Pin what the server would fetch.** When `PROOFLINE_OIDC_METADATA` is set
  (JSON: issuer, authorization endpoint, public signing keys), the server never
  calls the provider. The deploy workflow, which has internet access, fetches
  the provider's discovery document and keys and passes them to the app through
  Terraform. The keys are public, so this is configuration, not a secret.
- **Ask for the ID token itself, posted back.** In this mode the server asks for
  `response_type=id_token` with `response_mode=form_post`. The provider signs the
  ID token and the browser posts it to `POST /auth/callback`. There is no code
  to exchange, so no client secret and no PKCE. There is no access token either,
  and posting keeps the ID token out of URLs, history and logs.
- **The same checks as before.** The ID token's signature is checked against
  the pinned keys, along with issuer, audience, expiry and the nonce from the
  signed login cookie. The state must match that cookie too. So a token from
  another sign-in, another application or another browser is refused.
- **The login cookie is `SameSite=None; Secure` in this mode.** The provider's
  page posts from another site, and a `Lax` cookie would not come with that
  request. The cookie is HttpOnly, limited to `/auth`, signed, and valid for 10
  minutes. It only carries the state and nonce. The callback has no same-origin
  check because the request comes from the provider's site; the state and
  nonce take that role. The session cookie stays `Lax`.
- **The code flow stays the default.** Local and docker compose deployments
  can reach the provider and keep the code flow with PKCE. The deploy pins the
  metadata unless the repository variable `OIDC_PIN_METADATA` is `false`.

## Options considered

| Option | Why not |
| --- | --- |
| Allow egress to the provider in the network rules | The provider (Auth0) is behind a CDN with changing addresses; a rule broad enough to cover it opens the sandbox subnet to much of the internet |
| An egress proxy or NAT gateway with an allow-list by host name | Another always-on component on a student subscription, for a few requests per sign-in |
| Use Microsoft Entra ID, which the service tag already allows | Needs a directory where apps can be registered; customers also use other providers |
| Implicit flow returning the token in the URL fragment | Needs JavaScript on the callback page, which the page security policy forbids; puts the token in browser history |

## Consequences

- Sign-in works on Azure with any OpenID Connect provider, and the subnet stays
  closed.
- When the provider rotates its signing keys, sign-in fails with a message that
  says to redeploy, until the next deploy pins the new keys. Providers publish
  the next key before using it, so a regular deploy usually picks it up in time.
- The provider must allow the ID-token response for this application. In Auth0
  that is the *Implicit* grant type (*Advanced Settings → Grant Types*).
- Tests: `tests/unit/test_sealed_sign_in.py` runs the flow with a provider that
  fails the test if the server calls it, and checks forged, replayed, misdirected
  and re-keyed tokens.
