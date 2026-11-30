# Azure OpenAI (models) and Azure AI Search (RAG index).

resource "azurerm_cognitive_account" "openai" {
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

resource "azurerm_search_service" "this" {
  name                = "srch-${var.prefix}"
  location            = var.location
  resource_group_name = var.resource_group_name
  sku                 = "free"
  tags                = var.tags
}
