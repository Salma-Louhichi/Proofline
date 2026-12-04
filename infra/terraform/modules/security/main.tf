# Key Vault (every secret) and the managed identities that may read them.

data "azurerm_client_config" "current" {}

resource "azurerm_key_vault" "this" {
  name                       = var.key_vault_name
  location                   = var.location
  resource_group_name        = var.resource_group_name
  tenant_id                  = data.azurerm_client_config.current.tenant_id
  sku_name                   = "standard"
  rbac_authorization_enabled = true
  purge_protection_enabled   = false # NOSONAR: dev; `terraform destroy` must free the name (secrets are regenerated)
  soft_delete_retention_days = 7
  tags                       = var.tags
}

# Whoever runs Terraform (a person or the GitHub OIDC identity) manages secrets,
# and so do the named administrators, whoever applied last: without the second
# set, a deploy from GitHub would remove the people's access.
resource "azurerm_role_assignment" "deployer_secrets" {
  for_each             = toset(concat([data.azurerm_client_config.current.object_id], var.admin_object_ids))
  scope                = azurerm_key_vault.this.id
  role_definition_name = "Key Vault Secrets Officer"
  principal_id         = each.value
}

resource "azurerm_key_vault_secret" "secrets" {
  for_each        = nonsensitive(toset(keys(var.secrets)))
  name            = each.key
  value           = var.secrets[each.key]
  key_vault_id    = azurerm_key_vault.this.id
  content_type    = "text/plain"
  expiration_date = var.secrets_expire # rotate by re-applying before this date
  depends_on      = [azurerm_role_assignment.deployer_secrets]
}

# API and worker (control environment).
resource "azurerm_user_assigned_identity" "control" {
  name                = "id-${var.prefix}-control"
  location            = var.location
  resource_group_name = var.resource_group_name
  tags                = var.tags
}

# The sandbox (runner job, app under test) can only pull images.
resource "azurerm_user_assigned_identity" "sandbox" {
  name                = "id-${var.prefix}-sandbox"
  location            = var.location
  resource_group_name = var.resource_group_name
  tags                = var.tags
}

resource "azurerm_role_assignment" "control_secrets" {
  scope                = azurerm_key_vault.this.id
  role_definition_name = "Key Vault Secrets User"
  principal_id         = azurerm_user_assigned_identity.control.principal_id
}

# GitHub Actions (OIDC identity from infra/bootstrap.sh) reads the LLM key for the
# weekly benchmark; it never stores it.
data "azurerm_user_assigned_identity" "github" {
  name                = "id-proofline-github"
  resource_group_name = var.resource_group_name
}

resource "azurerm_role_assignment" "github_secrets" {
  scope                = azurerm_key_vault.this.id
  role_definition_name = "Key Vault Secrets User"
  principal_id         = data.azurerm_user_assigned_identity.github.principal_id
}

moved {
  from = azurerm_role_assignment.deployer_secrets
  to   = azurerm_role_assignment.deployer_secrets["2146aa35-eaa9-44ba-b71c-b0b23854de4f"]
}
