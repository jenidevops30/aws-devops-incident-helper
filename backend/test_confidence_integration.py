import hashlib
import hmac
import json
import os
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock, patch

from evidence_ingestion import collect_and_attest

import lambda_function
from evidence_confidence import (
    classify_correlation_findings,
    evidence_attestation_payload,
    verify_evidence_attestations,
)

TEST_SECRET = "test-only-evidence-attestation-secret-32-bytes-minimum"


def _model_result(finding):
    return {
        "summary": "Correlation result based on supplied data.",
        "severity": "HIGH",
        "evidence_relationships": ["Review source evidence."],
        "confirmed_findings": [finding],
        "probable_findings": [],
        "possible_findings": [],
        "unknowns": [],
        "recommended_checks": ["Review current telemetry."],
        "troubleshooting_steps": ["Validate the evidence."],
        "safe_cli_commands": [],
        "next_actions": ["Operator review."]
    }


def _fresh_timestamp():
    return datetime.now(timezone.utc).isoformat()


def _attestation(source_name, source_text, observed_at=None, secret=TEST_SECRET):
    observed_at = observed_at or _fresh_timestamp()
    signature = hmac.new(
        secret.encode("utf-8"),
        evidence_attestation_payload(source_name, source_text, observed_at),
        hashlib.sha256
    ).hexdigest()
    return {"observed_at": observed_at, "signature": signature}


def _event(finding, **extra):
    body = {
        "action": "generate_incident_correlation",
        "incident": "An API incident was reported.",
        "logs": "ERROR: upstream request timed out",
        "diagnostics": "target health: unhealthy",
        "cli": "",
        **extra
    }
    return {"body": json.dumps(body)}


def test_correlation_finding_requires_timestamped_source_specific_evidence():
    source = {"logs": "ERROR: upstream request timed out", "diagnostics": "", "cli": ""}
    result = classify_correlation_findings(
        ["ERROR: upstream request timed out"], source,
        evidence_metadata={"logs": {"observed_at": _fresh_timestamp()}}
    )
    assert result[0]["classification"] == "CONFIRMED"


def test_correlation_finding_without_timestamp_is_not_confirmed():
    result = classify_correlation_findings(
        ["ERROR: upstream request timed out"],
        {"logs": "ERROR: upstream request timed out", "diagnostics": "", "cli": ""}
    )
    assert result[0]["classification"] != "CONFIRMED"


def test_stale_evidence_is_not_confirmed():
    old = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    result = classify_correlation_findings(
        ["ERROR: upstream request timed out"],
        {"logs": "ERROR: upstream request timed out", "diagnostics": "", "cli": ""},
        evidence_metadata={"logs": {"observed_at": old}}
    )
    assert result[0]["classification"] == "LOW"


def test_contradiction_overrides_direct_support_when_fresh_and_source_backed():
    finding = "Instance status check failed"
    source = "Instance status check failed. Instance status check passed."
    result = classify_correlation_findings(
        [finding], {"logs": source, "diagnostics": "", "cli": ""},
        evidence_metadata={"logs": {"observed_at": _fresh_timestamp()}},
        contradictory_evidence=[{
            "finding": finding, "source": "logs",
            "quote": "Instance status check passed."
        }]
    )
    assert result[0]["classification"] == "CONTRADICTED"


def test_attestation_is_bound_to_exact_source_content_and_timestamp():
    source = "ERROR: upstream request timed out"
    timestamp = _fresh_timestamp()
    attestations = {"logs": _attestation("logs", source, timestamp)}
    assert verify_evidence_attestations(
        {"logs": source, "diagnostics": "", "cli": ""},
        attestations, TEST_SECRET
    ) == {"logs": {"observed_at": timestamp}}
    assert verify_evidence_attestations(
        {"logs": source + " altered", "diagnostics": "", "cli": ""},
        attestations, TEST_SECRET
    ) == {}


def test_attestation_rejects_wrong_secret_and_stale_timestamp():
    source = "ERROR: upstream request timed out"
    old = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    assert verify_evidence_attestations(
        {"logs": source}, {"logs": _attestation("logs", source)},
        "wrong-secret-that-is-long-enough-to-be-valid-32"
    ) == {}
    assert verify_evidence_attestations(
        {"logs": source}, {"logs": _attestation("logs", source, old)},
        TEST_SECRET
    ) == {}


def test_handler_returns_confidence_only_for_authenticated_fresh_evidence():
    finding = "ERROR: upstream request timed out"
    source = "ERROR: upstream request timed out"
    with patch.object(lambda_function, "load_evidence_attestation_secret", return_value=TEST_SECRET):
        with patch.object(lambda_function, "call_bedrock", return_value=_model_result(finding)):
            response = lambda_function.lambda_handler(_event(
                finding, evidence_attestations={"logs": _attestation("logs", source)}
            ), None)
    assert response["statusCode"] == 200
    payload = json.loads(response["body"])
    assert payload["finding_confidence"][0]["classification"] == "CONFIRMED"


def test_handler_rejects_stale_signed_confirmed_finding():
    finding = "ERROR: upstream request timed out"
    source = "ERROR: upstream request timed out"
    old = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    with patch.object(lambda_function, "load_evidence_attestation_secret", return_value=TEST_SECRET):
        with patch.object(lambda_function, "call_bedrock", return_value=_model_result(finding)):
            response = lambda_function.lambda_handler(_event(
                finding, evidence_attestations={"logs": _attestation("logs", source, old)}
            ), None)
    assert response["statusCode"] == 502


def test_handler_rejects_finding_with_explicit_fresh_contradiction():
    finding = "Instance status check failed"
    source = "Instance status check failed. Instance status check passed."
    with patch.object(lambda_function, "load_evidence_attestation_secret", return_value=TEST_SECRET):
        with patch.object(lambda_function, "call_bedrock", return_value=_model_result(finding)):
            response = lambda_function.lambda_handler(_event(
                finding,
                logs=source,
                evidence_attestations={"logs": _attestation("logs", source)},
                contradictory_evidence=[{
                    "finding": finding, "source": "logs",
                    "quote": "Instance status check passed."
                }]
            ), None)
    assert response["statusCode"] == 502


def test_handler_fails_closed_when_attestation_secret_is_not_configured():
    finding = "ERROR: upstream request timed out"
    with patch.object(lambda_function, "load_evidence_attestation_secret", return_value=""):
        with patch.object(lambda_function, "call_bedrock", return_value=_model_result(finding)):
            response = lambda_function.lambda_handler(_event(finding), None)
    assert response["statusCode"] == 503


def test_handler_rejects_malformed_attestation():
    finding = "ERROR: upstream request timed out"
    with patch.object(lambda_function, "load_evidence_attestation_secret", return_value=TEST_SECRET):
        with patch.object(lambda_function, "call_bedrock", return_value=_model_result(finding)):
            response = lambda_function.lambda_handler(_event(
                finding, evidence_attestations={"logs": {"timestamp": "not-the-contract"}}
            ), None)
    assert response["statusCode"] == 400



def test_collector_output_is_accepted_by_correlation_handler_end_to_end():
    now = datetime.now(timezone.utc)
    source_text = "ERROR: upstream request timed out"
    logs_client = MagicMock()
    logs_client.get_paginator.return_value.paginate.return_value = [
        {"events": [{"message": source_text}]}
    ]
    secrets_client = MagicMock()
    secrets_client.get_secret_value.return_value = {"SecretString": TEST_SECRET}
    request = {
        "incident": "API request timeout investigation",
        "log_group_names": ["/aws/lambda/nonprod-api"],
        "start_time_ms": int((now - timedelta(minutes=5)).timestamp() * 1000),
        "end_time_ms": int(now.timestamp() * 1000),
        "max_events": 10,
    }
    with patch.dict(os.environ, {
        "EVIDENCE_LOG_GROUP_ALLOWLIST": "/aws/lambda/nonprod-api",
        "EVIDENCE_ATTESTATION_SECRET_ARN": "arn:aws:secretsmanager:ap-south-1:123456789012:secret:test",
    }):
        producer_payload = collect_and_attest(
            request, logs_client=logs_client, secrets_client=secrets_client, now=now
        )
    finding = source_text
    with patch.object(lambda_function, "load_evidence_attestation_secret", return_value=TEST_SECRET):
        with patch.object(lambda_function, "call_bedrock", return_value=_model_result(finding)):
            response = lambda_function.lambda_handler(
                {"body": json.dumps(producer_payload)}, None
            )
    assert response["statusCode"] == 200
    result = json.loads(response["body"])
    assert result["finding_confidence"][0]["classification"] == "CONFIRMED"


def test_collector_output_tampering_is_rejected_by_correlation_handler():
    now = datetime.now(timezone.utc)
    source_text = "ERROR: upstream request timed out"
    logs_client = MagicMock()
    logs_client.get_paginator.return_value.paginate.return_value = [
        {"events": [{"message": source_text}]}
    ]
    secrets_client = MagicMock()
    secrets_client.get_secret_value.return_value = {"SecretString": TEST_SECRET}
    request = {
        "incident": "API request timeout investigation",
        "log_group_names": ["/aws/lambda/nonprod-api"],
        "start_time_ms": int((now - timedelta(minutes=5)).timestamp() * 1000),
        "end_time_ms": int(now.timestamp() * 1000),
    }
    with patch.dict(os.environ, {
        "EVIDENCE_LOG_GROUP_ALLOWLIST": "/aws/lambda/nonprod-api",
        "EVIDENCE_ATTESTATION_SECRET_ARN": "arn:aws:secretsmanager:ap-south-1:123456789012:secret:test",
    }):
        producer_payload = collect_and_attest(
            request, logs_client=logs_client, secrets_client=secrets_client, now=now
        )
    producer_payload["logs"] += " tampered"
    with patch.object(lambda_function, "load_evidence_attestation_secret", return_value=TEST_SECRET):
        with patch.object(lambda_function, "call_bedrock", return_value=_model_result(source_text)):
            response = lambda_function.lambda_handler(
                {"body": json.dumps(producer_payload)}, None
            )
    assert response["statusCode"] == 502



class TestCollectorCorrelationE2E(unittest.TestCase):
    def _collect(self):
        now = datetime.now(timezone.utc)
        source_text = "ERROR: upstream request timed out"
        logs_client = MagicMock()
        logs_client.get_paginator.return_value.paginate.return_value = [
            {"events": [{"message": source_text}]}
        ]
        secrets_client = MagicMock()
        secrets_client.get_secret_value.return_value = {"SecretString": TEST_SECRET}
        request = {
            "incident": "API request timeout investigation",
            "log_group_names": ["/aws/lambda/nonprod-api"],
            "start_time_ms": int((now - timedelta(minutes=5)).timestamp() * 1000),
            "end_time_ms": int(now.timestamp() * 1000),
            "max_events": 10,
        }
        with patch.dict(os.environ, {
            "EVIDENCE_LOG_GROUP_ALLOWLIST": "/aws/lambda/nonprod-api",
            "EVIDENCE_ATTESTATION_SECRET_ARN": "arn:aws:secretsmanager:ap-south-1:123456789012:secret:test",
        }):
            payload = collect_and_attest(
                request, logs_client=logs_client, secrets_client=secrets_client, now=now
            )
        return payload, source_text

    def test_valid_collector_payload_is_accepted_by_correlation_handler(self):
        payload, source_text = self._collect()
        with patch.object(lambda_function, "load_evidence_attestation_secret", return_value=TEST_SECRET):
            with patch.object(lambda_function, "call_bedrock", return_value=_model_result(source_text)):
                response = lambda_function.lambda_handler({"body": json.dumps(payload)}, None)
        self.assertEqual(response["statusCode"], 200)
        result = json.loads(response["body"])
        self.assertEqual(result["finding_confidence"][0]["classification"], "CONFIRMED")

    def test_tampered_collector_payload_is_rejected_by_correlation_handler(self):
        payload, source_text = self._collect()
        payload["logs"] += " tampered"
        with patch.object(lambda_function, "load_evidence_attestation_secret", return_value=TEST_SECRET):
            with patch.object(lambda_function, "call_bedrock", return_value=_model_result(source_text)):
                response = lambda_function.lambda_handler({"body": json.dumps(payload)}, None)
        self.assertEqual(response["statusCode"], 502)
