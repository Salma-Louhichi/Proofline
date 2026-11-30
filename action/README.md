# Proofline GitHub Action

Runs Proofline's QA agents against a test (preview) environment from a pull
request, waits until the run finishes or waits for a human, and comments a
summary on the pull request with a link to the review page. Nothing is filed
until a human approves it there.

```yaml
on: pull_request
permissions:
  pull-requests: write
jobs:
  proofline:
    runs-on: ubuntu-latest
    steps:
      - uses: Salma-Louhichi/Proofline/action@v1
        with:
          api-url: ${{ vars.PROOFLINE_API_URL }}
          api-token: ${{ secrets.PROOFLINE_API_TOKEN }}
          target: shoplite-pr-${{ github.event.pull_request.number }}
          max-usd: "1.50"
```

Outputs: `run-id`, `state` (`completed`, `awaiting_approval`, `failed`, ...),
`bug-reports`. The step fails only if the run failed or hit its budget; found
bugs are reported, not failed on, because they still need a human decision.
