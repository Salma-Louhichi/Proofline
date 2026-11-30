# ADR-013: Terraform is the source of truth; Bicep for comparison on the runner job

Status: accepted · 2026-11-30

## Context

Both Terraform and Bicep can describe the Azure platform. Choosing one should
rest on trade-offs actually met, so the runner job (the most security-relevant
resource) is written in both: `azurerm_container_app_job.runner` in
`infra/terraform/modules/containerapps` and `infra/bicep/runner-job.bicep`.

## Comparison

| | Terraform (azurerm 4.x) | Bicep |
| --- | --- | --- |
| State | Explicit state file (remote, in a storage account with identity auth); `plan` shows drift and imports | No state: ARM is the truth; `what-if` previews, less precise on some providers |
| Adopting existing resources | `import` blocks: the hand-made OpenAI account, its 3 deployments and the budget were adopted with zero changes | Redeploying over existing resources works, but there is no record of "adopted" vs "created" |
| Coverage | Lags new ARM properties by weeks; everything Proofline needs exists | Day-one coverage of every ARM API version |
| Beyond Azure | random passwords, `tls_private_key` (the approval key), GitHub, any provider | Azure only (secrets must come from elsewhere) |
| Review | Plan output posted on the PR by `infra.yml` | `what-if` output, readable but noisier |
| Scanning | checkov on both | checkov on both |
| Size of the runner job | ~40 lines | ~70 lines (more explicit ARM shape) |

## Decision

Terraform stays primary: state and imports made adopting the resources created
by hand in week 2 safe, it generates secrets and keys without a person holding
them, and the PR plan comment is the review experience I want. Bicep is kept for
the runner job, compiled and scanned in CI, as a working alternative and as the
format to use for a resource Terraform does not cover yet.

## Consequences

- Two definitions of one resource can drift; the Bicep file is documented as a
  comparison and is not deployed by the pipeline.
