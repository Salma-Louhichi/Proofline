locals {
  prefix = "proofline-dev"
  tags   = { project = "proofline", environment = "dev", managed_by = "terraform" }
}

resource "azurerm_resource_group" "this" {
  name     = "rg-proofline-dev"
  location = "swedencentral" # metadata only; resources live in var.location
  tags     = local.tags

  lifecycle {
    ignore_changes = [tags]
  }
}

module "monitoring" {
  source              = "../../modules/monitoring"
  prefix              = local.prefix
  location            = var.location
  resource_group_name = azurerm_resource_group.this.name
  subscription_id     = var.subscription_id
  tags                = local.tags
}

module "network" {
  source              = "../../modules/network"
  prefix              = local.prefix
  location            = var.location
  postgres_location   = var.postgres_location
  pinned_hosts        = [trimprefix(module.ai.search_endpoint, "https://")]
  resource_group_name = azurerm_resource_group.this.name
  tags                = local.tags
}

module "data" {
  source               = "../../modules/data"
  prefix               = local.prefix
  location             = var.location
  resource_group_name  = azurerm_resource_group.this.name
  storage_account_name = "stproofline${var.suffix}"
  postgres_location    = var.postgres_location
  tags                 = local.tags
}

module "ai" {
  source              = "../../modules/ai"
  prefix              = "${local.prefix}-${var.suffix}"
  location            = var.location
  resource_group_name = azurerm_resource_group.this.name
  openai_name         = "oai-proofline-${var.suffix}"
  deployments = {
    "gpt-5-mini"             = { version = "2025-08-07", capacity = 200 }
    "gpt-4.1-mini"           = { version = "2025-04-14", capacity = 200 }
    "text-embedding-3-small" = { version = "1", capacity = 100 }
  }
  tags = local.tags
}

resource "random_password" "api_token" {
  length  = 48
  special = false
}

# Approval signing key (ADR-009): only the API gets the private half, the worker
# and tracker-mcp the public half. Generated here so no person or CI system holds it.
resource "tls_private_key" "approval" {
  algorithm = "ED25519"
}

resource "random_password" "sandbox_token" {
  length  = 48
  special = false
}

# Signs the short-lived sign-in state cookie (OpenID Connect).
resource "random_password" "session_secret" {
  length  = 48
  special = false
}

module "security" {
  source              = "../../modules/security"
  prefix              = local.prefix
  location            = var.location
  resource_group_name = azurerm_resource_group.this.name
  key_vault_name      = "kv-proofline-${var.suffix}"
  admin_object_ids    = var.key_vault_admin_object_ids
  secrets = merge(
    {
      "api-token"            = random_password.api_token.result
      "remote-sandbox-token" = random_password.sandbox_token.result
      "session-secret"       = random_password.session_secret.result
      "approval-private-key" = tls_private_key.approval.private_key_pem
      "approval-public-key"  = tls_private_key.approval.public_key_pem
      "llm-api-key"          = module.ai.openai_key
      "search-api-key"       = module.ai.search_key
      "database-url"         = "postgresql+asyncpg://proofline:${module.data.postgres_password}@${module.data.postgres_fqdn}:5432/proofline?ssl=require"
    },
    var.tracker_github_token == "" ? {} : { "tracker-github-token" = var.tracker_github_token },
    var.oidc_client_secret == "" ? {} : { "oidc-client-secret" = var.oidc_client_secret },
    var.stripe_webhook_secret == "" ? {} : { "stripe-webhook-secret" = var.stripe_webhook_secret },
  )
  tags = local.tags
}

module "apps" {
  source                         = "../../modules/containerapps"
  prefix                         = local.prefix
  location                       = var.location
  resource_group_name            = azurerm_resource_group.this.name
  registry_name                  = "crproofline${var.suffix}"
  image_tag                      = var.image_tag
  worker_replicas                = var.worker_replicas
  log_analytics_workspace_id     = module.monitoring.log_analytics_workspace_id
  subnet_id                      = module.network.subnet_id
  control_identity_id            = module.security.control_identity_id
  control_identity_principal     = module.security.control_identity_principal
  control_identity_client_id     = module.security.control_identity_client_id
  sandbox_identity_id            = module.security.sandbox_identity_id
  sandbox_identity_principal     = module.security.sandbox_identity_principal
  secret_ids                     = module.security.secret_ids
  openai_endpoint                = module.ai.openai_endpoint
  search_endpoint                = module.ai.search_endpoint
  app_insights_connection_string = module.monitoring.app_insights_connection_string
  public_url                     = var.public_url
  oidc_issuer                    = var.oidc_issuer
  oidc_client_id                 = var.oidc_client_id
  oidc_provider_name             = var.oidc_provider_name
  oidc_metadata                  = var.oidc_metadata
  stripe                         = var.stripe
  oidc_trust_email               = var.oidc_trust_email
  tags                           = local.tags
}
