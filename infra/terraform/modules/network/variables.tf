variable "prefix" { type = string }
variable "location" { type = string }
variable "sandbox_location" { type = string }
variable "resource_group_name" { type = string }
variable "api_ip" {
  description = "Static IP of the control environment (the API); null on the first apply."
  type        = string
  default     = null
}
variable "tags" {
  type    = map(string)
  default = {}
}
