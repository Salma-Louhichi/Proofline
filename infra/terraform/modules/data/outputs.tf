output "postgres_fqdn" { value = azurerm_postgresql_flexible_server.this.fqdn }
output "postgres_password" {
  value     = random_password.postgres.result
  sensitive = true
}
output "storage_account_id" { value = azurerm_storage_account.artifacts.id }
