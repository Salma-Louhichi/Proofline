# One VNet and one subnet for the Container Apps environment. The subscription
# allows a single environment, so the NSG on this subnet is the cloud boundary
# for everything, including the runner job (ADR-012): outbound traffic may go to
# the Azure services Proofline uses, and nowhere else on the internet.

resource "azurerm_virtual_network" "control" {
  name                = "vnet-${var.prefix}-control"
  location            = var.location
  resource_group_name = var.resource_group_name
  address_space       = ["10.40.0.0/24"]
  tags                = var.tags
}

resource "azurerm_subnet" "control" {
  name                 = "snet-control"
  resource_group_name  = var.resource_group_name
  virtual_network_name = azurerm_virtual_network.control.name
  address_prefixes     = ["10.40.0.0/27"]

  delegation {
    name = "containerapps"
    service_delegation {
      name    = "Microsoft.App/environments"
      actions = ["Microsoft.Network/virtualNetworks/subnets/join/action"]
    }
  }
}

locals {
  # Service tag → ports. Platform (image pulls, identity, logs) and the Azure
  # services Proofline calls: OpenAI, AI Search, Key Vault, PostgreSQL.
  allowed = {
    "AzureContainerRegistry"     = ["443"]
    "MicrosoftContainerRegistry" = ["443"]
    "AzureFrontDoor.FirstParty"  = ["443"]
    "AzureActiveDirectory"       = ["443"]
    "AzureMonitor"               = ["443"]
    "AzureKeyVault"              = ["443"]
    "CognitiveServicesFrontend"  = ["443"]
    "AzureCognitiveSearch"       = ["443"]
    "Sql"                        = ["5432"]
  }
}

resource "azurerm_network_security_group" "control" {
  name                = "nsg-${var.prefix}-control"
  location            = var.location
  resource_group_name = var.resource_group_name
  tags                = var.tags

  security_rule {
    name                       = "allow-vnet"
    priority                   = 100
    direction                  = "Outbound"
    access                     = "Allow"
    protocol                   = "*"
    source_address_prefix      = "*"
    source_port_range          = "*"
    destination_address_prefix = "VirtualNetwork"
    destination_port_range     = "*"
  }

  dynamic "security_rule" {
    for_each = { for i, tag in keys(local.allowed) : tag => i }
    content {
      name                       = "allow-${lower(replace(security_rule.key, ".", "-"))}"
      priority                   = 110 + security_rule.value * 10
      direction                  = "Outbound"
      access                     = "Allow"
      protocol                   = "Tcp"
      source_address_prefix      = "*"
      source_port_range          = "*"
      destination_address_prefix = security_rule.key
      destination_port_ranges    = local.allowed[security_rule.key]
    }
  }

  security_rule {
    name                       = "deny-internet"
    priority                   = 4000
    direction                  = "Outbound"
    access                     = "Deny"
    protocol                   = "*"
    source_address_prefix      = "*"
    source_port_range          = "*"
    destination_address_prefix = "Internet"
    destination_port_range     = "*"
  }
}

resource "azurerm_subnet_network_security_group_association" "control" {
  subnet_id                 = azurerm_subnet.control.id
  network_security_group_id = azurerm_network_security_group.control.id
}
