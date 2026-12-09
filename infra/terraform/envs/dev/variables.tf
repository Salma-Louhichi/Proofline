variable "subscription_id" { type = string }
variable "location" {
  description = "Must be one the subscription policy allows (France Central, Spain Central, ...)."
  type        = string
  default     = "francecentral"
}
variable "postgres_location" {
  description = "B1ms is not offered to this subscription in France Central."
  type        = string
  default     = "spaincentral"
}
variable "suffix" {
  description = "Makes globally unique names (storage, registry, vault, search)."
  type        = string
  default     = "09f615"
}
variable "image_tag" {
  type    = string
  default = ""
}
variable "worker_replicas" {
  type    = number
  default = 0
}
variable "tracker_github_token" {
  type      = string
  sensitive = true
  default   = ""
}
variable "key_vault_admin_object_ids" {
  description = "People who read secrets (GitHub variable KEY_VAULT_ADMIN_OBJECT_IDS, a JSON list)."
  type        = list(string)
  default     = []
}

# Sign-in with an OpenID Connect provider (docs/azure.md, "Sign-in").
variable "public_url" {
  type    = string
  default = ""
}
variable "oidc_issuer" {
  type    = string
  default = ""
}
variable "oidc_client_id" {
  type    = string
  default = ""
}
variable "oidc_client_secret" {
  type      = string
  sensitive = true
  default   = ""
}
variable "stripe_webhook_secret" {
  type      = string
  sensitive = true
  default   = ""
}
variable "stripe" {
  description = "Stripe billing, not secret: link_team, link_business, price_team, price_business, portal_url"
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
  type    = bool
  default = false
}
