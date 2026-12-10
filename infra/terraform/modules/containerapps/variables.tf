variable "prefix" { type = string }
variable "location" { type = string }
variable "resource_group_name" { type = string }
variable "registry_name" { type = string }
variable "image_tag" {
  description = "Image tag pushed by deploy.yml; empty on the first apply (placeholders)."
  type        = string
  default     = ""
}
variable "worker_replicas" {
  type    = number
  default = 0
}
variable "log_analytics_workspace_id" { type = string }
variable "subnet_id" { type = string }
variable "control_identity_id" { type = string }
variable "control_identity_principal" { type = string }
variable "control_identity_client_id" { type = string }
variable "sandbox_identity_id" { type = string }
variable "sandbox_identity_principal" { type = string }
variable "secret_ids" {
  description = "Key Vault secret ids by secret name."
  type        = map(string)
}
variable "openai_endpoint" { type = string }
variable "search_endpoint" { type = string }
variable "llm_model" {
  type    = string
  default = "gpt-5-mini"
}
variable "app_insights_connection_string" {
  type      = string
  sensitive = true
}
variable "tags" {
  type    = map(string)
  default = {}
}

variable "api_app_name" {
  type        = string
  default     = "proofline"
  description = "Name of the API container app; it is also the first label of its public address."
}

# Sign-in with an OpenID Connect provider (Entra ID, Auth0, Okta). Leave the
# issuer empty to keep only the API-token sign-in.
variable "public_url" {
  type        = string
  default     = ""
  description = "Address users reach, e.g. https://proofline.example.com (default: the app's own address)."
}
variable "oidc_issuer" {
  type    = string
  default = ""
}
variable "oidc_client_id" {
  type    = string
  default = ""
}
variable "platform_monthly_usd" {
  description = "The most all customers together may spend on models in a month (sign-up is open)"
  type        = number
  default     = 20
}
variable "data_region" {
  description = "Where customer data is stored, as shown to customers"
  type        = string
  default     = "the European Union: France Central (Paris), the database in Spain Central (Madrid)"
}
variable "stripe" {
  description = "Stripe billing settings that are not secret (billing.py)"
  type        = map(string)
  default     = {}
}
variable "oidc_metadata" {
  description = "Pinned provider metadata (issuer, authorization endpoint, public keys) as JSON; the app then never calls the provider"
  type        = string
  default     = ""
}
variable "oidc_provider_name" {
  type    = string
  default = ""
}
variable "oidc_trust_email" {
  type        = bool
  default     = false
  description = "Trust email addresses without an email_verified claim (Entra ID work accounts)."
}
