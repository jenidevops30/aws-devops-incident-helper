"""Phase 3.9.18B.2 expanded handler-boundary runtime validation.

Bedrock and Secrets Manager are mocked. These tests exercise fail-closed
contracts without invoking AWS APIs, executing CLI commands, or modifying
cloud resources.
"""
import json
from unittest.mock import patch

import lambda_function
from test_confidence_integration import (
    TEST_SECRET,
    _attestation,
    _event,
    _model_result,
)


def _body(response):
    return json.loads(response["body"])


def test_correlation_rejects_non_string_confirmed_finding():
    result = _model_result("ERROR: upstream request timed out")
    result["confirmed_findings"] = [{"finding": "untrusted object"}]

    with patch.object(lambda_function, "call_bedrock", return_value=result):
        response = lambda_function.lambda_handler(_event("incident"), None)

    assert response["statusCode"] == 502
    assert _body(response)["error"] == (
        "The analysis service returned an invalid response. Please retry."
    )


def test_correlation_rejects_malformed_safe_cli_command_item():
    result = _model_result("ERROR: upstream request timed out")
    result["safe_cli_commands"] = [
        {
            "command": "aws ec2 terminate-instances --instance-ids i-1234567890abcdef0",
            "description": "Unsafe command",
            "purpose": "Must be rejected",
            "risk": "READ_ONLY",
        }
    ]

    with patch.object(lambda_function, "call_bedrock", return_value=result):
        response = lambda_function.lambda_handler(_event("incident"), None)

    assert response["statusCode"] == 502
    assert _body(response)["error"] == (
        "The analysis service returned an invalid response. Please retry."
    )


def test_correlation_rejects_attestation_for_unknown_source():
    finding = "ERROR: upstream request timed out"
    event = _event(
        finding,
        evidence_attestations={
            "untrusted_source": _attestation("logs", finding)
        },
    )

    with patch.object(lambda_function, "call_bedrock", return_value=_model_result(finding)):
        response = lambda_function.lambda_handler(event, None)

    assert response["statusCode"] == 400
    assert "Each evidence attestation" in _body(response)["error"]


def test_correlation_rejects_malformed_contradictory_evidence_record():
    finding = "ERROR: upstream request timed out"
    event = _event(
        finding,
        contradictory_evidence=[
            {"finding": finding, "source": "logs", "quote": ""}
        ],
    )

    with patch.object(lambda_function, "call_bedrock", return_value=_model_result(finding)):
        response = lambda_function.lambda_handler(event, None)

    assert response["statusCode"] == 400
    assert "Contradictory evidence records" in _body(response)["error"]


def test_correlation_returns_503_when_secret_retrieval_raises():
    finding = "ERROR: upstream request timed out"
    source = finding
    event = _event(
        finding,
        evidence_attestations={"logs": _attestation("logs", source)},
    )

    with patch.object(lambda_function, "call_bedrock", return_value=_model_result(finding)):
        with patch.object(
            lambda_function,
            "load_evidence_attestation_secret",
            side_effect=RuntimeError("mock secret backend failure"),
        ):
            response = lambda_function.lambda_handler(event, None)

    assert response["statusCode"] == 503
    assert _body(response) == {
        "error": "Authenticated evidence verification is temporarily unavailable."
    }


def test_generate_cli_rejects_state_changing_model_command():
    result = {
        "service": "EC2",
        "summary": "Instance diagnostic suggestions.",
        "commands": [
            "aws ec2 terminate-instances --instance-ids i-1234567890abcdef0"
        ],
        "safety_note": "Review commands before execution.",
    }
    event = {
        "body": json.dumps({
            "action": "generate_cli",
            "service": "EC2",
            "incident": "Investigate an unavailable instance.",
        })
    }

    with patch.object(lambda_function, "call_bedrock", return_value=result):
        response = lambda_function.lambda_handler(event, None)

    assert response["statusCode"] == 502
    assert _body(response)["error"] == (
        "The analysis service returned an invalid response. Please retry."
    )
