output "registry_login_server" { value = azurerm_container_registry.this.login_server }
output "registry_id" { value = azurerm_container_registry.this.id }
output "api_url" { value = "https://${azurerm_container_app.api.ingress[0].fqdn}" }
output "runner_job_id" { value = azurerm_container_app_job.runner.id }
output "domain_verification_id" {
  value     = azurerm_container_app.api.custom_domain_verification_id
  sensitive = true
}
