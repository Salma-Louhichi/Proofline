# Azure

The cloud side runs on an Azure for Students subscription ($100 credit, valid
until 30 November 2027). Everything below is defined in Terraform
(`infra/terraform`), except the two things Terraform itself needs, created by
`infra/bootstrap.sh`: the state storage account and the identity GitHub Actions
signs in as.

## Resources

| Resource | Name | Region | Notes |
| --- | --- | --- | --- |
| Resource group | `rg-proofline-dev` | metadata in Sweden Central | Deleting it stops all costs |
| Container Apps environment | `cae-proofline-dev-control` | France Central | The only one the subscription allows: API (public HTTPS ingress), worker, ShopLite (internal ingress), runner job; VNet `10.40.0.0/24`, NSG allows only Azure service tags out |
| Container Apps Job | `caj-proofline-dev-runner` | France Central | One execution per test batch (ADR-012) |
| Container Registry | `crproofline09f615` | France Central | Basic; images built with `docker build` in CI and pushed with an Entra ID token (ACR Tasks are not permitted) |
| PostgreSQL Flexible Server | `psql-proofline-dev` | Spain Central | B1ms, PostgreSQL 16; stop it between demos (a deploy starts it again) |
| Azure OpenAI | `oai-proofline-09f615` | France Central | `gpt-5-mini`, `gpt-4.1-mini`, `text-embedding-3-small` (Global Standard) |
| Azure AI Search | `srch-proofline-dev-09f615` | France Central | Free tier; RAG index |
| Key Vault | `kv-proofline-09f615` | France Central | Every secret; RBAC; read by managed identities |
| Managed identities | `id-proofline-dev-control`, `id-proofline-dev-sandbox`, `id-proofline-github` | | control: Key Vault secrets, AcrPull, start the runner job; sandbox (ShopLite, runner): AcrPull only; github: OIDC deployer, Key Vault read for the benchmark |
| Log Analytics + Application Insights | `log-proofline-dev`, `appi-proofline-dev` | France Central | 0.5 GB/day cap; traces from the API and worker |
| Storage | `stproofline09f615` (artifacts), `stproofline09f615tf` (state) | France Central | No account keys; artifacts deleted after 30 days |
| Budget | `proofline-monthly` | subscription | $20/month; 50% and 90% actual, 100% forecast, to subscription owners |

## Public address

The API and the review pages answer at
`https://proofline.orangebush-c63b3c5e.francecentral.azurecontainerapps.io`:
the first label is the container app's name (`api_app_name`, default
`proofline`), the rest is the environment's domain, which Azure picks at random
when the environment is created and which cannot be changed. `/` is the landing
page, `/review` the review pages, `/docs` the API reference.

A fully custom address (for example `proofline.dev`) needs a domain you own.
Container Apps then issues and renews a free managed certificate:

```bash
cd infra/terraform/envs/dev
FQDN=$(terraform output -raw api_url | sed 's|https://||')
terraform output -raw domain_verification_id     # value of the TXT record
# At the DNS provider of the domain, for app.example.com:
#   CNAME  app          -> $FQDN
#   TXT    asuid.app    -> <domain_verification_id>
az containerapp hostname add  -g rg-proofline-dev -n proofline --hostname app.example.com
az containerapp hostname bind -g rg-proofline-dev -n proofline --hostname app.example.com \
  --environment cae-proofline-dev-control --validation-method CNAME
```

For an apex domain (`example.com`), use an A record to the environment's static
IP and validate with `--validation-method HTTP`. The binding lives outside
Terraform, so a later `terraform apply` leaves it alone.

## Sign-in

People sign in through the organization's identity provider (OpenID Connect).
Terraform always sets `PROOFLINE_PUBLIC_URL` (the app's address, or
`public_url` for a custom domain) and a generated session secret in Key
Vault. The provider is optional: without it, only the API-token sign-in exists.

**Microsoft Entra ID.** In the Azure portal: *Microsoft Entra ID → App
registrations → New registration*, *Accounts in this organizational directory
only*, platform *Web*, redirect URI `<public address>/auth/callback`. Then
*Certificates & secrets → New client secret*.

**Auth0.** *Applications → Create application → Regular web applications*.
Add `<public address>/auth/callback` to *Allowed Callback URLs*. Under
*Advanced Settings → Grant Types*, tick *Implicit* (see below). Auth0 sends
`email_verified`, so leave the email trust off.

**Why the deploy pins the provider (ADR-015).** The apps cannot reach the
internet, so they cannot call Auth0 or Okta. The deploy fetches the provider's
metadata and public keys and passes them to the app (`PROOFLINE_OIDC_METADATA`).
The app then asks for the ID token directly, and the provider posts it back
through the browser. The provider must allow that: in Auth0 it is the
*Implicit* grant, in Entra ID *ID tokens* under *Authentication*. The client
secret is then unused. If the provider rotates its keys, sign-in says to
redeploy. Set the variable `OIDC_PIN_METADATA` to `false` to use the code flow,
for example if the network allows the provider.

Deploys run in GitHub Actions, so the values go to the repository (*Settings →
Secrets and variables → Actions*), where `deploy.yml` passes them to Terraform:

| Kind | Name | Entra ID | Auth0 |
| --- | --- | --- | --- |
| Variable | `OIDC_ISSUER` | `https://login.microsoftonline.com/<directory (tenant) id>/v2.0` | `https://<tenant>.<region>.auth0.com/` |
| Variable | `OIDC_CLIENT_ID` | Application (client) id | Client ID |
| Secret | `OIDC_CLIENT_SECRET` | the client secret's *Value* | Client Secret |
| Variable | `OIDC_PROVIDER_NAME` | `Microsoft` | `Auth0` |
| Variable | `OIDC_TRUST_EMAIL` | `true` (work accounts have no `email_verified` claim) | leave unset |
| Variable | `PUBLIC_URL` | only with a custom domain | only with a custom domain |
| Variable | `OIDC_PIN_METADATA` | leave unset (`true`) | leave unset (`true`) |

**Trackers.** Jira, Linear and GitHub are on the internet, which the apps
cannot reach: approved reports stay *approved, not filed*, with the reason on
the report, and can be downloaded. The GitHub Action works, since it calls
Proofline inbound.

**Chat messages.** Slack and Teams webhooks are on the internet too; on this
deployment a message that cannot be sent is noted on the run (`notify_failed`)
and changes nothing else.

**Invitation emails.** The apps cannot reach a mail server, so on Azure the
members page prepares each invitation for the inviter to send from their own
mail (*Open in my email*). With egress to an SMTP provider, set the
`PROOFLINE_SMTP_*` settings and Proofline sends them itself.

**The worker.** Runs execute only while the worker has a replica. Every deploy
uses the repository variable `WORKER_REPLICAS` (`1` while you demo, `0` or
unset between demos to save credit); *Run workflow* can override it once. With
`0` the deploy also deactivates the worker's revision: a minimum of 0 alone
leaves one replica running, because the worker has no scale rule.

For a `terraform apply` from your machine, the same values go in `dev.tfvars`
(see `dev.tfvars.example`).

Deploy, then open `/review/login`. The first person creates their
organization, adds a project and verifies its domain. They invite the team
from *Settings → Members*. Invitations are accepted at sign-in, only for an
address the provider has verified.

## Things learned

- **One Container Apps environment per subscription.** The quota API reports
  one per region, but creation fails with `MaxNumberOfGlobalEnvironmentsInSubExceeded`:
  the student subscription allows one in total. The two-environment design
  (control plane with internet, sandbox without) became one environment whose
  subnet blocks the internet except for Azure service tags (ADR-012). Failed
  environments count against the quota until their deletion finishes, which
  took about an hour.
- **Region policy.** Resources may only be created in Spain Central, France
  Central, Belgium Central, Poland Central and Austria East.
- **SKU availability.** PostgreSQL B1ms is listed for France Central but was
  refused for this subscription ("SkuNotAvailable"); Spain Central accepted it.
- **Model quota is per model.** The subscription has quota for `gpt-5-mini`,
  `gpt-4.1-mini` and `o4-mini` in France Central, none for `gpt-5.4-mini`.
- **The Azure OpenAI v1 endpoint** (`https://<resource>.openai.azure.com/openai/v1/`)
  works with the standard OpenAI SDK; the model name is the deployment name.
- **No account keys on storage** requires `storage_use_azuread = true` in the
  azurerm provider.
- **Pulling from a registry behind an NSG needs the regional `Storage` tag.**
  `AzureContainerRegistry` covers the registry's API, but image layers are
  downloaded from Blob Storage in the registry's region; without
  `Storage.FranceCentral` every pull failed with a misleading
  `ImagePullFailure: unauthorized`.
- **PostgreSQL Flexible Server is not in the `Sql` service tag.** Its public
  address belongs only to the region's `AzureCloud` range, so the NSG allows
  `AzureCloud.SpainCentral` on port 5432 and nothing else.
- **ACR Tasks are not permitted** on the subscription (`az acr build` fails), so
  images are built with Docker (locally with `buildx --platform linux/amd64`, or
  on the amd64 GitHub runner) and pushed after `az acr login`.
- **No app registration needed for OIDC.** A user-assigned managed identity
  with federated credentials (`environment:dev`, `ref:refs/heads/main`,
  `pull_request`) works where a school tenant restricts app registrations.

## Secrets

| Secret | Created by | Read by |
| --- | --- | --- |
| `api-token`, `remote-sandbox-token` | Terraform (`random_password`) | API; worker (`remote-sandbox-token`) |
| `approval-private-key` / `approval-public-key` | Terraform (`tls_private_key`, Ed25519) | API / worker and tracker-mcp |
| `llm-api-key`, `search-api-key` | Terraform (from the accounts) | worker; GitHub `bench.yml` at run time |
| `database-url` | Terraform (generated password) | API, worker |
| `tracker-github-token` (optional) | `TF_VAR_tracker_github_token` | worker → tracker-mcp only |

GitHub stores no cloud secret: workflows sign in with OIDC and read what they
need from Key Vault while they run.

## Local configuration

`.env` (git-ignored, mode 600) points local runs at the same Azure OpenAI
resource (`PROOFLINE_LLM_BASE_URL`, `PROOFLINE_LLM_API_KEY`,
`PROOFLINE_LLM_MODEL`).
