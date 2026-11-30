# Two VNets: "control" (API, worker: internet allowed) and "sandbox" (runner job,
# app under test: no internet). The NSG on the sandbox subnet is the cloud
# equivalent of the internal Docker network (ADR-002, ADR-012). They live in two
# regions because the subscription allows one Container Apps environment per region.

resource "azurerm_virtual_network" "control" {
  name                = "vnet-${var.prefix}-control"
  location            = var.location
  resource_group_name = var.resource_group_name
  address_space       = ["10.40.0.0/24"]
  tags                = var.tags
}

resource "azurerm_virtual_network" "sandbox" {
  name                = "vnet-${var.prefix}-sandbox"
  location            = var.sandbox_location
  resource_group_name = var.resource_group_name
  address_space       = ["10.41.0.0/24"]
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

resource "azurerm_subnet" "sandbox" {
  name                 = "snet-sandbox"
  resource_group_name  = var.resource_group_name
  virtual_network_name = azurerm_virtual_network.sandbox.name
  address_prefixes     = ["10.41.0.0/27"]

  delegation {
    name = "containerapps"
    service_delegation {
      name    = "Microsoft.App/environments"
      actions = ["Microsoft.Network/virtualNetworks/subnets/join/action"]
    }
  }
}

resource "azurerm_network_security_group" "sandbox" {
  name                = "nsg-${var.prefix}-sandbox"
  location            = var.sandbox_location
  resource_group_name = var.resource_group_name
  tags                = var.tags

  # Inside the VNet: the app under test and the environment's own components.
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

  # The platform: image pulls, identity, logs. Not reachable from test code in
  # any useful way, but required for the environment to work.
  dynamic "security_rule" {
    for_each = { 110 = "AzureContainerRegistry", 120 = "MicrosoftContainerRegistry", 130 = "AzureActiveDirectory", 140 = "AzureMonitor", 150 = "AzureFrontDoor.FirstParty" }
    content {
      name                       = "allow-${lower(replace(security_rule.value, ".", "-"))}"
      priority                   = security_rule.key
      direction                  = "Outbound"
      access                     = "Allow"
      protocol                   = "Tcp"
      source_address_prefix      = "*"
      source_port_range          = "*"
      destination_address_prefix = security_rule.value
      destination_port_range     = "443"
    }
  }

  # The API, to fetch the suite and post results (one-off token per job).
  dynamic "security_rule" {
    for_each = var.api_ip == null ? [] : [var.api_ip]
    content {
      name                       = "allow-proofline-api"
      priority                   = 160
      direction                  = "Outbound"
      access                     = "Allow"
      protocol                   = "Tcp"
      source_address_prefix      = "*"
      source_port_range          = "*"
      destination_address_prefix = security_rule.value
      destination_port_range     = "443"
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

# The control subnet (API, worker) keeps internet access; its NSG holds the
# platform defaults and is where inbound restrictions would go.
resource "azurerm_network_security_group" "control" {
  name                = "nsg-${var.prefix}-control"
  location            = var.location
  resource_group_name = var.resource_group_name
  tags                = var.tags
}

resource "azurerm_subnet_network_security_group_association" "control" {
  subnet_id                 = azurerm_subnet.control.id
  network_security_group_id = azurerm_network_security_group.control.id
}

resource "azurerm_subnet_network_security_group_association" "sandbox" {
  subnet_id                 = azurerm_subnet.sandbox.id
  network_security_group_id = azurerm_network_security_group.sandbox.id
}
