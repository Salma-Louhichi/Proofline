# PostgreSQL (runs, approvals, ...) and Blob Storage (artifacts).

resource "random_password" "postgres" {
  length  = 32
  special = false
}

resource "azurerm_postgresql_flexible_server" "this" {
  name                          = "psql-${var.prefix}"
  location                      = var.postgres_location
  resource_group_name           = var.resource_group_name
  version                       = "16"
  sku_name                      = "B_Standard_B1ms" # burstable; stop it when not demoing
  storage_mb                    = 32768
  administrator_login           = "proofline"
  administrator_password        = random_password.postgres.result
  public_network_access_enabled = true
  backup_retention_days         = 7
  tags                          = var.tags

  lifecycle {
    ignore_changes = [zone]
  }
}

# Only Azure services (the Container Apps environments) may connect; TLS is enforced
# by the server and the password lives in Key Vault.
resource "azurerm_postgresql_flexible_server_firewall_rule" "azure" {
  name             = "allow-azure-services"
  server_id        = azurerm_postgresql_flexible_server.this.id
  start_ip_address = "0.0.0.0"
  end_ip_address   = "0.0.0.0"
}

resource "azurerm_postgresql_flexible_server_database" "proofline" {
  name      = "proofline"
  server_id = azurerm_postgresql_flexible_server.this.id
  charset   = "UTF8"
  collation = "en_US.utf8"
}

# No managed identity: the account calls no other service (no CMK, no export).
resource "azurerm_storage_account" "artifacts" { # NOSONAR
  name                            = var.storage_account_name
  location                        = var.location
  resource_group_name             = var.resource_group_name
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  min_tls_version                 = "TLS1_2"
  allow_nested_items_to_be_public = false
  shared_access_key_enabled       = false # identities only
  public_network_access_enabled   = false # nothing reads it over the internet
  tags                            = var.tags

  blob_properties {
    delete_retention_policy {
      days = 7
    }
    container_delete_retention_policy {
      days = 7
    }
  }
}

resource "azurerm_storage_container" "artifacts" {
  name                  = "artifacts"
  storage_account_id    = azurerm_storage_account.artifacts.id
  container_access_type = "private"
}

resource "azurerm_storage_management_policy" "expire" {
  storage_account_id = azurerm_storage_account.artifacts.id
  rule {
    name    = "delete-after-30-days"
    enabled = true
    filters {
      blob_types = ["blockBlob"]
    }
    actions {
      base_blob {
        delete_after_days_since_modification_greater_than = 30
      }
    }
  }
}
