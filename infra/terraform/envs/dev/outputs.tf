output "api_url" { value = module.apps.api_url }
output "registry" { value = module.apps.registry_login_server }
output "runner_job_id" { value = module.apps.runner_job_id }
output "key_vault_uri" { value = module.security.key_vault_uri }

output "domain_verification_id" {
  value       = module.apps.domain_verification_id
  description = "Value of the asuid TXT record for a custom domain (docs/azure.md)."
  sensitive   = true # the provider marks it sensitive; read it with `terraform output -raw`
}
