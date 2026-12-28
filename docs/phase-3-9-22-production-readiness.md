# Phase 3.9.22 — Production readiness and controlled rollout

## Status

The production source log group has been explicitly confirmed:
`/aws/lambda/aws-devops-incident-helper`.

The production collector and dedicated production verifier infrastructure are defined in
`infra/evidence-collector-production.yaml`. These resources are not deployed and
production evidence is not yet operationally accepted.

## Confirmed production inputs

- AWS account: `390151765180`.
- AWS Region: `ap-south-1`.
- Approved application log group: `/aws/lambda/aws-devops-incident-helper`.
- Approved log group ARN for FilterLogEvents:
  `arn:aws:logs:ap-south-1:390151765180:log-group:/aws/lambda/aws-devops-incident-helper:*`.
- Correlation Lambda function: `aws-devops-incident-helper`.
- Correlation Lambda execution role: `aws-devops-incident-helper-lambda-role`.

These values are confirmed for the source group and current correlation Lambda
identity. Before deployment, re-read the live function configuration and IAM
role to ensure they have not changed. Do not add other log groups without
explicit approval.

## Isolation and controls

### Phase 3.9.24 changes

- Removed the CloudWatch dashboard resource to avoid a recurring dashboard charge.
- Removed the policy attachment to `aws-devops-incident-helper-lambda-role`.
- The production collector retains its own execution role and exact log-group allowlist.
- Added a dedicated production verifier Lambda and execution role. The verifier role can read only the production attestation secret and invoke only the configured Bedrock model ARN.
- These are repository-template changes only. No AWS resources were created or modified by this phase.


The production stack is separate from the non-production stack. It creates:
- A production-only Secrets Manager secret with a generated 64-character value.
- A dedicated collector execution role.
- A collector restricted to the exact approved log-group ARN above.
- A SAM-managed immutable Lambda version and `production` alias.
- CloudWatch error and throttle alarms.
- No CloudWatch dashboard; this avoids the standard dashboard charge outside applicable free allowances.

The template deliberately does not grant the existing correlation Lambda role
access to the production secret. This avoids coupling production permissions to
the shared/non-production verifier role. A separate production verifier role and Lambda alias are now defined in the template. The collector now synchronously invokes the configured verifier production alias and returns its response. Invocation is restricted to that exact alias ARN; failures fail closed. End-to-end deployment tests remain prerequisites before production evidence can be accepted. Do not copy the non-production secret or its ARN into production.

## Remaining pre-deployment inputs

- Exact Bedrock model/inference-profile IAM ARN, supplied through the protected GitHub variable `PRODUCTION_BEDROCK_MODEL_ARN`.
- Optional SNS topic ARN for alarm notifications.
- Confirmation of production AWS budget / spend approval.
- Dedicated GitHub Actions OIDC role with required CloudFormation, SAM,
  Lambda, IAM, Secrets Manager, CloudWatch and S3 permissions. This role was
  not present during the last live IAM inspection.
- GitHub Environment named `production` configured with required reviewers.
  Its reviewer protection and variables must be verified in GitHub settings;
  repository API access did not expose those settings.

## Validation before deployment

From the repository root:

```bash
sam validate --lint --template-file infra/evidence-collector-production.yaml
sam build --template-file infra/evidence-collector-production.yaml
```

Review the generated CloudFormation change set. Confirm that it creates only
production resources and does not replace, modify, or delete non-production
resources. Verify that the approved log group name and ARN match exactly.

## Controlled deployment sequence

1. Configure a GitHub Environment named `production` with required reviewers.
2. Configure a dedicated GitHub OIDC role for production deployment. Do not
   assume the existing Lambda package deployer has CloudFormation permissions.
3. Use `.github/workflows/deploy-production-evidence.yml`. It now separates
   change-set creation from execution, supports CREATE and UPDATE change sets,
   and validates the explicitly supplied change-set identity and status. The
   GitHub `production` environment must still be configured with required
   reviewers and verified before dispatch.
4. Deploy the production stack using the confirmed parameters above.
5. Read the output `ProductionAttestationSecretArn`; never retrieve or print
   the secret value.
6. Verify the dedicated production verifier role can read only the production secret and invoke only the configured Bedrock model ARN.
7. Verify the production verifier alias and environment configuration.
8. Define and test an IAM-authorized caller/routing path from collected signed evidence to the verifier. Keep application traffic disabled while testing.
9. Verify valid signed evidence is accepted, modified evidence is rejected,
   modified timestamps are rejected, and unapproved log groups are rejected.
10. Enable the production caller only after all smoke tests and alarms pass.

## Rollback

- Record the current production alias version before deployment.
- On a failed smoke test, disable the production caller / integration first.
- Move the collector and correlation `production` aliases back to their
  previously recorded versions.
- Restore the previous correlation Lambda configuration if it was changed.
- Preserve the production secret during rollback; do not rotate or delete it
  as an automatic rollback side effect.
- Verify the previous version with a read-only smoke test and record evidence.

A CloudFormation rollback alone does not restore a Lambda alias that was moved
outside the stack. Alias rollback must be an explicit, tested deployment step.
The current workflow does not implement an automated alias rollback. Do not
claim automated rollback until a tested rollback procedure is implemented.

## Monitoring

The stack creates six CloudWatch alarms in `ap-south-1`, each with both
`AlarmActions` and `OKActions` wired to `AlarmNotificationTopicArn` when
supplied (no CloudWatch dashboard is created to avoid recurring dashboard charges):
- `CollectorErrorsAlarm` (`Errors >= 1`, 2/2 periods of 60s on `production` alias)
- `CollectorThrottlesAlarm` (`Throttles >= 1`, 2 periods of 60s)
- `CollectorDurationAlarm` (`Duration Maximum >= 20000 ms`, 2/3 periods of 60s)
- `VerifierErrorsAlarm` (`Errors >= 1`, 2/2 periods of 60s on `production` alias)
- `VerifierThrottlesAlarm` (`Throttles >= 1`, 2 periods of 60s)
- `VerifierDurationAlarm` (`Duration Maximum >= 20000 ms`, 2/3 periods of 60s)

### Production API authentication and authorization (`backend/lambda_function.py`)

Configure `API_AUTH_MODE` on any API-facing Lambda deployment:
- `iam`: requires API Gateway `AWS_IAM` identity (`userArn` on REST v1 or HTTP v2), optionally restricted via `ALLOWED_IAM_PRINCIPALS`.
- `api_key`: requires `x-api-key` matching Secrets Manager `API_AUTH_SECRET_ARN` via constant-time comparison (fails closed `503` if secret is missing/unavailable).
- `jwt`: requires API Gateway HTTP API JWT claims (`sub`), optionally restricted via `ALLOWED_AUTH_SCOPES` and `ALLOWED_AUTH_GROUPS`.
- `none`: only for local tests or private IAM-invoked Lambdas (such as `ProductionEvidenceVerifier`, which has no public API Gateway or Function URL and is invoked only by `ProductionEvidenceCollector`).
- Unknown `API_AUTH_MODE` values fail closed with `503`.
- Set `ALLOWED_CORS_ORIGINS` (comma-separated exact origins) in production so untrusted browser origins do not receive `Access-Control-Allow-Origin`.

### Controlled alert delivery and recovery verification (`ap-south-1`)

After stack deployment with `AlarmNotificationTopicArn` configured:

```bash
# 1. Trigger ALARM state notification
aws cloudwatch set-alarm-state --region ap-south-1 \
  --alarm-name "<CollectorErrorsAlarmName>" \
  --state-value ALARM \
  --state-reason "Controlled Phase 3.9.19 alert delivery test"

# 2. Confirm SNS alert reached the operational channel, then verify recovery (OKActions)
aws cloudwatch set-alarm-state --region ap-south-1 \
  --alarm-name "<CollectorErrorsAlarmName>" \
  --state-value OK \
  --state-reason "Controlled Phase 3.9.19 recovery verification"
```

Before enabling traffic, confirm that alarms are visible, both alert and recovery
notifications reach the intended operational channel, and the alias rollback
target version is recorded.

## Acceptance checklist

- [x] Production source log group explicitly approved.
- [x] Production correlation Lambda name and current role identified.
- [x] CloudFormation lint, SAM validation/build, backend unit tests, and
  Lambda package verification passed in Backend Tests run #80
  (commit `65726aee55498b034f291e6d71d33886623a4736`).
- [ ] Change set reviewed; non-production resources unaffected.
- [ ] Production stack deployed successfully. Live CloudFormation inspection
  confirms the production stack does not yet exist.
- [ ] Production HMAC secret is distinct from non-production.
- [ ] Collector IAM policy permits only the approved log group and production secret.
- [x] Dedicated production verifier Lambda and isolated execution role defined in the template.
- [x] Collector-to-verifier synchronous routing is implemented using the exact production alias ARN.
- [x] Collector role has `lambda:InvokeFunction` permission only on the verifier production alias.
- [x] Routing tests cover payload forwarding, verifier errors and malformed responses.
- [ ] Production verifier accepts valid signed evidence and rejects tampered/stale/future evidence through integration tests.
- [ ] Production verifier Bedrock access is validated against the exact approved model ARN.
- [ ] Collector and correlation production aliases point to verified versions.
  The existing shared correlation function remains unchanged; the new production verifier alias is defined in the template but is not deployed.
- [ ] Dedicated production OIDC role exists and is least-privilege. Live IAM
  inspection confirms `aws-devops-incident-helper-production-deployer` is absent.
- [ ] GitHub production environment approval gate is configured and verified.
- [ ] CloudWatch alarms verified; no dashboard resource is created.
- [ ] Failed-deployment alias rollback tested.
- [ ] Valid evidence accepted; tampered evidence and unapproved groups rejected.
- [ ] Production traffic enabled only after all preceding checks pass.

Until every required acceptance item is evidenced, production remains
production-readiness work rather than a completed production rollout.
