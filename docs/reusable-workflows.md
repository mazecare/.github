# Reusable GitHub Actions workflows

Service repositories call these workflows. Nothing in this repository deploys a service. Every workflow under `.github/workflows/` is `workflow_call` only.

CI runs for the caller's event, including pull requests. Docker pushes and GKE deploys run only when the calling ref is `refs/heads/main`.

## Main-only deploy rule

`docker-build-push.yml` and `deploy-gke.yml` check `GITHUB_REF` before they authenticate to Google or change a cluster. Any other ref fails the job. That includes pull request merge refs (`refs/pull/*/merge`) and branch pushes.

`bypass-prod` in the **HEAD commit message** skips **hk-prod only**, and only after the ref is already `refs/heads/main`. It still deploys hk-dev. It cannot push an image or deploy from any other branch. Jenkins today deploys hk-dev from feature branches. These workflows do not.

Do not call these workflows from `pull_request_target`. That event sets `github.ref` to the base branch, so a pull request would look like `main`.

Inside a called workflow, `github.event_name` is `workflow_call`. The guard uses `github.ref` / `GITHUB_REF`, which stays the caller's ref.

## What gets deployed

| Target | Cluster | Location | Namespace default |
| --- | --- | --- | --- |
| hk-dev, then hk-prod | `mazecare-hk-dev`, then `mazecare-hk-prod` | `asia-east2` | `mazecare-hk-dev`, `mazecare-hk-prod` |
| Project | `mazecare-cicd` | | |
| Images | `asia.gcr.io/mazecare-cicd/<image_name>` | tags `github.run_number` and `latest` | |

`mazecare-eu-prod` is not deployed. Manifests for it can stay in a service repo. A service that needs eu-prod has to add that deploy in its own repository. There is no shared input that turns it on.

Deploy order is hk-dev, then hk-prod. hk-prod does not start if hk-dev fails. For each cluster, apply order is:

1. The service manifest (`infra/mazecare-hk-dev/k8s.yaml` or `infra/mazecare-hk-prod/k8s.yaml`, unless the caller overrides it).
2. `k8s-gateway.yaml` in that environment folder, when the file exists. hk-dev reads only `infra/mazecare-hk-dev/k8s-gateway.yaml`. hk-prod reads only `infra/mazecare-hk-prod/k8s-gateway.yaml`. A repository without that file skips this step. Callers do not pass the path.
3. The optional extra manifest, when the caller set one.

`infra/mazecare-eu-prod/k8s-gateway.yaml` is never applied. The deploy action refuses every cluster except `mazecare-hk-dev` and `mazecare-hk-prod`, and the Gateway path is taken from that allowlist rather than from the manifest directory.

If the caller already passed `k8s-gateway.yaml` as the service manifest or the extra manifest, it is applied once.

Then `kubectl set image` and `kubectl rollout status` (300s). The container name defaults to the deployment name, which matches the current manifests (`auth-deployment`, `agent-deployment`, `gateway-deployment`).

## Call from a service repository

Pin to `@main` after this change is merged, or pin to a commit SHA.

The caller has to grant the OIDC token. Organization or repository default `GITHUB_TOKEN` permissions often omit it.

```yaml
name: CI

on:
  pull_request:
  push:
    branches:
      - main

permissions:
  contents: read
  id-token: write

jobs:
  service:
    permissions:
      contents: read
      id-token: write
    uses: mazecare/.github/.github/workflows/dotnet-service.yml@main
    with:
      solution: AuthService.sln
      image_name: auth
      deployment_name: auth-deployment
      # test_project: tests/AuthService.Tests/AuthService.Tests.csproj
```

`image_name` is the Jenkins `DOCKER_NAME` (`auth`, `accounting`), not the GitHub repository name.

Pull requests run restore, build, and tests. Pushing `main` also builds the image and deploys hk-dev, then hk-prod.

### .NET CI only

```yaml
jobs:
  ci:
    permissions:
      contents: read
    uses: mazecare/.github/.github/workflows/dotnet-ci.yml@main
    with:
      solution: AuthService.sln
      test_project: tests/AuthService.Tests/AuthService.Tests.csproj
```

`dotnet test` runs only when `test_project` is non-empty. The SDK is `11.0.x` via `actions/setup-dotnet`.

### Node.js (agent-service)

Jenkins compiles agent-service with Node 24 and `npx tsc`. The workflow accepts Node 22 or 24 and defaults to 24. `npm ci` needs `package-lock.json`.

agent-service manifests do not set a namespace, and Jenkins applies them to the cluster default namespace. Pass empty namespaces to keep that. Also pass the HTTPRoute files. The .NET defaults (`mazecare-hk-dev` / `mazecare-hk-prod`) are for the other services.

```yaml
jobs:
  service:
    permissions:
      contents: read
      id-token: write
    uses: mazecare/.github/.github/workflows/node-service.yml@main
    with:
      node_version: "24"
      build_command: npx tsc
      image_name: agent-service
      deployment_name: agent-deployment
      hk_dev_namespace: ""
      hk_prod_namespace: ""
      hk_dev_extra_manifest: infra/mazecare-hk-dev/k8s-httproute.yaml
      hk_prod_extra_manifest: infra/mazecare-hk-prod/k8s-httproute.yaml
```

Use `build_command: npm run build` only when that script exists. agent-service does not define one.

### gateway-service

gateway-service calls `dotnet-service.yml@main` and passes `k8s-httproute.yaml` as the extra manifest. Leave that input as the HTTPRoute. The Gateway file stays at `infra/mazecare-hk-dev/k8s-gateway.yaml` and `infra/mazecare-hk-prod/k8s-gateway.yaml`, and the shared deploy applies it when the file is present.

Jenkins applies `k8s.yaml`, then `k8s-gateway.yaml`, then `k8s-httproute.yaml` on hk-dev and hk-prod. This workflow uses that order. There is still no shared eu-prod deploy. `infra/mazecare-eu-prod/` can stay in the service repository.

### Calling docker or deploy directly

`dotnet-service.yml` and `node-service.yml` already skip docker and deploy off `main`. A repository that calls `docker-build-push.yml` or `deploy-gke.yml` itself should use the same `if`. If it forgets, those workflows still fail closed before they talk to Google.

```yaml
jobs:
  docker:
    if: ${{ github.ref == 'refs/heads/main' }}
    permissions:
      contents: read
      id-token: write
    uses: mazecare/.github/.github/workflows/docker-build-push.yml@main
    with:
      image_name: auth
  deploy:
    needs: docker
    if: ${{ success() && needs.docker.result == 'success' && github.ref == 'refs/heads/main' }}
    permissions:
      contents: read
      id-token: write
    uses: mazecare/.github/.github/workflows/deploy-gke.yml@main
    with:
      image_name: auth
      deployment_name: auth-deployment
```

Keep docker and deploy in the **same workflow run** so the deployed tag is that run's `github.run_number`. `image_tag` overrides the tag if you need a different one.

Optional `build_args` is one `KEY=VALUE` per line, for Dockerfiles that still take `APP_NAME`.

## Repository access

In `mazecare/.github`, set Actions → General → Access to allow repositories in the `mazecare` organization. Private callers cannot use these workflows until that is set.

Add `gha-creds-*.json` to each service `.dockerignore` so a credential file cannot be copied into an image.

The cluster API must be reachable from the runner (`ubuntu-latest` by default). Pass `runs_on` if a service needs a self-hosted runner. A self-hosted runner has to be on Actions runner 2.336.0 or newer, because these workflows reference sibling actions with `$/`.

## Variables and secrets

Set these as **organization** variables (Settings → Secrets and variables → Actions → Variables). A repository variable of the same name overrides the organization value, so do not set copies on individual service repos. Variables stored only on `mazecare/.github` are not visible to other repositories.

| Name | Required | Value |
| --- | --- | --- |
| `GCP_WORKLOAD_IDENTITY_PROVIDER` | Yes | Full provider resource name: `projects/PROJECT_NUMBER/locations/global/workloadIdentityPools/POOL/providers/PROVIDER` |
| `GCP_SERVICE_ACCOUNT` | No | `mazecare-tech-service-account@mazecare-cicd.iam.gserviceaccount.com` |

`GCP_SERVICE_ACCOUNT` defaults to that address when the variable is unset. The project **number** is not in this repository. Read it from GCP when creating the provider, then store the resulting resource name in the variable.

`docker-build-push.yml` and `deploy-gke.yml` read these organization variables and pass them into `.github/actions/resolve-gcp-identity`. A composite action cannot use the `vars` context in `action.yml`. The runner rejects the file while loading it, before any step runs, and the deploy job never starts. Do not put `vars` expressions back into that action.

**Secrets:** none. Do not copy the Jenkins JSON key (`mazecare-tech-service-account` / `mazecare-ci-cd`) into a GitHub secret. Authentication is `google-github-actions/auth@v2` with Workload Identity Federation.

Workload Identity is not set up yet. An org admin needs to, in project `mazecare-cicd`:

1. Create a Workload Identity Pool and an OIDC provider. Issuer: `https://token.actions.githubusercontent.com`.
2. Map `google.subject=assertion.sub`, `attribute.repository=assertion.repository`, `attribute.repository_owner=assertion.repository_owner`, and `attribute.ref=assertion.ref`.
3. Set an attribute condition that requires both `assertion.repository_owner == 'mazecare'` and `assertion.ref == 'refs/heads/main'`. The ref condition is required. `bypass-prod` must not widen it.
4. Grant that principal `roles/iam.workloadIdentityUser` on `mazecare-tech-service-account@mazecare-cicd.iam.gserviceaccount.com`.
5. Grant that service account `roles/container.developer` on project `mazecare-cicd`, and push access to Container Registry `asia.gcr.io/mazecare-cicd` (Storage Admin on bucket `artifacts.mazecare-cicd.appspot.com`).
6. Put the provider's full resource name in the organization variable `GCP_WORKLOAD_IDENTITY_PROVIDER`.

## Workflow files

| File | When it runs |
| --- | --- |
| `dotnet-ci.yml` | Restore, build, and `dotnet test` when `test_project` is set |
| `node-ci.yml` | `npm ci`, then `npx tsc` or `build_command` |
| `docker-build-push.yml` | Main only. Push `:github.run_number` and `:latest` |
| `deploy-gke.yml` | Main only. hk-dev, then hk-prod unless the commit message contains `bypass-prod`. Applies `k8s-gateway.yaml` for that cluster when the file exists |
| `dotnet-service.yml` | CI, then docker and deploy on `main` |
| `node-service.yml` | Same for Node.js |
