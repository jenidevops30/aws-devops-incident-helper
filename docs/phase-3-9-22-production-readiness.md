# Phase 3.9.22 — Production readiness and controlled rollout

## Status

Infrastructure definition is prepared in `infra/evidence-collector-production.yaml`.
This phase is not deployed and is not operationally complete. Production deployment
must remain blocked until the source log groups and the production correlation
Lambda configuration are explicitly confirmed.

## Isolation and controls

The production stack is separate from the non-production stack. It creates:
- A production-only Secrets Manager secret with a generated 64-character value.
- A dedicated collector execution role.
- A collector restricted to the exact log-group ARNs supplied at deployment.
- A SAM-managed immutable Lambda version and `production` alias.
- CloudWatch error and throttle alarms.
- A CloudWatch operations dashboard.

The template also grants the existing production correlation Lambda role read
access to the production secret. The correlation Lambda must be configured with
the resulting `EVIDENCE_ATTESTATION_SECRET_ARN` before it can verify production
evidence. Do not copy the non-production secret or its ARN into production.

## Required inputs (must be confirmed)

- AWS account and region (repository's documented region: `ap-south-1`).
- Exact production application log group names (one to five).
- Matching exact log group ARNs, each ending in `:*`.
- Production correlation Lambda function name and execution role name.
- Optional SNS topic ARN for alarm notifications.
- Production AWS budget / spend approval.
- GitHub Actions OIDC role with the required CloudFormation, SAM deployment,
  Lambda, IAM, Secrets Manager, CloudWatch and S3 permissions.

Do not infer the production source from a Lambda name. The existing
`/aws/lambda/aws-devops-incident-helper` group is only a candidate until the
application owner confirms that it contains the production application logs.

## Validation before deployment

From the repository root:

```bash
sam validate --lint --template-file infra/evidence-collector-production.yaml
sam build --template-file infra/evidence-collector-production.yaml
```

Review the generated CloudFormation change set. Confirm that it creates only
production resources and does not replace, modify, or delete non-production
resources. Verify that the approved log group names and ARNs match one-to-one.

## Controlled deployment sequence

1. Configure a GitHub Environment named `production` with required reviewers.
2. Configure a dedicated GitHub OIDC role for production deployment. Do not
   assume the existing Lambda package deployer has CloudFormation permissions.
3. Add a workflow that targets only the production environment and requires
   approval before any AWS deployment step.
4. Deploy the production stack with the confirmed parameters.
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
Do not claim automated rollback until the deployment workflow implements and
tests this sequence.

## Monitoring

The stack creates alarms for collector errors and throttles and a dashboard for
invocations, errors, throttles and duration. Before enabling traffic, confirm
that alarms are visible and, when an SNS topic is supplied, notifications reach
the intended operational channel. Add correlation Lambda alarms and dashboard
metrics when its production function identity is confirmed.

## Acceptance checklist

- [ ] Production source log groups explicitly approved.
- [ ] SAM template passes validation and build.
- [ ] Change set reviewed; non-production resources unaffected.
- [ ] Production stack deployed successfully.
- [ ] Production HMAC secret is distinct from non-production.
- [ ] Collector IAM policy permits only approved log groups and the production secret.
- [ ] Production correlation verifier reads the production secret.
- [ ] Collector and correlation production aliases point to verified versions.
- [ ] GitHub production environment approval gate is enforced.
- [ ] CloudWatch alarms and dashboard verified.
- [ ] Failed-deployment alias rollback tested.
- [ ] Valid evidence accepted; tampered evidence and unapproved groups rejected.
- [ ] Production traffic enabled only after all preceding checks pass.

Until every required acceptance item is evidenced, Phase 3.9.22 remains
production-readiness work rather than a completed production rollout.
