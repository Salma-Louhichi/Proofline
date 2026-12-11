# Cost assessment

All figures are US dollars, measured from recorded runs (every LLM call is
priced and written to the run as it happens) and from Azure list prices for
France Central. Prices of models are in `src/proofline/llm/prices.yaml` with
the date they were checked.

## Cost per run

| Run | What it does | Model | $ | LLM calls |
| --- | --- | --- | --- | --- |
| MVP, API only (v0.1.0) | plan, author, execute | gpt-5-mini | 0.090 | 39 |
| MVP, API only | same | gpt-4.1-mini | 0.070 | 37 |
| Resumed run (v0.2.0) | same, restarted mid-run | gpt-5-mini | 0.083 | ~40 |
| API + UI (v0.3.0) | + exploration, UI authoring | gpt-5-mini | 0.113 | 73 |
| Triage demo (v0.4.0) | + reruns, triage, repair, reports | gpt-5-mini | 0.139 | 92 |
| Full benchmark (v0.5.0) | suite once + 20 bug variants | gpt-5-mini | 0.24 | — |
| Ablation: no RAG | same, no spec context | gpt-5-mini | 0.80 | — |
| Ablation: no Explorer | same, no site map | gpt-5-mini | 0.23 | — |
| Ablation: no repair | same, no repair loop | gpt-5-mini | 0.36 | — |
| Ablation: other model | same | gpt-4.1-mini | 0.40 | — |
| Trap app | full pipeline on the injection and flaky app | gpt-5-mini | 0.27 | — |

Split for a typical full run (v0.4.0 demo): authoring about 60%, UI authoring
and exploration about 15%, planning about 10%, triage and reports about 15%.
Embeddings for the RAG index cost under $0.001 per corpus and are cached.

The hard cap is $1.50 per run (configurable up to $5); no run has come close.

## Cost per bug found

| Benchmark | Bugs found | $ | $ per bug |
| --- | --- | --- | --- |
| Full benchmark, 20 seeded bugs | 14 | 0.24 | **0.017** |
| No RAG | 19 (45 false reports) | 0.80 | 0.042 |
| gpt-4.1-mini | 16 (37 false reports) | 0.40 | 0.025 |

Cheaper models are not cheaper per run here: weaker tests fail more often, and
every failure costs reruns, triage and repair calls. The ablations that remove
context (RAG) or use a weaker model cost the most, and their extra "finds" come
with a reviewer's time on dozens of false reports, which is the dominant cost
in practice.

A real project would not replay the suite on seeded variants: the comparable
number is the cost of one run (about $0.10–0.25) divided by the bugs it
reports that a human approves.

## Azure: monthly estimate for the dev environment

| Resource | Configuration | Idle | Running all month |
| --- | --- | --- | --- |
| Container Apps (API, worker, ShopLite) | Consumption, scale to zero | $0 | ~$78 (worker always on, 1 vCPU / 2 GiB) |
| Container Apps Job (runner) | per execution second | $0 | < $1 |
| PostgreSQL Flexible Server | B1ms, 32 GB | $4 (storage, server stopped) | ~$17 |
| Container Registry | Basic | $5 | $5 |
| Azure AI Search | Free tier | $0 | $0 |
| Key Vault | Standard, a few secrets | < $0.10 | < $0.10 |
| Log Analytics + Application Insights | 0.5 GB/day cap | ~$0 | a few $ |
| Storage (state, artifacts) | LRS, 30-day lifecycle | < $0.50 | < $0.50 |
| Azure OpenAI | pay per token | $0 | per run (above) |
| **Total** | | **~$10** | **~$105** |

Operating rule: the worker runs with `worker_replicas = 0` and PostgreSQL is
stopped between demos (`az postgres flexible-server stop`), which keeps the
monthly bill near $10, inside the $20 budget alert and the $100 credit.

Checked against the bill on 11 December 2026: until that day the worker was
never off. With a minimum of 0 and no scale rule, Azure kept its one replica
running, at about $2.60 a day from 4 to 9 December. The deploy now deactivates
the worker's revision when `worker_replicas = 0`. PostgreSQL was billed $0 over
the same days, so the figures above are list prices for it, not this bill.

## What production would add

Private endpoints for PostgreSQL, Key Vault, Storage, Search and OpenAI (about
$7 each per month), zone-redundant PostgreSQL and a Premium registry with image
scanning: roughly +$150/month. The checkov skip list (`infra/.checkov.yaml`)
names each of these trade-offs.
