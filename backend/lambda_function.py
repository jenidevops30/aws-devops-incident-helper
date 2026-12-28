import hmac
import json
import os
import shlex
import boto3
from evidence_confidence import classify_correlation_findings, verify_evidence_attestations

class ModelResponseError(Exception):
    pass


REGION = os.environ.get('AWS_REGION', 'ap-south-1')
MODEL_ID = os.environ.get('BEDROCK_MODEL_ID', 'apac.amazon.nova-lite-v1:0')
bedrock = boto3.client('bedrock-runtime', region_name=REGION)
secretsmanager = boto3.client('secretsmanager', region_name=REGION)


def load_evidence_attestation_secret():
    """Load the shared signing key from Secrets Manager, never from a caller or frontend."""
    secret_arn = os.environ.get("EVIDENCE_ATTESTATION_SECRET_ARN", "").strip()
    if not secret_arn:
        return ""
    result = secretsmanager.get_secret_value(SecretId=secret_arn)
    secret = result.get("SecretString", "")
    return secret if isinstance(secret, str) and len(secret) >= 32 else ""


SUPPORTED_AUTH_MODES = {"none", "iam", "api_key", "jwt"}


def load_api_auth_secret():
    """Load the production API key from Secrets Manager, never from caller input."""
    secret_arn = os.environ.get("API_AUTH_SECRET_ARN", "").strip()
    if not secret_arn:
        return ""
    result = secretsmanager.get_secret_value(SecretId=secret_arn)
    secret = result.get("SecretString", "")
    return secret if isinstance(secret, str) and len(secret) >= 32 else ""


def _get_header_ci(event, header_name):
    if not isinstance(event, dict):
        return ""
    headers = event.get("headers")
    if not isinstance(headers, dict):
        return ""
    target = header_name.lower()
    for key, value in headers.items():
        if isinstance(key, str) and key.lower() == target and isinstance(value, str):
            return value.strip()
    return ""


def _parse_csv_env(name):
    raw = os.environ.get(name, "")
    return {item.strip() for item in raw.split(",") if item.strip()}


def _parse_claim_values(raw):
    if isinstance(raw, str):
        return {item.strip() for item in raw.replace(",", " ").split() if item.strip()}
    if isinstance(raw, list):
        return {item.strip() for item in raw if isinstance(item, str) and item.strip()}
    return set()


def _resolve_cors_origin(event=None):
    allowed = _parse_csv_env("ALLOWED_CORS_ORIGINS")
    if not allowed:
        return "*"
    origin = _get_header_ci(event, "origin")
    return origin if origin in allowed else None


def authorize_request(event):
    """Enforce production API authentication and authorization when configured.

    Returns None when authorized, or (status_code, error_message) when denied.
    Unknown API_AUTH_MODE values fail closed with 503.
    """
    mode = os.environ.get("API_AUTH_MODE", "none").strip().lower() or "none"
    if mode == "none":
        return None
    if mode not in SUPPORTED_AUTH_MODES:
        print(json.dumps({"event": "api_auth_misconfigured", "mode": "unsupported"}))
        return 503, "API authentication is misconfigured."

    ctx = event.get("requestContext") if isinstance(event, dict) else None
    ctx = ctx if isinstance(ctx, dict) else {}

    if mode == "iam":
        identity = ctx.get("identity") if isinstance(ctx.get("identity"), dict) else {}
        auth_iam = (
            ctx.get("authorizer", {}).get("iam")
            if isinstance(ctx.get("authorizer"), dict)
            and isinstance(ctx["authorizer"].get("iam"), dict)
            else {}
        )
        principal = identity.get("userArn") or auth_iam.get("userArn") or ""
        if not isinstance(principal, str) or not principal.strip():
            print(json.dumps({"event": "api_auth_denied", "mode": "iam", "reason": "missing_identity"}))
            return 401, "Authentication required."
        principal = principal.strip()
        allowed_principals = _parse_csv_env("ALLOWED_IAM_PRINCIPALS")
        if allowed_principals and principal not in allowed_principals:
            print(json.dumps({"event": "api_auth_denied", "mode": "iam", "reason": "principal_not_allowed"}))
            return 403, "Caller is not authorized to invoke this API."
        return None

    if mode == "api_key":
        try:
            expected_key = load_api_auth_secret()
        except Exception as exc:
            print(json.dumps({"event": "api_auth_secret_error", "error_type": type(exc).__name__}))
            return 503, "API authentication is temporarily unavailable."
        if not expected_key:
            print(json.dumps({"event": "api_auth_misconfigured", "mode": "api_key", "reason": "missing_secret"}))
            return 503, "API authentication is not configured."
        supplied_key = _get_header_ci(event, "x-api-key")
        if not supplied_key or not hmac.compare_digest(supplied_key, expected_key):
            print(json.dumps({"event": "api_auth_denied", "mode": "api_key", "reason": "invalid_key"}))
            return 401, "Authentication required."
        return None

    # mode == "jwt"
    jwt_claims = (
        ctx.get("authorizer", {}).get("jwt", {}).get("claims")
        if isinstance(ctx.get("authorizer"), dict)
        and isinstance(ctx["authorizer"].get("jwt"), dict)
        else None
    )
    if not isinstance(jwt_claims, dict) or not str(jwt_claims.get("sub", "")).strip():
        print(json.dumps({"event": "api_auth_denied", "mode": "jwt", "reason": "missing_claims"}))
        return 401, "Authentication required."
    required_scopes = _parse_csv_env("ALLOWED_AUTH_SCOPES")
    if required_scopes:
        caller_scopes = _parse_claim_values(jwt_claims.get("scope")) | _parse_claim_values(jwt_claims.get("scp"))
        if not (caller_scopes & required_scopes):
            print(json.dumps({"event": "api_auth_denied", "mode": "jwt", "reason": "insufficient_scope"}))
            return 403, "Caller lacks required scope."
    required_groups = _parse_csv_env("ALLOWED_AUTH_GROUPS")
    if required_groups:
        caller_groups = _parse_claim_values(jwt_claims.get("cognito:groups")) | _parse_claim_values(jwt_claims.get("groups"))
        if not (caller_groups & required_groups):
            print(json.dumps({"event": "api_auth_denied", "mode": "jwt", "reason": "group_not_allowed"}))
            return 403, "Caller is not in an authorized group."
    return None

DESTRUCTIVE_COMMAND_KEYWORDS = [
    'terminate-', 'delete-', ' rm ', ' rm\t', ' rb ', 'drop-', 'purge-', 'destroy-',
    'modify-', 'update-', 'create-', 'put-', 'stop-', 'reboot-', 'deregister-',
    'disassociate-', 'detach-', 'revoke-', 'authorize-security-group-ingress',
    'authorize-security-group-egress'
]
RUNBOOK_SERVICES = {'EC2', 'Lambda', 'API Gateway', 'S3', 'IAM', 'RDS', 'CloudWatch', 'VPC', 'CloudFormation', 'ECS', 'EKS', 'ALB', 'Other'}
RUNBOOK_SEVERITIES = {'Unknown', 'Low', 'Medium', 'High', 'Critical'}


def build_prompt(incident):
    return f'''You are an AWS DevOps troubleshooting assistant.
Analyze the incident provided by the user. Return ONLY valid JSON with exactly these fields:
{{"severity":"LOW|MEDIUM|HIGH|CRITICAL","summary":"Short explanation","likely_causes":["cause 1"],"recommended_checks":["check 1"],"troubleshooting_steps":["step 1"],"remediation":["remediation 1"],"aws_commands":["read-only command 1"]}}
Rules:
- Never claim AWS account access; do not claim CloudWatch inspection unless logs were supplied; do not invent resources.
- Keep diagnostic commands strictly read-only. Separate diagnostic checks from remediation recommendations.
- Remediation is advisory only and always requires explicit operator review and approval; never imply that changes were executed.
- For aws_commands, emit only complete AWS CLI commands that use an exact service/operation pair and only the documented long options listed below. Do not use aliases, shorthand flags, shell syntax, pipes, redirects, command chaining, positional arguments, or unlisted options.
- Allowed service/operation pairs and allowed options:
{chr(10).join(f"  * aws {service} {operation}: {', '.join(sorted(flags))}" for (service, operation), flags in READ_ONLY_OPERATIONS.items())}
- Do not include a command if its required resource identifier is not supplied. Do not invent IDs, names, ARNs, bucket names, or log groups. An empty aws_commands array is valid and preferred over a guessed or unsupported command.
- Each aws_commands item must be a single command string beginning with 'aws'. Do not include markdown fences or explanatory text inside the command string.
- Examples of valid commands:
  * aws ec2 describe-instances --region ap-south-1
  * aws lambda get-function-configuration --function-name aws-devops-incident-helper --region ap-south-1
  * aws logs describe-log-streams --log-group-name /aws/lambda/aws-devops-incident-helper --order-by LastEventTime --descending --region ap-south-1
- Examples of invalid commands: aws ec2 describe-instances --output-file result.txt; aws ec2 stop-instances --instance-ids i-123; aws ec2 describe-instances | jq .
Incident:\n{incident}'''


def build_log_prompt(logs):
    return f'''You are an AWS DevOps troubleshooting specialist and CloudWatch log analysis expert.
Analyze ONLY the user-provided logs. Never claim access to AWS systems. Quote evidence verbatim.
Return ONLY valid JSON with fields severity, summary, error_pattern, evidence, likely_causes, recommended_checks, troubleshooting_steps, remediation, aws_commands, prevention.
User-Provided Logs:\n{logs}'''


def build_cli_prompt(service, incident, resource_name, region):
    resource_instruction = (f"Use this exact resource identifier: {resource_name.strip()}." if resource_name and resource_name.strip() else 'Use uppercase placeholders such as INSTANCE_ID, FUNCTION_NAME, BUCKET_NAME or API_ID. Do not invent identifiers.')
    return f'''You are an expert AWS CLI diagnostic specialist.
Generate safe, READ-ONLY commands for this incident.
Service: {service}\nIncident: {incident}\nRegion: {region}\n{resource_instruction}
Never generate delete, terminate, rm, modify, update, create, put, reboot, stop, or other state-changing commands.
Return ONLY valid JSON: {{"service":"{service}","summary":"...","commands":[{{"command":"aws ...","description":"...","purpose":"...","risk":"READ_ONLY"}}],"safety_note":"Review commands before execution."}}'''


def build_runbook_prompt(title, service, severity, description, existing_analysis, diagnostic_commands, logs, troubleshooting_notes):
    return f'''You are an AWS DevOps incident-response runbook writer.
Create a practical, review-first operational runbook from ONLY the information supplied below.
Do not claim AWS account access. Do not invent resources, ARNs, account IDs, IPs, secrets, deployment IDs, or confirmed impact.
Separate known evidence from possible causes. Diagnostic commands must be READ-ONLY. Never include delete, terminate, stop, reboot, modify, update, create, put, or security-group mutation commands.
Return ONLY valid JSON with exactly this schema:
{{
  "runbook_title":"...","incident_overview":"...","severity":"Unknown|Low|Medium|High|Critical","impact":"...",
  "symptoms":["..."],"initial_triage":["..."],"evidence_to_collect":["..."],
  "diagnostic_commands":[{{"command":"aws ...","description":"...","purpose":"...","risk":"READ_ONLY"}}],
  "likely_root_causes":["..."],"troubleshooting_procedure":["..."],"remediation":["..."],
  "verification":["..."],"rollback_considerations":["..."],"prevention":["..."],"post_incident_checklist":["..."]
}}
Title: {title}\nAWS Service: {service}\nSeverity: {severity}\nIncident Description: {description}\nExisting Incident Analysis: {existing_analysis}\nDiagnostic Commands: {diagnostic_commands}\nLogs / Evidence: {logs}\nTroubleshooting Notes: {troubleshooting_notes}
If information is missing, say what should be checked instead of inventing facts.'''


def build_report_prompt(title, service, severity, description, analysis, logs, commands, troubleshooting, remediation, verification, runbook, timestamp):
    return f'''You are a senior AWS DevOps incident-response report writer.
Create a professional incident report using ONLY the operator-supplied information below.
Never claim access to AWS accounts or systems. Never invent account IDs, ARNs, resource names, timestamps, metrics, logs, impact, or confirmed root causes.
Clearly distinguish observed evidence from AI recommendations. A root cause is CONFIRMED only when the supplied evidence supports it; otherwise put it under probable or unknown.
Diagnostic commands must be READ-ONLY. Never include destructive or state-changing commands. Never include credentials, secrets, access keys, or tokens.
For missing information, use exactly "Information not provided." rather than guessing.
Return ONLY valid JSON with exactly this schema:
{{
  "incident_overview": {{"title":"...","service":"...","severity":"Unknown|Low|Medium|High|Critical","timestamp":"...","status":"..."}},
  "executive_summary":"...","impact":["..."],"symptoms":["..."],"evidence":["..."],
  "root_cause": {{"confirmed":["..."],"probable":["..."],"unknown":["..."]}},
  "troubleshooting":["..."],
  "diagnostic_commands":[{{"command":"aws ...","description":"...","purpose":"...","risk":"READ_ONLY"}}],
  "remediation": {{"immediate":["..."],"long_term":["..."]}},"verification":["..."],"rollback":["..."],"prevention":["..."],
  "post_incident_checklist":["Incident resolved","Root cause confirmed","Monitoring verified","Alerts verified","Logs reviewed","Documentation updated","Runbook updated","Preventive action identified"]
}}
Incident Title: {title}\nAWS Service: {service}\nSeverity: {severity}\nDate/Time supplied by operator: {timestamp}\nIncident Description: {description}\nIncident Analysis: {analysis}\nLogs / Evidence: {logs}\nDiagnostic Commands: {commands}\nTroubleshooting Steps: {troubleshooting}\nRemediation: {remediation}\nVerification Results: {verification}\nRunbook: {runbook}\n'''


def build_correlation_prompt(incident, logs, diagnostics, cli, previous, runbook):
    return f'''You are an evidence-aware AWS DevOps incident correlation specialist.
Correlate ONLY the operator-supplied evidence below. Connect related symptoms, log patterns, diagnostics, CLI output, previous incidents, and runbook context without pretending to have AWS access.
Never invent AWS account IDs, ARNs, resource names, metrics, timestamps, log lines, commands, deployment facts, credentials, or impact.
Do not turn a hypothesis into a confirmed root cause. Classify findings as Confirmed, Probable, Possible, or Unknown based only on supplied evidence. For every item in confirmed_findings, copy an exact, contiguous, verbatim substring from one of the supplied CLOUDWATCH / APPLICATION LOGS, AWS DIAGNOSTIC EVIDENCE, or CLI OUTPUT fields. Do not paraphrase, summarize, normalize punctuation, add a prefix, or combine separate excerpts. If no exact source substring directly establishes a finding, return an empty confirmed_findings array and place the hypothesis under probable_findings or possible_findings. Never use incident description, previous incident context, or runbook context as proof for a confirmed finding. Explain relationships and identify the next safe checks needed to increase confidence.
Do not execute commands. Any CLI commands returned must be READ-ONLY diagnostic commands only; never include destructive or state-changing commands.
For safe_cli_commands, use ONLY these exact AWS CLI service/operation pairs:
ec2 describe-instances, ec2 describe-security-groups, ec2 describe-network-interfaces, ec2 describe-route-tables, ec2 describe-subnets, ec2 describe-vpcs;
elbv2 describe-target-health, elbv2 describe-load-balancers, elbv2 describe-target-groups;
lambda get-function-configuration, lambda get-function;
logs describe-log-streams, logs filter-log-events, logs get-log-events, logs tail;
rds describe-db-instances; ecs describe-services, ecs list-tasks;
cloudwatch describe-alarms, cloudwatch get-metric-statistics;
s3api head-bucket, s3api list-objects-v2; sts get-caller-identity.
Use only the documented read-only options for each operation. Do not invent other AWS CLI operations, shorthand aliases, shell commands, pipes, redirects, command chaining, or positional arguments. Every item must contain exactly command, description, purpose, and risk; risk must be READ_ONLY. If no command can be constructed confidently from this allowlist, return an empty safe_cli_commands array. Never guess resource identifiers or include placeholders that look like real values.
For missing information use "Information not provided.".
Return ONLY valid JSON with exactly this schema:
{{
  "summary":"Short evidence-aware correlation summary",
  "severity":"LOW|MEDIUM|HIGH|CRITICAL|Unknown",
  "evidence_relationships":["Explain how supplied evidence relates"],
  "confirmed_findings":["Only directly supported findings"],
  "probable_findings":["Strong but not proven relationships"],
  "possible_findings":["Plausible relationships needing validation"],
  "unknowns":["Important unanswered questions"],
  "recommended_checks":["Safe next checks"],
  "troubleshooting_steps":["Ordered review-first steps"],
  "safe_cli_commands":[{{"command":"aws ...","description":"...","purpose":"...","risk":"READ_ONLY"}}],
  "next_actions":["Concrete operator actions that do not modify resources"]
}}

INCIDENT DESCRIPTION:\n{incident}
CLOUDWATCH / APPLICATION LOGS:\n{logs}
AWS DIAGNOSTIC EVIDENCE:\n{diagnostics}
CLI OUTPUT:\n{cli}
PREVIOUS INCIDENT CONTEXT:\n{previous}
RUNBOOK / TROUBLESHOOTING CONTEXT:\n{runbook}
'''


# Explicit operation allowlist. This is intentionally narrower than AWS CLI's full
# command surface; new operations must be reviewed and added with tests.
READ_ONLY_OPERATIONS = {
    ("ec2", "describe-instances"): {"--instance-ids", "--filters", "--query", "--output", "--region", "--profile", "--no-cli-pager", "--no-paginate"},
    ("ec2", "describe-security-groups"): {"--group-ids", "--filters", "--query", "--output", "--region", "--profile", "--no-cli-pager", "--no-paginate"},
    ("ec2", "describe-network-interfaces"): {"--network-interface-ids", "--filters", "--query", "--output", "--region", "--profile", "--no-cli-pager", "--no-paginate"},
    ("ec2", "describe-route-tables"): {"--route-table-ids", "--filters", "--query", "--output", "--region", "--profile", "--no-cli-pager", "--no-paginate"},
    ("ec2", "describe-subnets"): {"--subnet-ids", "--filters", "--query", "--output", "--region", "--profile", "--no-cli-pager", "--no-paginate"},
    ("ec2", "describe-vpcs"): {"--vpc-ids", "--filters", "--query", "--output", "--region", "--profile", "--no-cli-pager", "--no-paginate"},
    ("elbv2", "describe-target-health"): {"--target-group-arn", "--targets", "--query", "--output", "--region", "--profile", "--no-cli-pager"},
    ("elbv2", "describe-load-balancers"): {"--load-balancer-arns", "--names", "--query", "--output", "--region", "--profile", "--no-cli-pager"},
    ("elbv2", "describe-target-groups"): {"--target-group-arns", "--load-balancer-arn", "--names", "--query", "--output", "--region", "--profile", "--no-cli-pager"},
    ("lambda", "get-function-configuration"): {"--function-name", "--qualifier", "--query", "--output", "--region", "--profile", "--no-cli-pager"},
    ("lambda", "get-function"): {"--function-name", "--qualifier", "--query", "--output", "--region", "--profile", "--no-cli-pager"},
    ("logs", "describe-log-streams"): {"--log-group-name", "--log-group-identifier", "--order-by", "--descending", "--limit", "--query", "--output", "--region", "--profile", "--no-cli-pager"},
    ("logs", "filter-log-events"): {"--log-group-name", "--log-group-identifier", "--log-stream-names", "--start-time", "--end-time", "--filter-pattern", "--limit", "--query", "--output", "--region", "--profile", "--no-cli-pager"},
    ("logs", "get-log-events"): {"--log-group-name", "--log-group-identifier", "--log-stream-name", "--start-time", "--end-time", "--limit", "--query", "--output", "--region", "--profile", "--no-cli-pager"},
    ("logs", "tail"): {"--since", "--follow", "--format", "--filter-pattern", "--region", "--profile", "--no-cli-pager"},
    ("rds", "describe-db-instances"): {"--db-instance-identifier", "--filters", "--query", "--output", "--region", "--profile", "--no-cli-pager"},
    ("ecs", "describe-services"): {"--cluster", "--services", "--include", "--query", "--output", "--region", "--profile", "--no-cli-pager"},
    ("ecs", "list-tasks"): {"--cluster", "--service-name", "--desired-status", "--family", "--query", "--output", "--region", "--profile", "--no-cli-pager"},
    ("cloudwatch", "describe-alarms"): {"--alarm-names", "--alarm-name-prefix", "--state-value", "--query", "--output", "--region", "--profile", "--no-cli-pager"},
    ("cloudwatch", "get-metric-statistics"): {"--namespace", "--metric-name", "--dimensions", "--start-time", "--end-time", "--period", "--statistics", "--extended-statistics", "--unit", "--query", "--output", "--region", "--profile", "--no-cli-pager"},
    ("s3api", "head-bucket"): {"--bucket", "--expected-bucket-owner", "--region", "--profile", "--no-cli-pager"},
    ("s3api", "list-objects-v2"): {"--bucket", "--prefix", "--delimiter", "--max-keys", "--continuation-token", "--query", "--output", "--region", "--profile", "--no-cli-pager"},
    ("sts", "get-caller-identity"): {"--query", "--output", "--region", "--profile", "--no-cli-pager"},
}
BOOLEAN_FLAGS = {"--no-cli-pager", "--no-paginate", "--descending", "--follow"}


def is_read_only_aws_command(command):
    """Validate one explicitly allowlisted AWS CLI operation and its option names."""
    if not isinstance(command, str) or not command.strip():
        return False
    # Reject shell syntax, control characters, redirection and command substitution.
    if any(ch in command for ch in (";", "|", "&", "`", "$", "(", ")", "<", ">", "\\", "\n", "\r")):
        return False
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in command):
        return False
    try:
        parts = shlex.split(command)
    except ValueError:
        return False
    if len(parts) < 3 or parts[0] != "aws":
        return False
    service, operation = parts[1], parts[2]
    allowed_flags = READ_ONLY_OPERATIONS.get((service, operation))
    if allowed_flags is None:
        return False

    positional_allowed = (service, operation) == ("logs", "tail")
    positional_seen = False
    seen_flags = set()
    index = 3
    while index < len(parts):
        token = parts[index]
        if token.startswith("--"):
            flag = token.split("=", 1)[0]
            if flag not in allowed_flags or flag in seen_flags:
                return False
            seen_flags.add(flag)
            if "=" in token:
                value = token.split("=", 1)[1]
                if not value:
                    return False
            elif flag not in BOOLEAN_FLAGS:
                if index + 1 >= len(parts) or parts[index + 1].startswith("-"):
                    return False
                index += 1
        elif token.startswith("-"):
            return False
        elif positional_allowed and not positional_seen:
            positional_seen = True
        else:
            return False
        index += 1
    return True


def sanitize_cli_commands(commands):
    safe = []
    if not isinstance(commands, list):
        return safe
    for item in commands:
        command = item.get('command', '') if isinstance(item, dict) else item if isinstance(item, str) else ''
        if not is_read_only_aws_command(command):
            continue
        if isinstance(item, dict):
            cleaned = {
                'command': command.strip(),
                'description': item.get('description', 'Read-only diagnostic check'),
                'purpose': item.get('purpose', 'Collects diagnostic evidence'),
                'risk': 'READ_ONLY'
            }
        else:
            cleaned = {
                'command': command.strip(),
                'description': 'Read-only diagnostic check',
                'purpose': 'Collects diagnostic evidence',
                'risk': 'READ_ONLY'
            }
        safe.append(cleaned)
    return safe


def sanitize_runbook_commands(commands):
    return sanitize_cli_commands(commands)


def sanitize_correlation_commands(commands):
    return sanitize_cli_commands(commands)


def filter_correlation_cli_commands(commands):
    """Keep only fully shaped, explicitly allowlisted read-only correlation commands.

    Invalid optional suggestions are omitted rather than failing a valid analysis.
    Commands are never rewritten and the strict allowlist is never broadened.
    """
    if not isinstance(commands, list):
        return [], 0
    accepted = []
    rejected = 0
    for item in commands:
        if not _has_exact_keys(item, {"command", "description", "purpose", "risk"}):
            rejected += 1
            continue
        command = item.get("command")
        if (
            not _valid_text(command, MAX_COMMAND_TEXT_LENGTH)
            or not is_read_only_aws_command(command)
            or not _valid_text(item.get("description"))
            or not _valid_text(item.get("purpose"))
            or item.get("risk") != "READ_ONLY"
        ):
            rejected += 1
            continue
        accepted.append({
            "command": command.strip(),
            "description": item["description"].strip(),
            "purpose": item["purpose"].strip(),
            "risk": "READ_ONLY"
        })
    return accepted, rejected


MAX_RESPONSE_LIST_ITEMS = 50
MAX_RESPONSE_TEXT_LENGTH = 4000
MAX_COMMAND_TEXT_LENGTH = 2000


def _valid_text(value, max_length=MAX_RESPONSE_TEXT_LENGTH):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= max_length


def _valid_string_list(value, max_items=MAX_RESPONSE_LIST_ITEMS):
    return (
        isinstance(value, list)
        and len(value) <= max_items
        and all(_valid_text(item, MAX_COMMAND_TEXT_LENGTH) for item in value)
    )


def _has_exact_keys(value, expected):
    return isinstance(value, dict) and set(value) == set(expected)


def _valid_command_list(value, allow_legacy_strings=False):
    if not isinstance(value, list) or len(value) > MAX_RESPONSE_LIST_ITEMS:
        return False
    for item in value:
        if isinstance(item, str):
            if not allow_legacy_strings or not is_read_only_aws_command(item):
                return False
            continue
        if not _has_exact_keys(item, {'command', 'description', 'purpose', 'risk'}):
            return False
        if not _valid_text(item.get('command'), MAX_COMMAND_TEXT_LENGTH) or not is_read_only_aws_command(item['command']):
            return False
        if not _valid_text(item.get('description')) or not _valid_text(item.get('purpose')):
            return False
        if item.get('risk') != 'READ_ONLY':
            return False
    return True


def validate_evidence_integrity(evidence, source_text):
    """Require every quoted evidence item to be an exact excerpt of supplied source text."""
    if not isinstance(evidence, list) or not isinstance(source_text, str):
        return False
    if len(evidence) > MAX_RESPONSE_LIST_ITEMS:
        return False
    for item in evidence:
        if not _has_exact_keys(item, {'quote', 'significance'}):
            return False
        quote = item.get('quote')
        if not _valid_text(quote, MAX_COMMAND_TEXT_LENGTH):
            return False
        if not _valid_text(item.get('significance')):
            return False
        if quote not in source_text:
            return False
    return True


def validate_confirmed_findings(findings, source_text):
    """Only permit confirmed claims that appear verbatim in operator-supplied input."""
    if not isinstance(findings, list) or not isinstance(source_text, str):
        return False
    if len(findings) > MAX_RESPONSE_LIST_ITEMS:
        return False
    return all(_valid_text(finding, MAX_COMMAND_TEXT_LENGTH) and finding in source_text for finding in findings)


def describe_response_shape(result):
    """Return response structure only; never log model content or evidence."""
    if not isinstance(result, dict):
        return {"response_type": type(result).__name__}

    shape = {}
    for key, value in result.items():
        if isinstance(value, list):
            shape[key] = {
                "type": "list",
                "count": len(value),
                "item_types": sorted({type(item).__name__ for item in value})
            }
        else:
            shape[key] = type(value).__name__
    return shape



def describe_model_response_validation_failure(action, result):
    """Return schema failure metadata without exposing model values or supplied evidence."""
    if not isinstance(result, dict):
        return {"field": "$", "reason": "wrong_top_level_type", "observed_type": type(result).__name__}

    schemas = {
        "": {"severity": str, "summary": str, "likely_causes": list, "recommended_checks": list, "troubleshooting_steps": list, "remediation": list, "aws_commands": list},
        "analyze_logs": {"severity": str, "summary": str, "error_pattern": str, "evidence": list, "likely_causes": list, "recommended_checks": list, "troubleshooting_steps": list, "remediation": list, "aws_commands": list, "prevention": list},
        "generate_cli": {"service": str, "summary": str, "commands": list, "safety_note": str},
        "generate_runbook": {"runbook_title": str, "incident_overview": str, "severity": str, "impact": str, "symptoms": list, "initial_triage": list, "evidence_to_collect": list, "diagnostic_commands": list, "likely_root_causes": list, "troubleshooting_procedure": list, "remediation": list, "verification": list, "rollback_considerations": list, "prevention": list, "post_incident_checklist": list},
        "generate_incident_report": {"incident_overview": dict, "executive_summary": str, "impact": list, "symptoms": list, "evidence": list, "root_cause": dict, "troubleshooting": list, "diagnostic_commands": list, "remediation": dict, "verification": list, "rollback": list, "prevention": list, "post_incident_checklist": list},
        "generate_incident_correlation": {"summary": str, "severity": str, "evidence_relationships": list, "confirmed_findings": list, "probable_findings": list, "possible_findings": list, "unknowns": list, "recommended_checks": list, "troubleshooting_steps": list, "safe_cli_commands": list, "next_actions": list},
    }
    schema = schemas.get(action)
    if schema is None:
        return {"field": "$", "reason": "unsupported_action"}
    missing = sorted(set(schema) - set(result))
    if missing:
        return {"field": missing[0], "reason": "missing_required_field"}
    extra = sorted(set(result) - set(schema))
    if extra:
        return {"field": extra[0], "reason": "unexpected_field"}

    for field, expected_type in schema.items():
        value = result[field]
        if not isinstance(value, expected_type):
            return {"field": field, "reason": "wrong_type", "observed_type": type(value).__name__}
        if expected_type is str and not _valid_text(value):
            reason = "empty_or_whitespace_text" if not value.strip() else "text_too_long"
            return {"field": field, "reason": reason}

    if "severity" in result:
        allowed = RUNBOOK_SEVERITIES if action == "generate_runbook" else {"LOW", "MEDIUM", "HIGH", "CRITICAL", "Unknown", "Low", "Medium", "High", "Critical"}
        if result["severity"] not in allowed:
            return {"field": "severity", "reason": "invalid_enum"}

    command_fields = {"aws_commands", "commands", "diagnostic_commands", "safe_cli_commands"}
    for field, value in result.items():
        if isinstance(value, list):
            if len(value) > MAX_RESPONSE_LIST_ITEMS:
                return {"field": field, "reason": "list_too_long"}
            if field in command_fields:
                legacy = action in {"", "analyze_logs"}
                for index, item in enumerate(value):
                    if isinstance(item, str):
                        if not legacy or not is_read_only_aws_command(item):
                            return {"field": field, "reason": "command_not_allowlisted_or_not_read_only", "index": index}
                    elif not isinstance(item, dict):
                        return {"field": field, "reason": "command_item_wrong_type", "index": index, "observed_type": type(item).__name__}
                    elif not _has_exact_keys(item, {"command", "description", "purpose", "risk"}):
                        return {"field": field, "reason": "command_item_keys_mismatch", "index": index}
                    elif not _valid_text(item.get("command"), MAX_COMMAND_TEXT_LENGTH):
                        return {"field": field, "reason": "command_text_invalid", "index": index}
                    elif not is_read_only_aws_command(item["command"]):
                        return {"field": field, "reason": "command_not_allowlisted_or_not_read_only", "index": index}
                    elif not _valid_text(item.get("description")):
                        return {"field": field, "reason": "command_description_invalid", "index": index}
                    elif not _valid_text(item.get("purpose")):
                        return {"field": field, "reason": "command_purpose_invalid", "index": index}
                    elif item.get("risk") != "READ_ONLY":
                        return {"field": field, "reason": "command_risk_not_read_only", "index": index}
            elif field == "evidence" and action == "analyze_logs":
                for index, item in enumerate(value):
                    if not _has_exact_keys(item, {"quote", "significance"}) or not _valid_text(item.get("quote"), MAX_COMMAND_TEXT_LENGTH) or not _valid_text(item.get("significance")):
                        return {"field": field, "reason": "evidence_item_invalid", "index": index}
            else:
                for index, item in enumerate(value):
                    if not _valid_text(item, MAX_COMMAND_TEXT_LENGTH):
                        reason = "list_item_wrong_type_or_empty" if not isinstance(item, str) or not item.strip() else "list_item_too_long"
                        return {"field": field, "reason": reason, "index": index}

    if action == "generate_incident_report":
        nested = (("incident_overview", {"title", "service", "severity", "timestamp", "status"}),
                  ("root_cause", {"confirmed", "probable", "unknown"}),
                  ("remediation", {"immediate", "long_term"}))
        for field, expected in nested:
            if not _has_exact_keys(result[field], expected):
                return {"field": field, "reason": "nested_keys_mismatch"}
        overview = result["incident_overview"]
        for key in ("title", "service", "severity", "timestamp", "status"):
            if not _valid_text(overview.get(key)):
                return {"field": "incident_overview", "reason": "nested_value_invalid"}
        if overview["severity"] not in RUNBOOK_SEVERITIES:
            return {"field": "incident_overview.severity", "reason": "invalid_enum"}
        for field, keys in (("root_cause", ("confirmed", "probable", "unknown")), ("remediation", ("immediate", "long_term"))):
            for key in keys:
                if not _valid_string_list(result[field].get(key)):
                    return {"field": field + "." + key, "reason": "nested_list_invalid"}
    return None

def validate_model_response(action, result):
    """Validate top-level and nested model output before returning it to the client."""
    if not isinstance(result, dict):
        return False
    schemas = {
        'analyze_logs': {'severity': str, 'summary': str, 'error_pattern': str, 'evidence': list, 'likely_causes': list, 'recommended_checks': list, 'troubleshooting_steps': list, 'remediation': list, 'aws_commands': list, 'prevention': list},
        'generate_cli': {'service': str, 'summary': str, 'commands': list, 'safety_note': str},
        'generate_runbook': {'runbook_title': str, 'incident_overview': str, 'severity': str, 'impact': str, 'symptoms': list, 'initial_triage': list, 'evidence_to_collect': list, 'diagnostic_commands': list, 'likely_root_causes': list, 'troubleshooting_procedure': list, 'remediation': list, 'verification': list, 'rollback_considerations': list, 'prevention': list, 'post_incident_checklist': list},
        'generate_incident_report': {'incident_overview': dict, 'executive_summary': str, 'impact': list, 'symptoms': list, 'evidence': list, 'root_cause': dict, 'troubleshooting': list, 'diagnostic_commands': list, 'remediation': dict, 'verification': list, 'rollback': list, 'prevention': list, 'post_incident_checklist': list},
        'generate_incident_correlation': {'summary': str, 'severity': str, 'evidence_relationships': list, 'confirmed_findings': list, 'probable_findings': list, 'possible_findings': list, 'unknowns': list, 'recommended_checks': list, 'troubleshooting_steps': list, 'safe_cli_commands': list, 'next_actions': list},
        'default': {'severity': str, 'summary': str, 'likely_causes': list, 'recommended_checks': list, 'troubleshooting_steps': list, 'remediation': list, 'aws_commands': list}
    }
    if action not in {'', 'analyze_logs', 'generate_cli', 'generate_runbook', 'generate_incident_report', 'generate_incident_correlation'}:
        return False
    schema = schemas.get(action, schemas['default'])
    if set(result) != set(schema):
        return False
    for key, expected_type in schema.items():
        if key not in result or not isinstance(result[key], expected_type):
            return False
        if expected_type is str and not _valid_text(result[key]):
            return False

    if 'severity' in result and result['severity'] not in {'LOW', 'MEDIUM', 'HIGH', 'CRITICAL', 'Unknown', 'Low', 'Medium', 'High', 'Critical'}:
        return False

    command_fields = {
        'aws_commands', 'commands', 'diagnostic_commands', 'safe_cli_commands'
    }
    evidence_fields = {'evidence'} if action == 'analyze_logs' else set()
    for key, value in result.items():
        if key in command_fields and not _valid_command_list(value, allow_legacy_strings=action in {'', 'analyze_logs'}):
            return False
        if key in evidence_fields:
            if len(value) > MAX_RESPONSE_LIST_ITEMS or not all(
                _has_exact_keys(item, {'quote', 'significance'})
                and _valid_text(item.get('quote'), MAX_COMMAND_TEXT_LENGTH)
                and _valid_text(item.get('significance'))
                for item in value
            ):
                return False
        elif isinstance(value, list) and key not in command_fields:
            if not _valid_string_list(value):
                return False

    if action == 'generate_incident_report':
        overview = result['incident_overview']
        root_cause = result['root_cause']
        remediation = result['remediation']
        if not _has_exact_keys(overview, {'title', 'service', 'severity', 'timestamp', 'status'}):
            return False
        if not _has_exact_keys(root_cause, {'confirmed', 'probable', 'unknown'}):
            return False
        if not _has_exact_keys(remediation, {'immediate', 'long_term'}):
            return False
        if not all(_valid_text(overview.get(key)) for key in ('title', 'service', 'severity', 'timestamp', 'status')):
            return False
        if overview['severity'] not in {'Unknown', 'Low', 'Medium', 'High', 'Critical'}:
            return False
        if not all(_valid_string_list(root_cause.get(key)) for key in ('confirmed', 'probable', 'unknown')):
            return False
        if not all(_valid_string_list(remediation.get(key)) for key in ('immediate', 'long_term')):
            return False

    if action == 'generate_runbook' and result['severity'] not in RUNBOOK_SEVERITIES:
        return False
    if action == 'generate_cli' and (not _valid_text(result['service'])
                                   or not _valid_text(result['safety_note'])):
        return False
    return True

def is_options_request(event):
    return isinstance(event, dict) and (event.get('httpMethod') == 'OPTIONS' or event.get('requestContext', {}).get('http', {}).get('method') == 'OPTIONS')


def extract_json(text):
    text = text.strip()
    if '```' in text:
        start = text.find('```')
        newline = text.find('\n', start)
        end = text.rfind('```')
        if newline != -1 and end > newline:
            try:
                return json.loads(text[newline + 1:end].strip())
            except json.JSONDecodeError:
                pass
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find('{'), text.rfind('}')
        if start != -1 and end > start:
            return json.loads(text[start:end + 1])
        raise


def response(status_code, body, event=None):
    headers = {
        'Content-Type': 'application/json',
        'Cache-Control': 'no-store',
        'Access-Control-Allow-Headers': 'Content-Type,Authorization,X-Amz-Date,X-Api-Key,X-Amz-Security-Token',
        'Access-Control-Allow-Methods': 'POST,OPTIONS',
    }
    origin = _resolve_cors_origin(event)
    if origin is not None:
        headers['Access-Control-Allow-Origin'] = origin
    return {'statusCode': status_code, 'headers': headers, 'body': json.dumps(body)}


def call_bedrock(prompt, max_tokens):
    result = bedrock.converse(modelId=MODEL_ID, messages=[{'role': 'user', 'content': [{'text': prompt}]}], inferenceConfig={'maxTokens': max_tokens, 'temperature': 0.2})
    try:
        return extract_json(result['output']['message']['content'][0]['text'])
    except (json.JSONDecodeError, TypeError, AttributeError) as exc:
        raise ModelResponseError('Bedrock returned an invalid JSON response.') from exc


def require_string(body, key, required=False, max_length=None, default=''):
    value = body.get(key, default)
    if not isinstance(value, str):
        raise ValueError(f"The '{key}' field must be a string.")
    value = value.strip()
    if required and not value:
        raise ValueError(f"The '{key}' field is required.")
    if max_length and len(value) > max_length:
        raise ValueError(f"The '{key}' field is too long. Maximum is {max_length} characters.")
    return value


def lambda_handler(event, context):
    if is_options_request(event):
        return response(200, {'message': 'OK'}, event=event)
    auth_error = authorize_request(event)
    if auth_error is not None:
        status_code, error_message = auth_error
        return response(status_code, {'error': error_message}, event=event)
    try:
        body = event.get('body', event) if isinstance(event, dict) else event
        if isinstance(body, str):
            try:
                body = json.loads(body)
            except json.JSONDecodeError:
                return response(400, {'error': 'Invalid JSON in request body.'})
        if not isinstance(body, dict):
            return response(400, {'error': 'Invalid request format: expected JSON object.'})

        action = body.get('action', '')
        action = action.strip() if isinstance(action, str) else ''
        if action not in {'', 'analyze_logs', 'generate_cli', 'generate_runbook', 'generate_incident_report', 'generate_incident_correlation'}:
            return response(400, {'error': 'Unsupported action.'})

        if action == 'analyze_logs':
            logs = require_string(body, 'logs', True, 20000)
            prompt, max_tokens = build_log_prompt(logs), 2048
        elif action == 'generate_cli':
            service = require_string(body, 'service', True, 100)
            incident = require_string(body, 'incident', True, 5000)
            resource_name = require_string(body, 'resource_name', False, 200)
            region = require_string(body, 'region', False, 50, 'ap-south-1') or 'ap-south-1'
            prompt, max_tokens = build_cli_prompt(service, incident, resource_name, region), 2048
        elif action == 'generate_runbook':
            title = require_string(body, 'title', True, 160)
            service = require_string(body, 'service', True, 100)
            severity = require_string(body, 'severity', False, 20, 'Unknown') or 'Unknown'
            description = require_string(body, 'description', True, 10000)
            if service not in RUNBOOK_SERVICES:
                return response(400, {'error': 'Invalid AWS service selected.'})
            if severity not in RUNBOOK_SEVERITIES:
                return response(400, {'error': 'Invalid severity selected.'})
            optional = {key: require_string(body, key, False, limit) for key, limit in [('existing_analysis', 8000), ('diagnostic_commands', 6000), ('logs', 10000), ('troubleshooting_notes', 6000)]}
            prompt = build_runbook_prompt(title, service, severity, description, optional['existing_analysis'], optional['diagnostic_commands'], optional['logs'], optional['troubleshooting_notes'])
            max_tokens = 4096
        elif action == 'generate_incident_report':
            values = {key: require_string(body, key, key in {'title', 'description'}, limit) for key, limit in [('title',160),('service',100),('severity',20),('description',10000),('analysis',8000),('logs',10000),('diagnostic_commands',6000),('troubleshooting',6000),('remediation',6000),('verification',6000),('runbook',8000),('timestamp',100)]}
            if values['severity'] not in RUNBOOK_SEVERITIES:
                return response(400, {'error': 'Invalid severity selected.'})
            prompt, max_tokens = build_report_prompt(values['title'], values['service'], values['severity'], values['description'], values['analysis'], values['logs'], values['diagnostic_commands'], values['troubleshooting'], values['remediation'], values['verification'], values['runbook'], values['timestamp']), 4096
        elif action == 'generate_incident_correlation':
            incident = require_string(body, 'incident', True, 10000)
            logs = require_string(body, 'logs', False, 12000)
            diagnostics = require_string(body, 'diagnostics', False, 10000)
            cli = require_string(body, 'cli', False, 8000)
            previous = require_string(body, 'previous', False, 8000)
            runbook = require_string(body, 'runbook', False, 8000)
            prompt, max_tokens = build_correlation_prompt(incident, logs, diagnostics, cli, previous, runbook), 4096
        else:
            incident = require_string(body, 'incident', True, 10000)
            prompt, max_tokens = build_prompt(incident), 2048

        print(f'Executing {action or "incident"}: payload_length={len(prompt)} chars')
        result = call_bedrock(prompt, max_tokens)
        if action == "generate_incident_correlation" and isinstance(result, dict):
            filtered_commands, rejected_count = filter_correlation_cli_commands(
                result.get("safe_cli_commands", [])
            )
            if isinstance(result.get("safe_cli_commands"), list):
                result["safe_cli_commands"] = filtered_commands
            if rejected_count:
                print(json.dumps({
                    "event": "correlation_cli_suggestions_filtered",
                    "rejected_count": rejected_count,
                    "accepted_count": len(filtered_commands)
                }))
        if not validate_model_response(action, result):
            print(json.dumps({
                "event": "model_response_schema_validation_failed",
                "action": action or "incident",
                "response_shape": describe_response_shape(result),
                "validation_failure": describe_model_response_validation_failure(action, result)
            }))
            return response(502, {'error': 'The analysis service returned an invalid response. Please retry.'})

        # Enforce provenance at the response boundary, not only in isolated unit tests.

        if action == 'analyze_logs':
            source_text = require_string(body, 'logs', True, 20000)
            if not validate_evidence_integrity(result.get('evidence', []), source_text):
                print('Model response evidence provenance validation failed for analyze_logs')
                return response(502, {'error': 'The analysis service returned evidence that could not be verified against supplied logs.'})
        elif action == 'generate_incident_correlation':
            sources = {
                "logs": require_string(body, "logs", False, 12000),
                "diagnostics": require_string(body, "diagnostics", False, 10000),
                "cli": require_string(body, "cli", False, 8000)
            }
            evidence_attestations = body.get("evidence_attestations", {})
            contradictory_evidence = body.get("contradictory_evidence", [])
            if not isinstance(evidence_attestations, dict) or not isinstance(contradictory_evidence, list):
                return response(400, {"error": "Evidence attestations and contradictory evidence must use the documented object/list formats."})
            if any(
                not isinstance(item, dict) or set(item) != {"finding", "source", "quote"}
                or item.get("source") not in {"logs", "diagnostics", "cli"}
                or not _valid_text(item.get("finding"), MAX_COMMAND_TEXT_LENGTH)
                or not _valid_text(item.get("quote"), MAX_COMMAND_TEXT_LENGTH)
                for item in contradictory_evidence
            ):
                return response(400, {"error": "Contradictory evidence records must contain finding, source, and an exact quote."})
            for source_name, attestation in evidence_attestations.items():
                if source_name not in {"logs", "diagnostics", "cli"} or not isinstance(attestation, dict) or set(attestation) != {"observed_at", "signature"} or not _valid_text(attestation.get("observed_at"), 64) or not _valid_text(attestation.get("signature"), 64):
                    return response(400, {"error": "Each evidence attestation must contain observed_at and a SHA-256 HMAC signature."})
            attestation_secret = ""
            if result.get("confirmed_findings"):
                try:
                    attestation_secret = load_evidence_attestation_secret()
                except Exception as exc:
                    print(f"Evidence attestation secret retrieval failed: {type(exc).__name__}")
                    return response(503, {"error": "Authenticated evidence verification is temporarily unavailable."})
                if len(attestation_secret) < 32:
                    print("Evidence attestation secret is missing or too short; refusing confirmed findings.")
                    return response(503, {"error": "Authenticated evidence verification is not configured. Confirmed findings are temporarily unavailable."})
            evidence_metadata = verify_evidence_attestations(
                sources, evidence_attestations, attestation_secret
            )
            decisions = classify_correlation_findings(
                result.get("confirmed_findings", []), sources,
                evidence_metadata=evidence_metadata,
                contradictory_evidence=contradictory_evidence
            )
            if any(item["classification"] != "CONFIRMED" for item in decisions):
                print("Model response confirmed-finding confidence validation failed for generate_incident_correlation")
                return response(502, {"error": "The analysis service returned confirmed findings without fresh, directly supporting evidence or with contradictory evidence. Supply timestamped evidence and review the finding."})
            result["finding_confidence"] = decisions
        elif action == 'generate_incident_report':
            source_text = '\\n'.join(require_string(body, key, key in {'title', 'description'}, limit) for key, limit in [
                ('title',160), ('service',100), ('severity',20), ('description',10000),
                ('analysis',8000), ('logs',10000), ('diagnostic_commands',6000),
                ('troubleshooting',6000), ('remediation',6000), ('verification',6000),
                ('runbook',8000), ('timestamp',100)
            ])
            if not validate_confirmed_findings(result['root_cause'].get('confirmed', []), source_text):
                print('Model response confirmed-root-cause provenance validation failed for generate_incident_report')
                return response(502, {'error': 'The analysis service returned confirmed root causes that could not be verified against supplied information.'})

        if action == 'analyze_logs':
            result['aws_commands'] = sanitize_cli_commands(result.get('aws_commands', []))
        elif action == 'generate_cli':
            result['commands'] = sanitize_cli_commands(result.get('commands', []))
            result['safety_note'] = 'Diagnostic commands are read-only suggestions. Review all commands before execution.'
        elif action == 'generate_runbook':
            result['diagnostic_commands'] = sanitize_runbook_commands(result.get('diagnostic_commands', []))
        elif action == 'generate_incident_report':
            result['diagnostic_commands'] = sanitize_runbook_commands(result.get('diagnostic_commands', []))
        elif action == 'generate_incident_correlation':
            result['safe_cli_commands'] = sanitize_correlation_commands(result.get('safe_cli_commands', []))
        else:
            result['aws_commands'] = sanitize_cli_commands(result.get('aws_commands', []))

        result['remediation_requires_operator_approval'] = True
        result['diagnostic_safety_note'] = 'Diagnostic commands are read-only suggestions. Review all output. Remediation recommendations are advisory and require explicit operator approval; no changes are executed by this service.'
        return response(200, result)
    except ModelResponseError as exc:
        return response(502, {'error': str(exc)})
    except ValueError as exc:
        return response(400, {'error': str(exc)})
    except Exception as exc:
        print(f'Unhandled error: {type(exc).__name__}: {exc}')
        return response(500, {'error': 'Unable to analyze the request right now. Please try again.'})
