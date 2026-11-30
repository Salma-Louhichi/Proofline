# ADR-007: The browser runs in its own sandbox; tests use roles and names from an Explorer's site map

Status: accepted · 2026-11-30

## Context

UI tests need two things a model cannot guess: what the pages look like and how
to find their elements. Generated UI tests are notoriously brittle when they
rely on CSS paths. And a browser driven by a model reads untrusted pages, so it
must not be able to go anywhere else.

## Decision

- **Explorer agent** with Microsoft's Playwright MCP server. It reads the
  accessibility tree (`browser_snapshot`) and records a site map: routes,
  purpose, and every interactive element as ARIA role + accessible name, plus
  states that matter (disabled buttons, error messages, redirects). It never
  records CSS selectors or snapshot refs.
- **The browser is sandboxed like test code.** Playwright MCP runs in a
  throwaway container started per exploration through `docker run -i` (stdio),
  on the internal sandbox network: no route out, read-only filesystem, all
  capabilities dropped, `no-new-privileges`, memory and process limits.
  `--allowed-origins` adds an in-browser check, and `--isolated` keeps the
  profile in memory. The image is pinned by digest.
- **Least privilege for the Explorer:** navigation, snapshots, clicks, typing,
  forms and key presses only. `browser_evaluate`, `browser_run_code_unsafe`,
  uploads, network inspection and tabs are filtered out before the model sees
  the tool list (a test checks that).
- **UI Test Author** writes pytest-playwright tests with page objects and only
  `get_by_role` / `get_by_label` / `get_by_text` locators taken from the site map,
  and assertions with `expect` (auto-waiting). It never drives the browser
  itself, for the same reason the API Author never sees pass/fail (ADR-004).
- Browser tests run in the regular sandbox runner (Chromium headless shell
  added to the image); on read-only targets they are skipped, because a
  browser can submit forms.
- If exploration fails, only the UI stories fail; API authoring continues.

## Consequences

- Tests survive markup changes that keep roles and names stable.
- The runner image grows to about 1.3 GB.
- The Explorer adds about 10–20 browser actions per run; its cost is small next
  to authoring (about $0.02 with gpt-5-mini).
- Role names still have traps a model gets wrong (`<input type=search>` is a
  "searchbox", not a "textbox"); triage and repair handle those (week 5).
