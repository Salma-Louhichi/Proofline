variable "prefix" { type = string }
variable "location" { type = string }
variable "resource_group_name" { type = string }
variable "subscription_id" { type = string }
variable "monthly_budget_usd" {
  type    = number
  default = 20
}
variable "budget_start" {
  type    = string
  default = "2026-11-01T00:00:00Z"
}
variable "tags" {
  type    = map(string)
  default = {}
}
