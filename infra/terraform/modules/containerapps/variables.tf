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
