output "api_url" { value = module.apps.api_url }
output "registry" { value = module.apps.registry_login_server }
output "runner_job_id" { value = module.apps.runner_job_id }
output "key_vault_uri" { value = module.security.key_vault_uri }
