# Phase 3.9.22 — Production readiness and controlled rollout

## Status

The production source log group has been explicitly confirmed:
`/aws/lambda/aws-devops-incident-helper`.

The production collector infrastructure is defined in
`infra/evidence-collector-production.yaml`. This phase is not deployed and
is not operationally complete. The existing correlation Lambda must be
validated and configured to use the production secret before production
evidence can be accepted.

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
- Production verifier access is intentionally not granted yet; a dedicated production verifier role/function and its scoped secret policy remain a deployment prerequisite.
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
the shared/non-production verifier role. A separate production verifier role
and execution path must be provisioned and tested before production evidence
can be accepted. Do not copy the non-production secret or its ARN into production.

## Remaining pre-deployment inputs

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
6. Configure the production correlation Lambda with that secret ARN and grant
   only `secretsmanager:GetSecretValue` on that exact ARN.
7. Publish the correlation Lambda version and move its `production` alias only
   after its package and configuration are verified.
8. Invoke the collector alias from an IAM-authorized caller. Keep application
   traffic disabled while testing.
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

The stack creates alarms for collector errors and throttles. No dashboard is
created. Before enabling traffic, confirm that alarms are visible and, when an
SNS topic is supplied, notifications reach the intended operational channel.
Correlation Lambda alarms should be added after verifying its dedicated
production verifier alias and deployment configuration.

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
- [ ] Production correlation verifier reads the production secret.
- [ ] Collector and correlation production aliases point to verified versions.
  Live inspection confirms the correlation function currently has no aliases.
- [ ] Dedicated production OIDC role exists and is least-privilege. Live IAM
  inspection confirms `aws-devops-incident-helper-production-deployer` is absent.
- [ ] GitHub production environment approval gate is configured and verified.
- [ ] CloudWatch alarms verified; no dashboard resource is created.
- [ ] Failed-deployment alias rollback tested.
- [ ] Valid evidence accepted; tampered evidence and unapproved groups rejected.
- [ ] Production traffic enabled only after all preceding checks pass.

Until every required acceptance item is evidenced, Phase 3.9.22 remains
production-readiness work rather than a completed production rollout.
