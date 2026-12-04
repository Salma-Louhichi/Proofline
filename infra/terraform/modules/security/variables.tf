variable "prefix" { type = string }
variable "location" { type = string }
variable "resource_group_name" { type = string }
variable "key_vault_name" { type = string }
variable "secrets" {
  description = "Secret name → value; written to Key Vault, read by Container Apps."
  type        = map(string)
  sensitive   = true
}
variable "secrets_expire" {
  description = "Expiry of every secret; matches the end of the student credit."
  type        = string
  default     = "2027-11-30T00:00:00Z"
}
variable "tags" {
  type    = map(string)
  default = {}
}
variable "admin_object_ids" {
  description = "Entra ID object ids of the people who read and rotate secrets."
  type        = list(string)
  default     = []
}
