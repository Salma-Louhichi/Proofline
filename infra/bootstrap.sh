#!/usr/bin/env bash
# One-time setup before Terraform: remote state storage and the identity GitHub
# Actions uses through OIDC (no stored cloud secret). Idempotent.
set -euo pipefail

RG=${RG:-rg-proofline-dev}
LOC=${LOC:-francecentral}
SUFFIX=${SUFFIX:-09f615}
REPO=${REPO:-Salma-Louhichi/Proofline}
SA="stproofline${SUFFIX}tf"
SUB=$(az account show --query id -o tsv)
RG_ID="/subscriptions/${SUB}/resourceGroups/${RG}"

echo "== state storage: ${SA}"
az storage account create -n "$SA" -g "$RG" -l "$LOC" --sku Standard_LRS \
  --min-tls-version TLS1_2 --allow-blob-public-access false --allow-shared-key-access false -o none
SA_ID=$(az storage account show -n "$SA" -g "$RG" --query id -o tsv)
ME=$(az ad signed-in-user show --query id -o tsv)
az role assignment create --assignee-object-id "$ME" --assignee-principal-type User \
  --role "Storage Blob Data Contributor" --scope "$SA_ID" -o none 2>/dev/null || true
for _ in $(seq 1 12); do
  az storage container create --account-name "$SA" -n tfstate --auth-mode login -o none 2>/dev/null && break
  sleep 10  # role assignments take a moment to propagate
done

echo "== GitHub OIDC identity"
az identity create -n id-proofline-github -g "$RG" -l "$LOC" -o none
GH_PRINCIPAL=$(az identity show -n id-proofline-github -g "$RG" --query principalId -o tsv)
GH_CLIENT=$(az identity show -n id-proofline-github -g "$RG" --query clientId -o tsv)
az identity federated-credential create --name github-dev --identity-name id-proofline-github \
  -g "$RG" --issuer https://token.actions.githubusercontent.com \
  --subject "repo:${REPO}:environment:dev" --audiences api://AzureADTokenExchange -o none 2>/dev/null || true
az identity federated-credential create --name github-main --identity-name id-proofline-github \
  -g "$RG" --issuer https://token.actions.githubusercontent.com \
  --subject "repo:${REPO}:ref:refs/heads/main" --audiences api://AzureADTokenExchange -o none 2>/dev/null || true
az identity federated-credential create --name github-pr --identity-name id-proofline-github \
  -g "$RG" --issuer https://token.actions.githubusercontent.com \
  --subject "repo:${REPO}:pull_request" --audiences api://AzureADTokenExchange -o none 2>/dev/null || true
for role in "Contributor" "Role Based Access Control Administrator"; do
  az role assignment create --assignee-object-id "$GH_PRINCIPAL" --assignee-principal-type ServicePrincipal \
    --role "$role" --scope "$RG_ID" -o none 2>/dev/null || true
done
az role assignment create --assignee-object-id "$GH_PRINCIPAL" --assignee-principal-type ServicePrincipal \
  --role "Storage Blob Data Contributor" --scope "$SA_ID" -o none 2>/dev/null || true
az role assignment create --assignee-object-id "$GH_PRINCIPAL" --assignee-principal-type ServicePrincipal \
  --role "Cost Management Contributor" --scope "/subscriptions/${SUB}" -o none 2>/dev/null || true

echo "AZURE_CLIENT_ID=${GH_CLIENT}"
echo "AZURE_TENANT_ID=$(az account show --query tenantId -o tsv)"
echo "AZURE_SUBSCRIPTION_ID=${SUB}"
