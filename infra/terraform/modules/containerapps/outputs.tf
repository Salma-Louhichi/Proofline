output "registry_login_server" { value = azurerm_container_registry.this.login_server }
output "registry_id" { value = azurerm_container_registry.this.id }
output "api_url" { value = "https://${azurerm_container_app.api.ingress[0].fqdn}" }
output "control_static_ip" { value = azurerm_container_app_environment.control.static_ip_address }
output "runner_job_id" { value = azurerm_container_app_job.runner.id }
