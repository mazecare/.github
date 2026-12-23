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
| Images | `asia.gcr.io/mazecare-cicd/<image_name>` | tags `github.run_number` and `latest`, plus registry cache `:buildcache` | |

`mazecare-eu-prod` is not deployed. Manifests for it can stay in a service repo. A service that needs eu-prod has to add that deploy in its own repository. There is no shared input that turns it on.

On `main`, `dotnet-service.yml` runs unit tests and the image build at the same time. The build pushes `${IMAGE}:${GITHUB_RUN_NUMBER}` and the registry cache. It does not push `:latest`. A promote job needs both the unit-test job and the build, then retags that run number as `:latest`. Deploy needs the unit tests and the run-number image, and it runs only on `refs/heads/main`. It does not wait for any other job. If unit tests fail, `:latest` stays where it is and deploy does not run. The run-number tag may already be in the registry. That is acceptable. When `integration_tests` is true, that same unit-test job compiles Debug and uploads the output deploy reuses. The service image tag is still `github.run_number`.

`node-service.yml` still runs CI, then the image build. That build pushes both the run-number tag and `:latest`, because `push_latest` defaults to true. A direct call of `docker-build-push.yml` does the same unless it sets `push_latest: false`.

The image build uses Buildx. It does not pass `--no-cache`. It imports cache from `:latest` and from `:buildcache`, and it writes `:buildcache` back with `mode=max` so the SDK stage of a multi-stage Dockerfile is reused. The cache manifest is a single OCI image (`image-manifest=true`), which Google Container Registry accepts. Provenance and SBOM attestations are off so the service image stays a single-platform manifest. Jenkins keeps a local builder cache on its agent. GitHub-hosted runners do not, so the cache lives in the registry. A missing cache tag does not fail the build.

Deploy order is hk-dev, then optional integration tests, then hk-prod. hk-prod does not start if hk-dev fails. When integration tests are required, hk-prod does not start if those tests fail or if no integration test executed. For each cluster, apply order is:

1. The service manifest (`infra/mazecare-hk-dev/k8s.yaml` or `infra/mazecare-hk-prod/k8s.yaml`, unless the caller overrides it).
2. `k8s-gateway.yaml` in that environment folder, when the file exists. hk-dev reads only `infra/mazecare-hk-dev/k8s-gateway.yaml`. hk-prod reads only `infra/mazecare-hk-prod/k8s-gateway.yaml`. A repository without that file skips this step. Callers do not pass the path.
3. The optional extra manifest, when the caller set one.

`infra/mazecare-eu-prod/k8s-gateway.yaml` is never applied. The deploy action refuses every cluster except `mazecare-hk-dev` and `mazecare-hk-prod`, and the Gateway path is taken from that allowlist rather than from the manifest directory.

If the caller already passed `k8s-gateway.yaml` as the service manifest or the extra manifest, it is applied once.

Then `kubectl set image` and `kubectl rollout status` (300s). The container name defaults to the deployment name, which matches the current manifests (`auth-deployment`, `agent-deployment`, `gateway-deployment`).

## Optional integration tests after hk-dev

Off unless the caller sets `integration_tests: true` on `dotnet-service.yml` or `deploy-gke.yml`. `node-service.yml` does not forward these inputs. A service that omits them deploys hk-dev and then hk-prod exactly as before, and it does not need `MAILSLURP_API_KEY`. Callers that leave `integration_tests` false keep the unit-test configuration they passed (`Release` unless they set `configuration`). They do not upload a build artifact and they do not run the integration stage.

When `integration_tests` is true, the unit-test job builds and tests in Debug, including on pull requests. Release output cannot be reused by `dotnet test --configuration Debug --no-build`. A caller that also passes `configuration` does not override this. `bypass-tests` still compiles Debug for the unit tests. It skips the artifact upload and the integration run.

When that flag is true, the ref is `refs/heads/main`, and the HEAD commit message does not contain `bypass-tests`:

1. The unit-test job restores with `NUGET_PACKAGES` under the workspace, builds the solution in Debug, runs the unit tests, then uploads `bin`, `obj`, and `nuget-packages` as one Actions artifact. The artifact name is `debug-test-build-<run_id>-<run_attempt>`. The run id and attempt are the caller workflow's. `github` inside a called workflow is the caller's context, and `dotnet-ci.yml` and `deploy-gke.yml` are both called from `dotnet-service.yml`, so both jobs belong to that one caller run. `actions/upload-artifact@v7` and `actions/download-artifact@v8` exchange the artifact with the runner artifact token for that run. They do not use `actions/cache`. The download does not pass `run-id` or `github-token`. Those inputs leave the current run and call the REST API, which needs `actions: read` on `GITHUB_TOKEN`. A called workflow cannot add that permission. Callers such as gateway-service grant `contents: read` and `id-token: write` only, and nested workflows can only keep or reduce permissions. Declaring `actions: read` or `actions: write` would stop those callers from starting. The artifact is kept for one day. A later attempt uses a new name, so a full rerun does not collide with the previous attempt. A rerun of failed jobs does not upload again. Deploy then compiles Debug itself.
2. Deploy starts as soon as the unit-test job and the image build have succeeded. It does not wait for a separate integration-test build or a registry push. There is no `integration-test-build` job and no `publish-integration-build` action. Nothing publishes `integration-build-<run_number>` to `asia.gcr.io`. `deploy-gke.yml`, the cluster action, and promotion still refuse to deploy or promote a tag of that shape. The service image remains `github.run_number`.
3. After hk-dev succeeds, and before hk-prod, the deploy job requires `integration_health_url`, `integration_test_project`, and the workflow secret `MAILSLURP_API_KEY`. The secret is the caller's repository or organization Actions secret. This repository does not store a key. The value is passed only into the prepare step and the test step. It is not printed. The URL is checked and written to the log. The workflow does not call it. `https://api-hk-dev.mazecare.com/health` returns HTTP 404 because the app has no `/health` route. Do not add that route to make a wait succeed.
4. The deploy job downloads that artifact, checks that the recorded workspace path matches this runner and that the archive is a Debug build, and unpacks it. It then runs `dotnet test --no-build`. If the artifact name is empty, the artifact is missing, the workspace path differs, the configuration is not Debug, or the unpack fails, the deploy job compiles Debug itself and still runs `dotnet test --no-build`. The SDK is the caller's `dotnet_version` (`11.0.x` by default). A failed unit-test job still blocks deploy, so this compile is not a way around a red unit-test job.
5. Run:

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

   `MAILSLURP_API_KEY` is set in the environment for that step. The step writes a TRX file under the runner temp directory and fails if fewer than one test executed. A zero-test result does not deploy hk-prod. A follow-up `summarize-trx` step always runs (pass or fail) to print failed tests and individual test timings (slowest first) at the end of the job log, write a rich Markdown Job Summary (`$GITHUB_STEP_SUMMARY`), and upload `results.trx`, `test-summary.md`, and `test-results.json` as the `hk-dev-integration-results-<run_id>-<run_attempt>` artifact (14-day retention). Unit tests in `dotnet-ci.yml` emit the same summary and `unit-test-results-<run_id>-<run_attempt>` artifact.

The URL input is an `https` URL whose host is `mazecare.com` or a subdomain of it, with no userinfo, query, or fragment. It is written to the log. Do not put a credential in it. gateway-service still passes `https://api-hk-dev.mazecare.com/health`. The workflow does not call it.

A failed integration test, or a run that executed no integration test, leaves the new image on hk-dev and skips hk-prod. hk-prod still runs when the tests pass. If unit tests fail, deploy does not start, so hk-dev stays on the previous image. `:latest` is promoted only after that unit-test job succeeds. Promotion does not wait for the integration tests. `mazecare-eu-prod` stays out of this stage. `bypass-tests` skips the artifact upload and the test run, and the unit-test job still compiles Debug. A direct caller of `deploy-gke.yml` has no unit-test artifact. That deploy compiles Debug in the deploy job and does not push an image.

The deploy job timeout is 60 minutes so the test run has room after the rollouts.

### VSTestTestCaseFilter

gateway-service's test project sets `VSTestTestCaseFilter` to `Category=Unit` when `GITHUB_ACTIONS` is `true` and that property is empty. That keeps the unfiltered `dotnet test` in `dotnet-ci.yml` on unit tests. The same property is evaluated again by `dotnet test --no-build`, and it would exclude `Category~Integration`.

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

`test_project` is still the CI project. `integration_test_project` is the project executed after hk-dev. For gateway-service they are the same csproj, so the Debug unit-test build is the one deploy reuses. A caller of `deploy-gke.yml` passes the same three inputs, `dotnet_version` when it is not `11.0.x`, and the same secret. It does not pass `integration_build_artifact`. `deploy-gke.yml` compiles Debug in the deploy job.

`bypass-tests` in the HEAD commit message skips the artifact upload and the test run, and still deploys hk-prod, unless the message also contains `bypass-prod`. The unit-test job still compiles Debug when `integration_tests` is true.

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

Pull requests run restore, build, and tests. When `integration_tests` is true those tests use Debug. Otherwise they use `configuration`, which defaults to Release. Pushing `main` runs unit tests in parallel with the image build, promotes `:latest` after those tests pass, then deploys hk-dev and hk-prod. Integration tests run between those deploys only when `integration_tests` is true. Deploy starts when the unit tests and the run-number image have both succeeded.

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

`dotnet test` runs only when `test_project` is non-empty. The SDK is `11.0.x` via `actions/setup-dotnet`. The test step passes a runsettings file that keeps xUnit's default: tests in different collections run in parallel, and `MaxParallelThreads` 0 uses one worker per logical CPU. Each test class is its own collection unless the project marks a `[Collection]`. `ParallelizeAssembly` is not set, so a project `xunit.runner.json` still decides that. This does not turn on extra workers for NUnit, and it does not shard tests. The integration-test step does not use this file.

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

Jenkins still polls `https://api-hk-dev.mazecare.com/health` before `Category~Integration`. GitHub does not. That URL returns HTTP 404, so the old loop never saw HTTP 200 or 401. The GitHub job runs the tests after hk-dev succeeds, then hk-prod if they pass, unless the commit message contains `bypass-tests`. gateway-service already sets `integration_tests: true` and passes `MAILSLURP_API_KEY`. See [Optional integration tests after hk-dev](#optional-integration-tests-after-hk-dev).

Gateway integration tests are already allowed to run different collections in parallel (`xunit.runner.json` sets `parallelizeTestCollections` and `parallelizeAssembly`). The integration classes share `SharedTenantCollection`, so xUnit runs that collection one test class at a time. They talk to live hk-dev and MailSlurp through a shared fixture. This repository does not add a sharding matrix or extra in-process flags for that run. Changing that parallelism belongs in `GatewayService.Tests`.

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

Keep docker and deploy in the **same workflow run** so the deployed tag is that run's `github.run_number`. `image_tag` overrides the tag if you need a different one. The example above pushes `:latest` from the build, which is the default. `dotnet-service.yml` sets `push_latest: false` and promotes `:latest` only after unit tests pass.

Optional `build_args` is one `KEY=VALUE` per line, for Dockerfiles that still take `APP_NAME`.

## Repository access

In `mazecare/.github`, set Actions → General → Access to allow repositories in the `mazecare` organization. Private callers cannot use these workflows until that is set.

Add `gha-creds-*.json` to each service `.dockerignore` so a credential file cannot be copied into an image.

Every job sets `runs-on: larger-mazecare-ci-4-core-16gb`. That organization runner is Linux x64, 4 cores, 16 GB RAM, and 150 GB SSD, on the GitHub-owned Ubuntu Latest image (24.04). It is in the Default runner group, allows 50 concurrent jobs, and has no static public IP. The cluster API must be reachable from it. It replaces `ubuntu-latest`, which on a private repository is 2 vCPU, 8 GB RAM, and 14 GB SSD. No job stays on `ubuntu-latest`, `ubuntu-24.04`, `ubuntu-22.04`, or `ubuntu-26.04`. The larger runner is the same Ubuntu 24.04 Linux x64 family, so checkout, .NET, Node, Buildx, and kubectl do not need a standard label.

Larger runners are billed per minute. This repository does not change billing. When `integration_tests` is true, the unit-test job compiles Debug and uploads the output. Deploy compiles Debug only when the artifact cannot be reused.

Each workflow still accepts `runs_on` so a caller that already passes it keeps validating. The job `runs-on` is the label above, so that input does not select another machine. These workflows reference sibling actions with `$/`, which needs Actions runner 2.336.0 or newer. This GitHub-hosted runner provides that.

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
| `dotnet-ci.yml` | Restore, build, and `dotnet test` when `test_project` is set. Unit tests in different xUnit collections run in parallel. When `package_build` is true, uploads the Debug `bin`, `obj`, and NuGet output as an Actions artifact |
| `node-ci.yml` | `npm ci`, then `npx tsc` or `build_command` |
| `docker-build-push.yml` | Main only. Buildx with registry cache. Always pushes `:github.run_number`. Pushes `:latest` only when `push_latest` is true (the default) |
| `docker-promote-latest.yml` | Main only. Retags an existing run-number image as `:latest` |
| `deploy-gke.yml` | Main only. hk-dev, optional `Category~Integration` tests from the unit-test Debug artifact, or a Debug compile in this job if that artifact is missing, then hk-prod unless the commit message contains `bypass-prod`. `bypass-tests` skips the tests. Does not poll a health URL. Applies `k8s-gateway.yaml` for that cluster when the file exists. Refuses an `integration-build-*` tag as the service image |
| `dotnet-service.yml` | On `main`: unit tests and the image build run together. When `integration_tests` is true, unit tests compile Debug and upload that output for deploy. `:latest` is promoted after unit tests. Deploy uses the run-number tag and does not wait for a registry test archive. Forwards integration-test inputs and `MAILSLURP_API_KEY` |
| `node-service.yml` | CI, then docker and deploy on `main`. The docker job still pushes `:latest` |
