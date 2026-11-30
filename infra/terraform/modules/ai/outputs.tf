output "openai_endpoint" { value = azurerm_cognitive_account.openai.endpoint }
output "openai_key" {
  value     = azurerm_cognitive_account.openai.primary_access_key
  sensitive = true
}
output "openai_id" { value = azurerm_cognitive_account.openai.id }
output "search_endpoint" { value = "https://${azurerm_search_service.this.name}.search.windows.net" }
output "search_key" {
  value     = azurerm_search_service.this.primary_key
  sensitive = true
}
