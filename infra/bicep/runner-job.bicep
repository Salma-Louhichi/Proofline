// The sandboxed runner as an Azure Container Apps Job: the same resource as
// azurerm_container_app_job.runner in infra/terraform/modules/containerapps,
// written in Bicep to compare the two tools (ADR-013).
//
//   az deployment group create -g rg-proofline-dev -f infra/bicep/runner-job.bicep \
//     -p environmentId=<sandbox env id> identityId=<sandbox identity id> \
//        registryServer=<acr>.azurecr.io image=<acr>.azurecr.io/proofline-runner:<tag>

@description('Name of the job.')
param name string = 'caj-proofline-dev-runner-bicep'

@description('Region; must be allowed by the subscription policy.')
param location string = 'francecentral'

@description('Resource id of the sandbox Container Apps environment (no internet egress).')
param environmentId string

@description('User-assigned identity that may pull from the registry (AcrPull only).')
param identityId string

@description('Registry login server, e.g. crproofline09f615.azurecr.io.')
param registryServer string

@description('Runner image, pinned by tag or digest.')
param image string

@description('Seconds before an execution is killed.')
@minValue(60)
@maxValue(3600)
param replicaTimeout int = 900

param tags object = {
  project: 'proofline'
  environment: 'dev'
  managed_by: 'bicep'
}

resource runner 'Microsoft.App/jobs@2024-03-01' = {
  name: name
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${identityId}': {}
    }
  }
  properties: {
    environmentId: environmentId
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: 'Manual'
      replicaTimeout: replicaTimeout
      replicaRetryLimit: 0
      manualTriggerConfig: {
        parallelism: 1
        replicaCompletionCount: 1
      }
      registries: [
        {
          server: registryServer
          identity: identityId
        }
      ]
    }
    template: {
      containers: [
        {
          name: 'runner'
          image: image
          command: [
            'python'
            '/opt/proofline/remote_runner.py'
          ]
          resources: {
            cpu: json('1.0')
            memory: '2Gi'
          }
        }
      ]
    }
  }
}

output jobId string = runner.id
