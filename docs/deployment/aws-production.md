# ProvenanceKit AWS production

ProvenanceKit production runs in `eu-west-1` on Amazon ECS Express Mode. The
service uses two warm tasks across multiple Availability Zones, scales on CPU,
and is fronted by the managed Express load balancer and TLS endpoint. Images are
immutable, scanned on push in ECR, and retained for rollback.

The internet-facing Express ingress uses custom public subnets. Task ingress is
restricted to the managed load balancer/VPC security path; PostgreSQL remains in
separate private subnets and only accepts connections from the task/build SG.

Runtime secrets live in AWS Secrets Manager and are injected by individual JSON
key. GitHub Actions obtains short-lived AWS credentials through OIDC; no AWS
access keys are stored in GitHub. CodeBuild runs tests/builds, applies ordered
PostgreSQL migrations before deploy, creates an immutable image, deploys via
CloudFormation, and performs authenticated persistence smoke tests.

Production refuses to start when PostgreSQL or object storage is absent. The
default AWS deployment uses private, encrypted, Multi-AZ RDS PostgreSQL with
35-day point-in-time recovery and a private, encrypted, versioned S3 bucket.
On-chain anchoring remains an explicit request-level option; normal ingestion is
off-chain and does not incur a transaction.

Two tasks are the safe live baseline under the account's current Fargate vCPU
quota. A quota increase to 24 vCPUs has been requested; set `MIN_TASKS=3` in
CodeBuild after approval to restore the preferred three-AZ baseline without a
template change.

## Bootstrap

```bash
aws cloudformation deploy \
  --stack-name provenancekit-api-bootstrap \
  --template-file infra/aws/bootstrap.yml \
  --capabilities CAPABILITY_NAMED_IAM \
  --region eu-west-1
```

Import the existing production configuration without printing values:

```bash
AWS_REGION=eu-west-1 infra/aws/import-runtime-secrets.sh \
  apps/provenancekit-api/.env provenancekit/api/production
```

Set the `Production` GitHub environment variables from the bootstrap outputs:

- `AWS_DEPLOY_ROLE_ARN`
- `AWS_REGION`
- `AWS_SOURCE_BUCKET`
- `AWS_CODEBUILD_PROJECT`

## Cutover and rollback

1. Deploy and verify the AWS service endpoint directly.
2. Lower `api.provenancekit.com` DNS TTL, then replace its old Google CNAME with
   the approved AWS custom-domain target.
3. Verify health, authentication, batch persistence, media/IPFS retrieval,
   attribution reads, and Agent Commons staging export.
4. Keep the old GCP mapping untouched during the observation window. The old
   Cloud Run service is already absent, so rollback uses the previous immutable
   ECR image or CloudFormation service revision—not GCP.

The former Supabase project and GCP Cloud Run service were already unavailable,
so there was no reachable production dataset to copy. The Pinata and Supabase
adapters remain supported plugins, while the production defaults are AWS-native.

## On-demand build network access

The production API uses public subnets with its existing security group. Only
CodeBuild needs the private build subnets' NAT gateway. When
`EnableBuildNatGateway=false` on the bootstrap stack, an operator can run a
deployment with the existing CodeBuild project via an authenticated AWS CLI:

```sh
python3 infra/aws/deploy-on-demand.py --source-version "$SOURCE_VERSION"
```

Use the S3 VersionId from the uploaded source ZIP. Run deployments one at a
time. The command enables the build gateway, waits for CloudFormation, starts
and watches the build, and switches the gateway off after the build ends.
`--check` verifies registry and database connectivity without building or
deploying the API. The production API and database stay available during either
operation.

For a direct CodeBuild invocation or GitHub workflow run, enable the parameter
and wait for the stack update before starting the build. If a build's status
cannot be verified after an interrupted command, check it in CodeBuild before
returning the parameter to `false`. Leave the parameter on if routine delivery
requires continuous build access.
