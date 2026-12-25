# Phase 3.9.16 — Secure deployment and end-to-end integration

## Objective

Deploy the Phase 3.9.15 CloudWatch evidence producer into a non-production
environment and prove that evidence collected from AWS is accepted by the
correlation verifier only when its content and timestamp are authenticated.

## Important integration correction

The original Phase 3.9.15 producer response omitted the required `incident`
field consumed by `generate_incident_correlation`. Phase 3.9.16 adds a required,
bounded incident context field. It is contextual input and is not treated as
source evidence; only the CloudWatch `logs` text is HMAC-attested.

The producer and verifier now both read the same HMAC secret from Secrets
Manager using `EVIDENCE_ATTESTATION_SECRET_ARN`. The verifier no longer relies
on a plaintext secret value in Lambda environment variables. Both execution
roles need narrowly scoped `secretsmanager:GetSecretValue` access to that
exact secret ARN.

## Infrastructure

`infra/evidence-collector.yaml` is an AWS SAM/CloudFormation template. It
creates:
- One Python 3.11 Lambda collector (ARM64, 256 MB, 30-second timeout).
- One dedicated execution role with `logs:FilterLogEvents` scoped to supplied
  log-group ARNs, `secretsmanager:GetSecretValue` scoped to one secret, and
  write access only to its own execution log group.
- One CloudWatch log group with 14-day retention.
- One narrowly scoped inline policy attached to the existing correlation
  Lambda execution role, granting read access to the same secret.

It does not create an API Gateway route, Lambda Function URL, public resource
policy, or invoke permission. The caller must receive `lambda:InvokeFunction`
on the exact collector function ARN separately. This avoids an accidentally
public collection endpoint.

## Required parameters

- `AllowedLogGroupNames`: one to five exact log group names.
- `AllowedLogGroupArns`: matching log-group ARNs with the `:*` suffix.
- `EvidenceAttestationSecretArn`: existing Secrets Manager secret ARN in the
  selected project Region.
- `CorrelationVerifierRoleName`: exact execution role name of the currently
  deployed correlation Lambda.

The names and ARN list must match exactly. Do not use wildcard log-group ARNs
or a wildcard secret ARN. The secret's SecretString must be a random value of
at least 32 characters. If a customer-managed KMS key is used, verify its key
policy permits the required decrypt operation before deployment.

## Pre-deployment checks

1. Confirm the selected Region in AWS Settings > View all projects > Overview >
   Additional Info > Region. The repository's documented region is
   `ap-south-1`, but the deployment must use the actual selected Region.
2. Confirm the project spend limit and current billing status in AWS Settings.
3. Identify the non-production log group and correlation Lambda execution role.
4. Confirm the existing verifier Lambda is deployed with
   `EVIDENCE_ATTESTATION_SECRET_ARN` and this branch's updated handler code.
5. Confirm the secret already exists and is not used by unrelated workloads.
6. Review the CloudFormation change set before executing it.

## Deployment command (manual approval required)

From the repository root, after all parameters are confirmed:

```bash
sam validate --lint --template-file infra/evidence-collector.yaml
sam build --template-file infra/evidence-collector.yaml
sam deploy --template-file .aws-sam/build/template.yaml \
  --stack-name aws-devops-incident-helper-evidence-nonprod \
  --region <CONFIRMED_SELECTED_REGION> \
  --capabilities CAPABILITY_IAM \
  --parameter-overrides \
    AllowedLogGroupNames=/aws/lambda/<NONPROD_FUNCTION> \
    AllowedLogGroupArns=arn:aws:logs:<REGION>:<PROJECT_ID>:log-group:/aws/lambda/<NONPROD_FUNCTION>:* \
    EvidenceAttestationSecretArn=<SECRET_ARN> \
    CorrelationVerifierRoleName=<CORRELATION_LAMBDA_ROLE_NAME> \
  --no-fail-on-empty-changeset
```

Do not paste secret values into the command. Only the secret ARN is supplied.
Review the generated change set before deployment. This phase does not run the
deployment command automatically.

## End-to-end verification

1. Invoke the collector directly using an IAM-authorized caller and a short
   time window against a non-production log group.
2. Confirm the response contains `incident`, `logs`, and
   `evidence_attestations.logs`, with no secret material.
3. Forward the returned JSON server-to-server to the correlation Lambda/API.
4. Confirm a finding directly supported by the signed log line is classified
   CONFIRMED.
5. Modify one character in `logs` and confirm the verifier refuses to confirm.
6. Modify the attestation timestamp and confirm the verifier refuses to confirm.
7. Invoke with a disallowed log group and confirm the collector rejects it.
8. Confirm CloudTrail records show only the expected read-only CloudWatch and
   Secrets Manager operations, and no writes/remediation.
9. Confirm neither the secret nor raw evidence is present in application logs.

## Rollback and cleanup

Rollback the stack only after reviewing its change set and dependencies. The
stack owns the collector function, its execution role, and its log group. It
also attaches a policy to the existing correlation role; stack deletion removes
that policy. It does not delete the pre-existing signing secret or the existing
correlation Lambda. Decide whether to keep or remove the successfully created
collector resources after the non-production test; do not delete shared
resources.

## Acceptance criteria

- [ ] SAM template validates and CI passes.
- [ ] Non-production collector is deployed in the confirmed selected Region.
- [ ] IAM invocation is restricted to the intended caller.
- [ ] Collector reads only the allow-listed log group.
- [ ] Producer and verifier retrieve the same secret from Secrets Manager.
- [ ] Valid producer evidence is accepted by correlation.
- [ ] Tampered text and timestamp are rejected.
- [ ] Secret and evidence are absent from logs and frontend traffic.
- [ ] CloudTrail and Lambda logs confirm read-only operation.
- [ ] Deployment evidence and rollback procedure are documented.

The repository implementation can be completed before deployment. The phase
must not be marked operationally complete until the live non-production
acceptance criteria are verified.
