# Trusted AWS evidence ingestion (Phase 3.9.15)

## Scope

This phase adds a CloudWatch Logs-only evidence producer. It is a read-only
Lambda handler that retrieves events from explicitly allow-listed log groups,
creates a server-side UTC observation timestamp, retrieves the HMAC key from
AWS Secrets Manager, and signs the exact text sent to the correlation endpoint.
It does not deploy resources, create an API, or change production configuration.

## Runtime configuration

Set these Lambda environment variables through a secure deployment pipeline:

- `EVIDENCE_LOG_GROUP_ALLOWLIST`: comma-separated exact log-group names, maximum five.
- `EVIDENCE_ATTESTATION_SECRET_ARN`: ARN of a Secrets Manager secret whose
  SecretString is a random value of 32–4096 characters.
- `AWS_REGION`: selected project Region; defaults to the Lambda-provided Region.

Do not place the secret value in an environment variable, source file, frontend,
request, or deployment log. The function reads it at invocation time from
Secrets Manager. A missing, malformed, or inaccessible secret fails closed.

## Invocation contract

Invoke the Lambda only with AWS IAM authorization. There is no public Function
URL. An optional API Gateway front door must use AWS_IAM authorization and
SigV4. The caller sends:

```json
{
  "log_group_names": ["/aws/lambda/incident-api"],
  "start_time_ms": 1798185000000,
  "end_time_ms": 1798185600000,
  "max_events": 250
}
```

The requested groups must be an exact subset of the configured allow-list.
The window must be positive, no longer than six hours, no more than seven days
old, and not materially in the future. The maximum event count is 500 and the
combined source text is capped at 12,000 characters. Empty results are rejected.

## Correlation integration

The collector returns the existing Phase 3.9.14 correlation request shape:

```json
{
  "action": "generate_incident_correlation",
  "logs": "exact CloudWatch event message text",
  "evidence_attestations": {
    "logs": {
      "observed_at": "server-generated UTC ISO-8601 timestamp",
      "signature": "64-character HMAC-SHA256 hex"
    }
  }
}
```

Forward this JSON server-to-server to the correlation Lambda/API. The collector
signs the exact UTF-8 source text and observation timestamp using the canonical
payload documented in `evidence-confidence.md`. Any text or timestamp change
invalidates the signature. The correlation handler verifies it using the same
secret and continues to fail closed for invalid attestations.

## IAM

See `docs/iam/evidence-collector-policy.json` for a least-privilege execution
policy template. Replace placeholders with the exact selected-Region account
and resource ARNs. The policy grants only `logs:FilterLogEvents` on the
allow-listed log groups and `secretsmanager:GetSecretValue` on one secret.
Invocation permission is a separate caller-side permission and must target the
exact function ARN. Do not make the Lambda public.

If a customer-managed KMS key encrypts the secret, add narrowly scoped
`kms:Decrypt` only if required by the key policy. Secret rotation must be
coordinated with the correlation verifier; this phase does not implement
rotation or dual-key overlap.

## Failure behavior and privacy

- Invalid request, disallowed group, oversized time window, or invalid limits:
  HTTP-style 400 response.
- No events: reject rather than issue an attestation for empty evidence.
- Secret unavailable or too short: fail closed.
- AWS service failure: generic 502 response; no raw AWS response, source text,
  signature, or secret is logged.
- Responses use `Cache-Control: no-store`.
- The collector is read-only and never performs remediation.

## Tests and limitations

Run:

```bash
cd backend
python -m unittest discover -s . -p "test_*.py" -v
```

Unit tests mock CloudWatch Logs and Secrets Manager, then verify the produced
attestation with the same verifier used by the correlation service. They cover
tampering, wrong keys, disallowed groups, invalid windows, event limits,
missing secrets, empty results, and non-disclosure of secret/error contents.

This proves the producer's contract and local behavior, not live AWS access.
Before production use, deploy through the approved infrastructure pipeline,
attach the scoped execution policy, configure the exact allow-list and secret,
and test against a non-production log group. No deployment is performed by
this phase's repository changes.
