# Logs, traces and the monthly budget alert.

resource "azurerm_log_analytics_workspace" "this" {
  name                = "log-${var.prefix}"
  location            = var.location
  resource_group_name = var.resource_group_name
  sku                 = "PerGB2018"
  retention_in_days   = 30
  daily_quota_gb      = 0.5 # a runaway loop cannot run up the log bill
  tags                = var.tags
}

resource "azurerm_application_insights" "this" {
  name                = "appi-${var.prefix}"
  location            = var.location
  resource_group_name = var.resource_group_name
  workspace_id        = azurerm_log_analytics_workspace.this.id
  application_type    = "other"
  sampling_percentage = 100
  tags                = var.tags
}

resource "azurerm_consumption_budget_subscription" "monthly" {
  name            = "proofline-monthly"
  subscription_id = "/subscriptions/${var.subscription_id}"
  amount          = var.monthly_budget_usd
  time_grain      = "Monthly"

  time_period {
    start_date = var.budget_start
    end_date   = "2027-11-30T00:00:00Z"
  }

  notification {
    enabled        = true
    operator       = "GreaterThanOrEqualTo"
    threshold      = 50
    threshold_type = "Actual"
    contact_roles  = ["Owner"] # the subscription owners, at the addresses Azure has
  }

  notification {
    enabled        = true
    operator       = "GreaterThanOrEqualTo"
    threshold      = 90
    threshold_type = "Actual"
    contact_roles  = ["Owner"] # the subscription owners, at the addresses Azure has
  }

  notification {
    enabled        = true
    operator       = "GreaterThanOrEqualTo"
    threshold      = 100
    threshold_type = "Forecasted"
    contact_roles  = ["Owner"] # the subscription owners, at the addresses Azure has
  }
}
