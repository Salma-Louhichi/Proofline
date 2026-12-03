# Azure OpenAI (models) and Azure AI Search (RAG index).

# Public endpoint, key and Entra ID auth: private endpoints cost more than the
# whole monthly budget, and local runs call the same deployments. No managed
# identity: the account calls no other service. (ADR-012, docs/cost-assessment.md)
resource "azurerm_cognitive_account" "openai" { # NOSONAR
  name                  = var.openai_name
  location              = var.location
  resource_group_name   = var.resource_group_name
  kind                  = "OpenAI"
  sku_name              = "S0"
  custom_subdomain_name = var.openai_name
  tags                  = var.tags

  lifecycle {
    ignore_changes = [tags]
  }
}

resource "azurerm_cognitive_deployment" "models" {
  for_each             = var.deployments
  name                 = each.key
  cognitive_account_id = azurerm_cognitive_account.openai.id

  model {
    format  = "OpenAI"
    name    = each.key
    version = each.value.version
  }

  sku {
    name     = "GlobalStandard"
    capacity = each.value.capacity
  }
}

# Free tier: no private endpoint and no IP firewall; the index holds only the
# public benchmark specs. No managed identity: it pulls from no data source.
resource "azurerm_search_service" "this" { # NOSONAR
  name                = "srch-${var.prefix}"
  location            = var.location
  resource_group_name = var.resource_group_name
  sku                 = "free"
  tags                = var.tags
}
