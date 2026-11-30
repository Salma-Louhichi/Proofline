# Remote state in a storage container created by infra/bootstrap.sh; identities only
# (no account keys). Override with `terraform init -backend-config=...` if needed.
terraform {
  backend "azurerm" {
    resource_group_name  = "rg-proofline-dev"
    storage_account_name = "stproofline09f615tf"
    container_name       = "tfstate"
    key                  = "dev.tfstate"
    use_azuread_auth     = true
  }
}
