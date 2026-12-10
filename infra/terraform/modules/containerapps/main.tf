# Registry, the two Container Apps environments, the apps and the runner job.

locals {
  # Until the first images are pushed, a public placeholder keeps the apps creatable.
  placeholder = "mcr.microsoft.com/k8se/quickstart:latest"
  image       = { for name in ["proofline", "proofline-runner", "shoplite"] : name => var.image_tag == "" ? local.placeholder : "${azurerm_container_registry.this.login_server}/${name}:${var.image_tag}" }
  kv_secrets  = { for k, id in var.secret_ids : replace(k, "_", "-") => id }
  public_url  = var.public_url != "" ? var.public_url : "https://${var.api_app_name}.${azurerm_container_app_environment.this.default_domain}"
}

# Basic SKU: public network access cannot be disabled (Premium only); pulls
# authenticate with managed identities, admin user off. No identity of its own:
# the registry pulls from nowhere.
resource "azurerm_container_registry" "this" { # NOSONAR
  name                = var.registry_name
  location            = var.location
  resource_group_name = var.resource_group_name
  sku                 = "Basic"
  admin_enabled       = false
  tags                = var.tags
}

resource "azurerm_role_assignment" "pull" {
  for_each             = { control = var.control_identity_principal, sandbox = var.sandbox_identity_principal }
  scope                = azurerm_container_registry.this.id
  role_definition_name = "AcrPull"
  principal_id         = each.value
}

# The subscription allows one Container Apps environment, so API, worker, the app
# under test and the runner job share it; the subnet NSG blocks the internet.
resource "azurerm_container_app_environment" "this" {
  name                       = "cae-${var.prefix}-control" # name kept from the first apply
  location                   = var.location
  resource_group_name        = var.resource_group_name
  log_analytics_workspace_id = var.log_analytics_workspace_id
  infrastructure_subnet_id   = var.subnet_id
  tags                       = var.tags

  workload_profile {
    name                  = "Consumption"
    workload_profile_type = "Consumption"
  }

  lifecycle {
    ignore_changes = [infrastructure_resource_group_name]
  }
}

moved {
  from = azurerm_container_app_environment.control
  to   = azurerm_container_app_environment.this
}

# -- apps ------------------------------------------------------------------------

resource "azurerm_container_app" "api" {
  name                         = var.api_app_name # the public address: <name>.<environment domain>
  resource_group_name          = var.resource_group_name
  container_app_environment_id = azurerm_container_app_environment.this.id
  revision_mode                = "Single"
  workload_profile_name        = "Consumption"
  tags                         = var.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [var.control_identity_id]
  }

  registry {
    server   = azurerm_container_registry.this.login_server
    identity = var.control_identity_id
  }

  dynamic "secret" {
    for_each = { for k, v in local.kv_secrets : k => v if contains(["api-token", "approval-private-key", "database-url", "remote-sandbox-token", "session-secret", "oidc-client-secret", "stripe-webhook-secret"], k) }
    content {
      name                = secret.key
      key_vault_secret_id = secret.value
      identity            = var.control_identity_id
    }
  }

  ingress {
    external_enabled = true
    target_port      = 8080
    traffic_weight {
      percentage      = 100
      latest_revision = true
    }
  }

  template {
    min_replicas = 0
    max_replicas = 1

    container {
      name    = "api"
      image   = local.image["proofline"]
      cpu     = 0.5
      memory  = "1Gi"
      command = var.image_tag == "" ? null : ["sh", "-c", "proofline db upgrade && proofline api --host 0.0.0.0 --port 8080"]

      env {
        name        = "PROOFLINE_API_TOKEN"
        secret_name = "api-token"
      }
      env {
        name        = "PROOFLINE_APPROVAL_PRIVATE_KEY"
        secret_name = "approval-private-key"
      }
      env {
        name        = "PROOFLINE_DATABASE_URL"
        secret_name = "database-url"
      }
      env {
        name        = "PROOFLINE_REMOTE_SANDBOX_TOKEN"
        secret_name = "remote-sandbox-token"
      }
      env {
        name  = "PROOFLINE_LLM_MODEL"
        value = var.llm_model
      }
      env {
        name  = "APPLICATIONINSIGHTS_CONNECTION_STRING"
        value = var.app_insights_connection_string
      }
      env {
        name  = "PROOFLINE_APPLICATIONINSIGHTS_CONNECTION_STRING"
        value = var.app_insights_connection_string
      }
      # The same targets as the worker sees: the sample project the API creates must
      # get ShopLite's address inside this environment, not the docker compose one.
      env {
        name  = "PROOFLINE_TARGETS_FILE"
        value = "/app/targets.azure.yaml"
      }
      env {
        name  = "PROOFLINE_SANDBOX_BACKEND" # run settings depend on it (no Explorer on Azure)
        value = "aca"
      }
      # Sign-in: the address users reach (redirect URI, Secure cookies behind the
      # ingress), the session secret, and the identity provider when configured.
      env {
        name  = "PROOFLINE_PLATFORM_MONTHLY_USD"
        value = tostring(var.platform_monthly_usd)
      }
      env {
        name  = "PROOFLINE_DATA_REGION"
        value = var.data_region
      }
      env {
        name  = "PROOFLINE_PUBLIC_URL"
        value = local.public_url
      }
      env {
        name        = "PROOFLINE_SESSION_SECRET"
        secret_name = "session-secret"
      }
      dynamic "env" {
        for_each = { for k, v in {
          PROOFLINE_OIDC_ISSUER        = var.oidc_issuer
          PROOFLINE_OIDC_CLIENT_ID     = var.oidc_client_id
          PROOFLINE_OIDC_PROVIDER_NAME = var.oidc_provider_name
          PROOFLINE_OIDC_METADATA      = var.oidc_metadata
          PROOFLINE_OIDC_TRUST_EMAIL   = var.oidc_trust_email ? "true" : ""
        } : k => v if v != "" }
        content {
          name  = env.key
          value = env.value
        }
      }
      dynamic "env" {
        for_each = contains(keys(local.kv_secrets), "oidc-client-secret") ? ["oidc"] : []
        content {
          name        = "PROOFLINE_OIDC_CLIENT_SECRET"
          secret_name = "oidc-client-secret"
        }
      }
      dynamic "env" {
        for_each = { for k, v in var.stripe : "PROOFLINE_STRIPE_${upper(k)}" => v if v != "" }
        content {
          name  = env.key
          value = env.value
        }
      }
      dynamic "env" {
        for_each = contains(keys(local.kv_secrets), "stripe-webhook-secret") ? ["stripe"] : []
        content {
          name        = "PROOFLINE_STRIPE_WEBHOOK_SECRET"
          secret_name = "stripe-webhook-secret"
        }
      }
    }
  }
}

resource "azurerm_container_app" "worker" {
  name                         = "ca-${var.prefix}-worker"
  resource_group_name          = var.resource_group_name
  container_app_environment_id = azurerm_container_app_environment.this.id
  revision_mode                = "Single"
  workload_profile_name        = "Consumption"
  tags                         = var.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [var.control_identity_id]
  }

  registry {
    server   = azurerm_container_registry.this.login_server
    identity = var.control_identity_id
  }

  dynamic "secret" {
    for_each = { for k, v in local.kv_secrets : k => v if contains(["database-url", "llm-api-key", "search-api-key", "approval-public-key", "remote-sandbox-token", "tracker-github-token", "session-secret"], k) }
    content {
      name                = secret.key
      key_vault_secret_id = secret.value
      identity            = var.control_identity_id
    }
  }

  template {
    # 0 between demos (protects the credit); 1 while runs should be picked up.
    min_replicas = var.worker_replicas
    max_replicas = max(var.worker_replicas, 1)

    container {
      name    = "worker"
      image   = local.image["proofline"]
      cpu     = 1.0
      memory  = "2Gi"
      command = var.image_tag == "" ? null : ["proofline", "worker"]

      dynamic "env" {
        for_each = {
          PROOFLINE_DATABASE_URL         = "database-url"
          PROOFLINE_LLM_API_KEY          = "llm-api-key"
          PROOFLINE_SEARCH_API_KEY       = "search-api-key"
          PROOFLINE_APPROVAL_PUBLIC_KEY  = "approval-public-key"
          PROOFLINE_REMOTE_SANDBOX_TOKEN = "remote-sandbox-token"
          # Opens what the web app sealed: test access, tracker tokens, chat webhooks.
          PROOFLINE_SESSION_SECRET = "session-secret"
        }
        content {
          name        = env.key
          secret_name = env.value
        }
      }
      dynamic "env" {
        for_each = contains(keys(local.kv_secrets), "tracker-github-token") ? ["x"] : []
        content {
          name        = "PROOFLINE_TRACKER_GITHUB_TOKEN"
          secret_name = "tracker-github-token"
        }
      }
      dynamic "env" {
        for_each = {
          PROOFLINE_LLM_BASE_URL                          = "${var.openai_endpoint}openai/v1/"
          PROOFLINE_LLM_MODEL                             = var.llm_model
          PROOFLINE_SEARCH_ENDPOINT                       = var.search_endpoint
          PROOFLINE_SANDBOX_BACKEND                       = "aca"
          PROOFLINE_ACA_JOB_ID                            = azurerm_container_app_job.runner.id
          PROOFLINE_API_INTERNAL_URL                      = "http://${azurerm_container_app.api.name}" # app-to-app, inside the environment
          PROOFLINE_RUNNER_IMAGE                          = local.image["proofline-runner"]
          PROOFLINE_TARGETS_FILE                          = "/app/targets.azure.yaml"
          PROOFLINE_RUNS_DIR                              = "/tmp/runs"
          PROOFLINE_PUBLIC_URL                            = local.public_url                   # links in chat messages
          PROOFLINE_PLATFORM_MONTHLY_USD                  = tostring(var.platform_monthly_usd) # scheduled runs
          PROOFLINE_APPLICATIONINSIGHTS_CONNECTION_STRING = var.app_insights_connection_string
          AZURE_CLIENT_ID                                 = var.control_identity_client_id
        }
        content {
          name  = env.key
          value = env.value
        }
      }
    }
  }
}

# The control identity may start runner executions, and nothing else in the sandbox.
resource "azurerm_role_assignment" "start_runner" {
  scope                = azurerm_container_app_job.runner.id
  role_definition_name = "Container Apps Jobs Operator" # read and start, no write
  principal_id         = var.control_identity_principal
}

# -- the app under test and the runner (no internet: see the network module) ----

resource "azurerm_container_app" "shoplite" {
  name                         = "shoplite"
  resource_group_name          = var.resource_group_name
  container_app_environment_id = azurerm_container_app_environment.this.id
  revision_mode                = "Single"
  workload_profile_name        = "Consumption"
  tags                         = var.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [var.sandbox_identity_id]
  }

  registry {
    server   = azurerm_container_registry.this.login_server
    identity = var.sandbox_identity_id
  }

  # Internal ingress for the app under test; generated tests are its clients and
  # carry no certificates.
  ingress {                  # NOSONAR
    external_enabled = false # reachable only inside the sandbox environment
    target_port      = var.image_tag == "" ? 80 : 8000
    traffic_weight {
      percentage      = 100
      latest_revision = true
    }
  }

  template {
    min_replicas = 0
    max_replicas = 1
    container {
      name   = "shoplite"
      image  = local.image["shoplite"]
      cpu    = 0.25
      memory = "0.5Gi"
      env {
        name  = "SHOPLITE_TEST_MODE"
        value = "1"
      }
    }
  }
}

resource "azurerm_container_app_job" "runner" {
  name                         = "caj-${var.prefix}-runner"
  location                     = var.location
  resource_group_name          = var.resource_group_name
  container_app_environment_id = azurerm_container_app_environment.this.id
  workload_profile_name        = "Consumption"
  replica_timeout_in_seconds   = 900
  replica_retry_limit          = 0
  tags                         = var.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [var.sandbox_identity_id]
  }

  registry {
    server   = azurerm_container_registry.this.login_server
    identity = var.sandbox_identity_id
  }

  manual_trigger_config {
    parallelism              = 1
    replica_completion_count = 1
  }

  template {
    container {
      name    = "runner"
      image   = local.image["proofline-runner"]
      cpu     = 1.0
      memory  = "2Gi"
      command = ["python", "/opt/proofline/remote_runner.py"]
    }
  }
}
