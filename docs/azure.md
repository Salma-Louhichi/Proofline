# Azure setup (current state)

The cloud side runs on an Azure for Students subscription ($100 credit, valid
until 30 November 2027). Until the Terraform modules land in week 7, this page
records what was created by hand with the Azure CLI, so it can be reproduced and
then imported into Terraform.

| Resource | Name | Region | Notes |
| --- | --- | --- | --- |
| Resource group | `rg-proofline-dev` | Sweden Central (metadata only) | Holds everything; deleting it stops all costs |
| Azure OpenAI | `oai-proofline-<suffix>` | France Central | S0, pay per token, nothing billed while idle |
| Deployment | `gpt-5-mini` (2025-08-07) | Global Standard, 200K TPM | Default model |
| Deployment | `gpt-4.1-mini` (2025-04-14) | Global Standard, 100K TPM | Comparison and ablations |
| Deployment | `text-embedding-3-small` (1) | Global Standard, 100K TPM | RAG (week 6) |
| Budget | `proofline-monthly` | Subscription | $20/month; email at 50% and 90% actual, 100% forecast |

## Things learned

- The student subscription has an "Allowed resource deployment regions" policy:
  Spain Central, France Central, Belgium Central, Poland Central and Austria
  East. Sweden Central is refused for resources (but accepted for the resource
  group's metadata location).
- Quota is per model. In France Central the subscription has quota for
  `gpt-5-mini`, `gpt-4.1-mini` and `o4-mini`, but none for `gpt-5.4-mini`
  (`InsufficientQuota: 0 / 0`). Check with
  `az cognitiveservices usage list -l francecentral`.
- The Azure OpenAI v1 endpoint (`https://<resource>.openai.azure.com/openai/v1/`)
  works with the standard OpenAI SDK and a bearer key, so Proofline needs no
  Azure-specific client code. The model name is the deployment name.
- Prices come from the Azure Retail Prices API and are recorded in
  `src/proofline/llm/prices.yaml` with the date they were checked.

## Local configuration

`.env` (git-ignored, mode 600) holds `PROOFLINE_LLM_BASE_URL`,
`PROOFLINE_LLM_API_KEY` and `PROOFLINE_LLM_MODEL`. Rotate the key with
`az cognitiveservices account keys regenerate`. In week 7 the key moves to Key
Vault and the deployed services use a managed identity instead.
