"""IAM-invoked CloudWatch Logs evidence collector and HMAC attestation producer.

The caller must be authorized by Lambda Invoke permissions (or an API Gateway
AWS_IAM authorizer). This handler intentionally has no public authentication
shortcut and never accepts caller-supplied source text or timestamps.
"""
import hashlib
import hmac
import json
import os
from datetime import datetime, timedelta, timezone

import boto3
from botocore.config import Config

from evidence_confidence import evidence_attestation_payload

MAX_WINDOW = timedelta(hours=6)
MAX_EVENTS = 500
MAX_SOURCE_CHARS = 12_000
MAX_GROUPS = 5
MAX_SECRET_LENGTH = 4096

_AWS_CONFIG = Config(
    retries={"total_max_attempts": 3, "mode": "standard"},
    connect_timeout=3,
    read_timeout=10,
)
_logs_client = None
_secrets_client = None
_lambda_client = None


class CollectionError(Exception):
    """Raised when evidence cannot be safely collected or attested."""


def _clients():
    global _logs_client, _secrets_client, _lambda_client
    region = os.environ.get("AWS_REGION", "ap-south-1")
    if _logs_client is None:
        _logs_client = boto3.client("logs", region_name=region, config=_AWS_CONFIG)
    if _secrets_client is None:
        _secrets_client = boto3.client("secretsmanager", region_name=region, config=_AWS_CONFIG)
    if _lambda_client is None:
        _lambda_client = boto3.client("lambda", region_name=region, config=_AWS_CONFIG)
    return _logs_client, _secrets_client, _lambda_client


def _allowed_log_groups():
    raw = os.environ.get("EVIDENCE_LOG_GROUP_ALLOWLIST", "")
    groups = [item.strip() for item in raw.split(",") if item.strip()]
    if not groups or len(groups) > MAX_GROUPS:
        raise CollectionError("Collector log-group allow-list is not configured correctly.")
    if any(not item.startswith("/") or len(item) > 512 for item in groups):
        raise CollectionError("Collector log-group allow-list contains an invalid name.")
    return set(groups)


def _parse_window(event, now):
    if not isinstance(event, dict):
        raise CollectionError("Expected a JSON object.")
    start_ms, end_ms = event.get("start_time_ms"), event.get("end_time_ms")
    if isinstance(start_ms, bool) or not isinstance(start_ms, int):
        raise CollectionError("start_time_ms must be an integer epoch-millisecond value.")
    if isinstance(end_ms, bool) or not isinstance(end_ms, int):
        raise CollectionError("end_time_ms must be an integer epoch-millisecond value.")
    try:
        start = datetime.fromtimestamp(start_ms / 1000, tz=timezone.utc)
        end = datetime.fromtimestamp(end_ms / 1000, tz=timezone.utc)
    except (OverflowError, OSError, ValueError) as exc:
        raise CollectionError("Requested time window is outside the supported timestamp range.") from exc
    if start >= end or end > now + timedelta(minutes=1) or end - start > MAX_WINDOW:
        raise CollectionError("Requested time window is invalid or exceeds six hours.")
    if start < now - timedelta(days=7):
        raise CollectionError("Requested evidence window is older than seven days.")
    return start_ms, end_ms


def _requested_groups(event, allowed):
    requested = event.get("log_group_names")
    if not isinstance(requested, list) or not requested or len(requested) > MAX_GROUPS:
        raise CollectionError("log_group_names must contain one to five allowed log groups.")
    if any(not isinstance(name, str) or not name for name in requested):
        raise CollectionError("Every log group name must be a non-empty string.")
    if len(set(requested)) != len(requested) or not set(requested).issubset(allowed):
        raise CollectionError("One or more requested log groups are not allow-listed.")
    return requested


def _load_secret(secrets_client):
    secret_id = os.environ.get("EVIDENCE_ATTESTATION_SECRET_ARN", "").strip()
    if not secret_id:
        raise CollectionError("Evidence signing secret is not configured.")
    result = secrets_client.get_secret_value(SecretId=secret_id)
    secret = result.get("SecretString")
    if not isinstance(secret, str) or not 32 <= len(secret) <= MAX_SECRET_LENGTH:
        raise CollectionError("Evidence signing secret is unavailable or invalid.")
    return secret


def _collect_group(logs_client, group, start_ms, end_ms, event_limit, char_limit):
    paginator = logs_client.get_paginator("filter_log_events")
    messages = []
    used_chars = 0
    count = 0
    pages = paginator.paginate(
        logGroupName=group,
        startTime=start_ms,
        endTime=end_ms,
        PaginationConfig={"PageSize": min(event_limit, 100)},
    )
    for page in pages:
        for item in page.get("events", []):
            message = item.get("message")
            if not isinstance(message, str) or not message:
                continue
            additional = len(message) + (1 if messages else 0)
            if count >= event_limit or used_chars + additional > char_limit:
                return messages
            messages.append(message)
            used_chars += additional
            count += 1
        if count >= event_limit:
            break
    return messages


def collect_and_attest(event, logs_client=None, secrets_client=None, now=None):
    """Collect allow-listed CloudWatch events and return a correlation request body."""
    reference = now or datetime.now(timezone.utc)
    if reference.tzinfo is None:
        raise CollectionError("Collector clock must be timezone-aware.")
    allowed = _allowed_log_groups()
    groups = _requested_groups(event, allowed)
    start_ms, end_ms = _parse_window(event, reference)
    incident = event.get("incident")
    if not isinstance(incident, str) or not incident.strip() or len(incident) > 10000:
        raise CollectionError("incident must be a non-empty string of at most 10000 characters.")
    event_limit = event.get("max_events", MAX_EVENTS)
    if isinstance(event_limit, bool) or not isinstance(event_limit, int) or not 1 <= event_limit <= MAX_EVENTS:
        raise CollectionError("max_events must be between 1 and 500.")

    if logs_client is None or secrets_client is None:
        default_logs, default_secrets, _ = _clients()
        logs_client = logs_client or default_logs
        secrets_client = secrets_client or default_secrets

    collected = []
    remaining_chars = MAX_SOURCE_CHARS
    remaining_events = event_limit
    for group in groups:
        if remaining_chars <= 0 or remaining_events <= 0:
            break
        lines = _collect_group(logs_client, group, start_ms, end_ms, remaining_events, remaining_chars)
        text = "\n".join(lines)
        if text:
            collected.append(text)
            remaining_events -= len(lines)
            remaining_chars -= len(text) + (1 if len(collected) > 1 else 0)
    source_text = "\n".join(collected)
    if not source_text:
        raise CollectionError("No CloudWatch log events were found in the requested window.")

    secret = _load_secret(secrets_client)
    observed_at = reference.astimezone(timezone.utc).isoformat(timespec="seconds")
    payload = evidence_attestation_payload("logs", source_text, observed_at)
    signature = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return {
        "action": "generate_incident_correlation",
        "incident": incident.strip(),
        "logs": source_text,
        "evidence_attestations": {
            "logs": {"observed_at": observed_at, "signature": signature}
        },
    }


def _route_to_verifier(payload, lambda_client=None):
    """Invoke only the configured verifier alias; never fall back on failure."""
    target = os.environ.get("EVIDENCE_VERIFIER_FUNCTION_ARN", "").strip()
    if not target:
        return None
    if lambda_client is None:
        _, _, lambda_client = _clients()
    result = lambda_client.invoke(
        FunctionName=target, InvocationType="RequestResponse",
        Payload=json.dumps(payload).encode("utf-8"),
    )
    response_payload = result.get("Payload")
    if result.get("FunctionError") or response_payload is None:
        raise CollectionError("Production evidence verifier invocation failed.")
    try:
        decoded = json.loads(response_payload.read().decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CollectionError("Production evidence verifier returned an invalid response.") from exc
    if not isinstance(decoded, dict) or not isinstance(decoded.get("statusCode"), int):
        raise CollectionError("Production evidence verifier returned an invalid response.")
    return decoded


def lambda_handler(event, context):
    """Collect evidence and synchronously route it to the configured verifier alias."""
    try:
        body = event
        if isinstance(event, dict) and isinstance(event.get("body"), str):
            body = json.loads(event["body"])
        result = collect_and_attest(body)
        verifier_result = _route_to_verifier(result)
        if verifier_result is not None:
            return {
                "statusCode": verifier_result["statusCode"],
                "headers": {"Content-Type": "application/json", "Cache-Control": "no-store"},
                "body": verifier_result.get("body", "{}"),
            }
        return {
            "statusCode": 200,
            "headers": {"Content-Type": "application/json", "Cache-Control": "no-store"},
            "body": json.dumps(result),
        }
    except (CollectionError, ValueError, TypeError, json.JSONDecodeError) as exc:
        return {
            "statusCode": 400,
            "headers": {"Content-Type": "application/json", "Cache-Control": "no-store"},
            "body": json.dumps({"error": str(exc)}),
        }
    except Exception as exc:
        # Do not log AWS response bodies, evidence, signatures, or secret material.
        print(f"Evidence collection failed: {type(exc).__name__}")
        return {
            "statusCode": 502,
            "headers": {"Content-Type": "application/json", "Cache-Control": "no-store"},
            "body": json.dumps({"error": "Evidence collection is temporarily unavailable."}),
        }
