variable "prefix" { type = string }
variable "location" { type = string }
variable "resource_group_name" { type = string }
variable "openai_name" { type = string }
variable "deployments" {
  type = map(object({ version = string, capacity = number }))
}
variable "tags" {
  type    = map(string)
  default = {}
}
