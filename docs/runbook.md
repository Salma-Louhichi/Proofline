# Runbook

How to run, deploy, operate and tear down Proofline. Commands assume the
repository root.

## Local

```bash
uv sync
uv run proofline keys generate        # approval signing keys into .env (once)
make up                               # ShopLite, PostgreSQL, API (:8090), worker, Jaeger (:16686)
make smoke                            # sandbox self-test
uv run proofline run --target shoplite
```

`.env` (git-ignored, mode 600) holds the LLM endpoint and key,
`PROOFLINE_API_TOKEN`, `POSTGRES_PASSWORD` and the approval keys; see
`.env.example`.

| Task | Command |
| --- | --- |
| Review a run | `http://localhost:8090/review` (sign in with the API token) or `proofline review show <id>` |
| Continue after approvals | `proofline resume <id>` (or let the worker pick it up) |
| Cancel | `proofline runs cancel <id>` or `POST /api/runs/<id>/cancel` |
| Traces | `http://localhost:16686`, service `proofline` |
| Benchmark | `proofline bench run`, `proofline bench trap`, `proofline bench baseline` |
| Prove seeded bugs still apply | `proofline bench check` |
| Demo target with bugs | `proofline bench serve B04 B07 B10` then `proofline run --target shoplite-demo` |

## Azure

One-time setup (already done for `rg-proofline-dev`):

```bash
./infra/bootstrap.sh                  # state storage + GitHub OIDC identity
cd infra/terraform/envs/dev
terraform init
terraform apply -var subscription_id=<id>          # first pass: placeholder images
```

Then every merge to `main` runs `deploy.yml`: it waits for an approval on the
`dev` environment, builds the three images, pushes them to the registry, applies Terraform
with the new tag and smoke-tests `/api/health`.

| Task | How |
| --- | --- |
| Start a demo | Actions → deploy → Run workflow with `worker_replicas = 1`; `az postgres flexible-server start -g rg-proofline-dev -n psql-proofline-dev` |
| End a demo (protect the credit) | Run deploy with `worker_replicas = 0`; `az postgres flexible-server stop -g rg-proofline-dev -n psql-proofline-dev` (Azure restarts a stopped server after 7 days: stop it again) |
| Before approving a deploy | Start PostgreSQL first: the API runs migrations at start-up and the smoke test fails while the server is stopped |
| API token | `az keyvault secret show --vault-name kv-proofline-09f615 -n api-token --query value -o tsv` (people listed in the GitHub variable `KEY_VAULT_ADMIN_OBJECT_IDS`; add an object id there to grant access) |
| Rotate a secret | `terraform taint random_password.api_token` (or the secret's source) and apply; Container Apps pick up the new version on the next revision |
| Logs | Log Analytics `log-proofline-dev`; traces in Application Insights `appi-proofline-dev` |
| Cost | Cost Management → budget `proofline-monthly` ($20/month, alerts at 50%, 90%, forecast 100% to subscription owners) |

## Incidents

| Symptom | Check | Fix |
| --- | --- | --- |
| Run stuck in a working state | `GET /api/runs/<id>`: `lease_owner`, last event | A dead worker's lease expires in 30 s and another worker resumes; if no worker runs, start one |
| Run `stopped` | `stop_reason` | A budget cap was hit; rerun with a higher `max_usd` (≤ $5) if that is intended |
| Run `failed` | the `error` event's traceback | Fix the cause and create a new run; failed runs are not retried automatically |
| Leftover sandbox containers | `docker ps --filter label=proofline.run=true` | `docker rm -f` them; the worker removes them after cancel or shutdown |
| `tracker-mcp` refuses to publish | the error says why (expired, changed, forged) | Re-approve in the review UI; approvals expire after 7 days |
| Azure runner job never reports | job execution logs in Log Analytics | Check the job can reach the API's internal endpoint and the run's token has not been rotated |
| Container App stuck with `ImagePullFailure: unauthorized` | the revision's system logs | The NSG must allow `AzureContainerRegistry` and `Storage.<region>` on 443; AcrPull on the app's identity |
| API or worker startup probe fails with `TimeoutError` from asyncpg | `az postgres flexible-server show ... --query state` | Start PostgreSQL if stopped; the NSG must allow `AzureCloud.<postgres region>` on 5432 |

## Teardown

```bash
cd infra/terraform/envs/dev && terraform destroy -var subscription_id=<id>
az group delete -n rg-proofline-dev   # also removes state storage and the OIDC identity
```
