variable "prefix" { type = string }
variable "location" { type = string }
variable "postgres_location" { type = string }
variable "resource_group_name" { type = string }
variable "tags" {
  type    = map(string)
  default = {}
}
variable "pinned_hosts" {
  description = "Host names allowed on 443 by their current IPv4 addresses (services without a usable service tag)."
  type        = list(string)
  default     = []
}
