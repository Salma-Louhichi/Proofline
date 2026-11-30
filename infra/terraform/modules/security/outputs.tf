output "key_vault_id" { value = azurerm_key_vault.this.id }
output "key_vault_uri" { value = azurerm_key_vault.this.vault_uri }
output "secret_ids" {
  value = { for k, s in azurerm_key_vault_secret.secrets : k => s.versionless_id }
}
output "control_identity_id" { value = azurerm_user_assigned_identity.control.id }
output "control_identity_principal" { value = azurerm_user_assigned_identity.control.principal_id }
output "control_identity_client_id" { value = azurerm_user_assigned_identity.control.client_id }
output "sandbox_identity_id" { value = azurerm_user_assigned_identity.sandbox.id }
output "sandbox_identity_principal" { value = azurerm_user_assigned_identity.sandbox.principal_id }
