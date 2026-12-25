import json
from datetime import datetime, timezone, timedelta
from unittest.mock import patch

import lambda_function
from evidence_confidence import classify_correlation_findings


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


def _fresh_timestamp():
    return datetime.now(timezone.utc).isoformat()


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


def test_handler_returns_confidence_for_fresh_supported_finding():
    finding = "ERROR: upstream request timed out"
    with patch.object(lambda_function, "call_bedrock", return_value=_model_result(finding)):
        response = lambda_function.lambda_handler(_event(
            finding, evidence_metadata={"logs": {"observed_at": _fresh_timestamp()}}
        ), None)
    assert response["statusCode"] == 200
    payload = json.loads(response["body"])
    assert payload["finding_confidence"][0]["classification"] == "CONFIRMED"


def test_handler_rejects_stale_confirmed_finding():
    finding = "ERROR: upstream request timed out"
    old = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    with patch.object(lambda_function, "call_bedrock", return_value=_model_result(finding)):
        response = lambda_function.lambda_handler(_event(
            finding, evidence_metadata={"logs": {"observed_at": old}}
        ), None)
    assert response["statusCode"] == 502


def test_handler_rejects_finding_with_explicit_contradiction():
    finding = "Instance status check failed"
    with patch.object(lambda_function, "call_bedrock", return_value=_model_result(finding)):
        response = lambda_function.lambda_handler(_event(
            finding,
            logs="Instance status check failed. Instance status check passed.",
            evidence_metadata={"logs": {"observed_at": _fresh_timestamp()}},
            contradictory_evidence=[{
                "finding": finding, "source": "logs",
                "quote": "Instance status check passed."
            }]
        ), None)
    assert response["statusCode"] == 502


def test_handler_rejects_malformed_evidence_metadata():
    finding = "ERROR: upstream request timed out"
    with patch.object(lambda_function, "call_bedrock", return_value=_model_result(finding)):
        response = lambda_function.lambda_handler(_event(
            finding, evidence_metadata={"logs": {"timestamp": "not-the-contract"}}
        ), None)
    assert response["statusCode"] == 400
