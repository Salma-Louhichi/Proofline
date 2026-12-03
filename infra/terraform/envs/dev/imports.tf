# Resources created by hand with the Azure CLI before Terraform existed (docs/azure.md).

import {
  to = azurerm_resource_group.this
  id = "/subscriptions/${var.subscription_id}/resourceGroups/rg-proofline-dev"
}

import {
  to = module.ai.azurerm_cognitive_account.openai
  id = "/subscriptions/${var.subscription_id}/resourceGroups/rg-proofline-dev/providers/Microsoft.CognitiveServices/accounts/oai-proofline-${var.suffix}"
}

import {
  for_each = toset(["gpt-5-mini", "gpt-4.1-mini", "text-embedding-3-small"])
  to       = module.ai.azurerm_cognitive_deployment.models[each.key]
  id       = "/subscriptions/${var.subscription_id}/resourceGroups/rg-proofline-dev/providers/Microsoft.CognitiveServices/accounts/oai-proofline-${var.suffix}/deployments/${each.key}"
}

import {
  to = module.monitoring.azurerm_consumption_budget_subscription.monthly
  id = "/subscriptions/${var.subscription_id}/providers/Microsoft.Consumption/budgets/proofline-monthly"
}
