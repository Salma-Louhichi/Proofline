# Proofline GitHub Action

Tests your staging or preview environment with Proofline's QA agents on every
pull request or deploy, and reports back where your team already looks:

- **A check**: the job fails when bug reports are waiting for a decision
  (`fail-on: bugs`, the default), only when the run itself failed
  (`fail-on: errors`), or never.
- **One comment on the pull request**, updated on each push, with the bug
  reports, the test counts, a link to approve and a download of everything.
- **A summary** on the workflow run page.

Proofline is only called inbound, so this works even when your Proofline has
no internet egress.

## On pull requests (a preview environment per pull request)

```yaml
on: pull_request
permissions:
  pull-requests: write
jobs:
  proofline:
    runs-on: ubuntu-latest
    steps:
      - uses: Salma-Louhichi/Proofline/action@main
        with:
          api-url: ${{ vars.PROOFLINE_URL }}
          api-key: ${{ secrets.PROOFLINE_KEY }}
          project: checkout-staging
```

## After each deploy to staging

```yaml
on:
  workflow_run:
    workflows: [deploy-staging]
    types: [completed]
jobs:
  proofline:
    if: ${{ github.event.workflow_run.conclusion == 'success' }}
    runs-on: ubuntu-latest
    steps:
      - uses: Salma-Louhichi/Proofline/action@main
        with:
          api-url: ${{ vars.PROOFLINE_URL }}
          api-key: ${{ secrets.PROOFLINE_KEY }}
          project: checkout-staging
          fail-on: errors
```

## Setup

1. In Proofline, create the project and prove its domain is yours. Give it
   *Test access* if your API needs a signed-in user.
2. *Settings → API keys → Create key*. Copy the `pl_…` key (shown once) into
   your repository's secrets as `PROOFLINE_KEY`.
3. Add your Proofline address as the variable `PROOFLINE_URL`.

Outputs: `run-id`, `state`, `bug-reports`, `passed`.
