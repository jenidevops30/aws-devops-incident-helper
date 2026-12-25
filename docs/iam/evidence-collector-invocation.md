# Invocation authorization contract

The collector is a Lambda function with no Function URL and no public API route.
Invoke it only through an AWS IAM-authorized principal or an API Gateway route
configured with the AWS_IAM authorization type. Grant lambda:InvokeFunction to
the exact caller principal and exact collector function ARN; do not use a
wildcard principal or a public resource policy.

The collector handler does not treat an event field, API key, header, or caller
identity string as authentication. AWS Lambda invocation authorization is the
security boundary and must be configured outside this repository. If API
Gateway is used, require SigV4-signed requests and restrict execute-api:Invoke
to the exact method, stage, and route. Keep the correlation endpoint private
to trusted server-side callers as well; never send the HMAC secret to a browser.

The execution role is separate from the caller. It receives only
logs:FilterLogEvents for the configured log-group ARNs and
secretsmanager:GetSecretValue for the one signing secret ARN. Do not grant
logs:FilterLogEvents on Resource "*". If the secret uses a customer-managed
KMS key, add kms:Decrypt scoped to that key and only when required by its key
policy. The function must not have permission to update or rotate the secret.
