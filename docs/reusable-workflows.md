# Reusable GitHub Actions workflows

Service repositories call these workflows. Nothing in this repository deploys a service. Every workflow under `.github/workflows/` is `workflow_call` only.

CI runs for the caller's event, including pull requests. Docker pushes and GKE deploys run only when the calling ref is `refs/heads/main`.

## Main-only deploy rule

`docker-build-push.yml` and `deploy-gke.yml` check `GITHUB_REF` before they authenticate to Google or change a cluster. Any other ref fails the job. That includes pull request merge refs (`refs/pull/*/merge`) and branch pushes.

`bypass-prod` in the **HEAD commit message** skips **hk-prod only**, and only after the ref is already `refs/heads/main`. It still deploys hk-dev. It cannot push an image or deploy from any other branch. Jenkins today deploys hk-dev from feature branches. These workflows do not.

`bypass-tests` in that same HEAD commit message skips the optional hk-dev integration tests only. hk-dev still deploys. hk-prod still deploys unless the message also contains `bypass-prod`. Callers that leave `integration_tests` off never consult `bypass-tests`.

Do not call these workflows from `pull_request_target`. That event sets `github.ref` to the base branch, so a pull request would look like `main`.

Inside a called workflow, `github.event_name` is `workflow_call`. The guard uses `github.ref` / `GITHUB_REF`, which stays the caller's ref.

## What gets deployed

| Target | Cluster | Location | Namespace default |
| --- | --- | --- | --- |
| hk-dev, then hk-prod | `mazecare-hk-dev`, then `mazecare-hk-prod` | `asia-east2` | `mazecare-hk-dev`, `mazecare-hk-prod` |
| Project | `mazecare-cicd` | | |
| Images | `asia.gcr.io/mazecare-cicd/<image_name>` | tags `github.run_number` and `latest` | |

`mazecare-eu-prod` is not deployed. Manifests for it can stay in a service repo. A service that needs eu-prod has to add that deploy in its own repository. There is no shared input that turns it on.

Deploy order is hk-dev, then optional integration tests, then hk-prod. hk-prod does not start if hk-dev fails. When integration tests are required, hk-prod does not start if those tests fail or if no integration test executed. A health URL that never returns HTTP 200 or 401 logs a warning and the tests still run, so that wait alone does not skip hk-prod. For each cluster, apply order is:

1. The service manifest (`infra/mazecare-hk-dev/k8s.yaml` or `infra/mazecare-hk-prod/k8s.yaml`, unless the caller overrides it).
2. `k8s-gateway.yaml` in that environment folder, when the file exists. hk-dev reads only `infra/mazecare-hk-dev/k8s-gateway.yaml`. hk-prod reads only `infra/mazecare-hk-prod/k8s-gateway.yaml`. A repository without that file skips this step. Callers do not pass the path.
3. The optional extra manifest, when the caller set one.

`infra/mazecare-eu-prod/k8s-gateway.yaml` is never applied. The deploy action refuses every cluster except `mazecare-hk-dev` and `mazecare-hk-prod`, and the Gateway path is taken from that allowlist rather than from the manifest directory.

If the caller already passed `k8s-gateway.yaml` as the service manifest or the extra manifest, it is applied once.

Then `kubectl set image` and `kubectl rollout status` (300s). The container name defaults to the deployment name, which matches the current manifests (`auth-deployment`, `agent-deployment`, `gateway-deployment`).

## Optional integration tests after hk-dev

Off unless the caller sets `integration_tests: true` on `dotnet-service.yml` or `deploy-gke.yml`. `node-service.yml` does not forward these inputs. A service that omits them deploys hk-dev and then hk-prod exactly as before, and it does not need `MAILSLURP_API_KEY`.

When `integration_tests` is true and the HEAD commit message does not contain `bypass-tests`, `deploy-gke.yml` does this after hk-dev succeeds and before hk-prod:

1. Require `integration_health_url`, `integration_test_project`, and the workflow secret `MAILSLURP_API_KEY`. The secret is the caller's repository or organization Actions secret. This repository does not store a key. The value is passed only into the prepare step and the test step. It is not printed.
2. Build that test project with `dotnet build --configuration Debug`. The deploy job checks out a fresh tree, so the Debug build has to happen here. CI may have used `configuration: Release` on another runner. `--no-build` would have nothing to run without this build. The SDK is the caller's `dotnet_version` (`11.0.x` by default).
3. Poll the health URL up to 15 times, 2 seconds apart. Each request allows 15 seconds. HTTP 200 or 401 ends the wait early. When all 15 attempts return another status, including a connection error recorded as HTTP 000, the step logs a warning and continues to the integration tests. The step stays successful. Redirects are not followed. This matches the gateway-service Jenkins stage `Integration tests of mazecare-hk-dev`, which runs `dotnet test` after the same loop whether or not it saw HTTP 200 or 401.
4. Run:

   ```bash
   dotnet test <integration_test_project> \
     --configuration Debug \
     --no-build \
     --filter 'Category~Integration' \
     --logger 'console;verbosity=detailed' \
     --logger 'trx;LogFileName=results.trx' \
     --results-directory "${RUNNER_TEMP}/hk-dev-integration-trx" \
     -p:VSTestTestCaseFilter=Category~Integration
   ```

   `MAILSLURP_API_KEY` is set in the environment for that step. The step also writes a TRX file under the runner temp directory and fails if fewer than one test executed. A zero-test result does not deploy hk-prod. The TRX file is not uploaded.

The health URL is an `https` URL whose host is `mazecare.com` or a subdomain of it, with no userinfo, query, or fragment. It is written to the log. Do not put a credential in it. gateway-service uses `https://api-hk-dev.mazecare.com/health`.

A failed integration test, or a run that executed no integration test, leaves the new image on hk-dev and skips hk-prod. The health wait logs a warning and still reaches those tests, and hk-prod still runs when the tests pass. `mazecare-eu-prod` stays out of this stage.

The deploy job timeout is 60 minutes so the test run has room after the rollouts.

### VSTestTestCaseFilter

gateway-service's test project sets `VSTestTestCaseFilter` to `FullyQualifiedName~GatewayService.Tests.Unit` when `GITHUB_ACTIONS` is `true`. That keeps the unfiltered `dotnet test` in `dotnet-ci.yml` on unit tests. The same property is evaluated again by `dotnet test --no-build`, and it would exclude `Category~Integration`.

The integration step sets the MSBuild global property `VSTestTestCaseFilter` to `Category~Integration`. `dotnet test --filter` is forwarded as that same property. A global property replaces the project-file value for this step, so the unit-only filter does not apply. Callers leave the test project as it is.

Set the property to `Category~Integration`. An empty global property would also block the project file, and dropping `--filter` would then run every test. An environment variable named `VSTestTestCaseFilter` does not override the project file. `dotnet-ci.yml` does not set the property, so the unit filter still applies to CI.

### Opt in from a service repository

Create an Actions secret named `MAILSLURP_API_KEY` on the service repository (or an organization secret the workflow can read). Pass it on the calling job. Pin to `@main` after this change is merged, or pin to a commit SHA.

```yaml
jobs:
  service:
    permissions:
      contents: read
      id-token: write
    uses: mazecare/.github/.github/workflows/dotnet-service.yml@main
    with:
      solution: GatewayService.sln
      image_name: gateway
      deployment_name: gateway-deployment
      test_project: test/GatewayService.Tests/GatewayService.Tests.csproj
      hk_dev_extra_manifest: infra/mazecare-hk-dev/k8s-httproute.yaml
      hk_prod_extra_manifest: infra/mazecare-hk-prod/k8s-httproute.yaml
      integration_tests: true
      integration_health_url: https://api-hk-dev.mazecare.com/health
      integration_test_project: test/GatewayService.Tests/GatewayService.Tests.csproj
    secrets:
      MAILSLURP_API_KEY: ${{ secrets.MAILSLURP_API_KEY }}
```

`test_project` is still the CI project. `integration_test_project` is the project built and run after hk-dev. For gateway-service they are the same csproj. A caller of `deploy-gke.yml` passes the same three inputs, `dotnet_version` when it is not `11.0.x`, and the same secret.

`bypass-tests` in the HEAD commit message skips steps 1–4 and still deploys hk-prod, unless the message also contains `bypass-prod`.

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

Pull requests run restore, build, and tests. Pushing `main` also builds the image and deploys hk-dev, then hk-prod. Integration tests run between those deploys only when `integration_tests` is true.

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

Jenkins then waits for `https://api-hk-dev.mazecare.com/health` (15 attempts, 2 seconds apart) and runs `Category~Integration` before hk-prod, unless the commit message contains `bypass-tests`. The wait continues into the tests when the URL never returns HTTP 200 or 401. Opt in with the inputs in [Optional integration tests after hk-dev](#optional-integration-tests-after-hk-dev). Until gateway-service sets `integration_tests: true` and passes `MAILSLURP_API_KEY`, its GitHub deploy does not run that stage.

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

**Secrets:** Do not copy the Jenkins JSON key (`mazecare-tech-service-account` / `mazecare-ci-cd`) into a GitHub secret. Authentication is `google-github-actions/auth@v2` with Workload Identity Federation.

`MAILSLURP_API_KEY` is the only Actions secret these workflows accept. Callers pass it when `integration_tests` is true. `deploy-gke.yml` and `dotnet-service.yml` declare it as optional. `node-service.yml` does not declare it. The workflow does not print the value and does not contain a key.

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
| `deploy-gke.yml` | Main only. hk-dev, optional `Category~Integration` tests, then hk-prod unless the commit message contains `bypass-prod`. `bypass-tests` skips the tests. Applies `k8s-gateway.yaml` for that cluster when the file exists |
| `dotnet-service.yml` | CI, then docker and deploy on `main`. Forwards optional integration-test inputs and `MAILSLURP_API_KEY` |
| `node-service.yml` | Same for Node.js |
