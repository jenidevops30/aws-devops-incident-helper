"""Phase 3.9.19B incident-action diagnostic coverage.

Synthetic model outputs are injected through a mocked Bedrock boundary.
These tests never call AWS or execute diagnostic commands.
"""
import json
from unittest.mock import patch

import pytest

import lambda_function


def _valid_incident_response():
    return {
        "severity": "HIGH",
        "summary": "Synthetic incident summary.",
        "likely_causes": ["Synthetic dependency issue."],
        "recommended_checks": ["Review target health."],
        "troubleshooting_steps": ["Inspect service health metrics."],
        "remediation": ["Operator review required."],
        "aws_commands": [
            "aws ec2 describe-instances --instance-ids i-0123456789abcdef0"
        ],
    }


def _event():
    return {
        "body": json.dumps({
            "action": "incident",
            "incident": "Synthetic service degradation."
        })
    }


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (
            lambda result: result.pop("summary"),
            {"field": "summary", "reason": "missing_required_field"},
        ),
        (
            lambda result: result.update({
                "unexpected_model_field": "SYNTHETIC_PRIVATE_CONTENT"
            }),
            {"field": "unexpected_model_field", "reason": "unexpected_field"},
        ),
        (
            lambda result: result.update({"severity": "SYNTHETIC_INVALID"}),
            {"field": "severity", "reason": "invalid_enum"},
        ),
        (
            lambda result: result.update({"likely_causes": {"private": "value"}}),
            {"field": "likely_causes", "reason": "wrong_type", "observed_type": "dict"},
        ),
        (
            lambda result: result.update({"summary": "   "}),
            {"field": "summary", "reason": "empty_or_whitespace_text"},
        ),
        (
            lambda result: result.update({"recommended_checks": [""]}),
            {"field": "recommended_checks", "reason": "list_item_wrong_type_or_empty", "index": 0},
        ),
        (
            lambda result: result.update({
                "aws_commands": [
                    "aws ec2 terminate-instances --instance-ids i-0123456789abcdef0"
                ]
            }),
            {
                "field": "aws_commands",
                "reason": "command_not_allowlisted_or_not_read_only",
                "index": 0,
            },
        ),
        (
            lambda result: result.update({
                "aws_commands": [{"command": "aws ec2 describe-instances"}]
            }),
            {"field": "aws_commands", "reason": "command_item_keys_mismatch", "index": 0},
        ),
        (
            lambda result: result.update({
                "aws_commands": [{
                    "command": "aws ec2 describe-instances",
                    "description": "Read-only check",
                    "purpose": "Collect evidence",
                    "risk": "MUTATING",
                }]
            }),
            {"field": "aws_commands", "reason": "command_risk_not_read_only", "index": 0},
        ),
    ],
)
def test_incident_action_reports_precise_safe_diagnostic(mutate, expected):
    result = _valid_incident_response()
    mutate(result)

    failure = lambda_function.describe_model_response_validation_failure("", result)

    assert failure == expected
    serialized = json.dumps(failure)
    assert "SYNTHETIC_PRIVATE_CONTENT" not in serialized
    assert "terminate-instances" not in serialized
    assert "i-0123456789abcdef0" not in serialized


@pytest.mark.parametrize(
    "mutate",
    [
        lambda result: result.pop("summary"),
        lambda result: result.update({"unexpected": "SYNTHETIC_PRIVATE_CONTENT"}),
        lambda result: result.update({"severity": "SYNTHETIC_INVALID"}),
        lambda result: result.update({"likely_causes": {"private": "SYNTHETIC_CONTENT"}}),
        lambda result: result.update({
            "aws_commands": [
                "aws ec2 terminate-instances --instance-ids i-0123456789abcdef0"
            ]
        }),
    ],
)
def test_incident_action_invalid_response_fails_closed_without_leaking_values(
    mutate, capsys
):
    result = _valid_incident_response()
    mutate(result)

    with patch.object(lambda_function, "call_bedrock", return_value=result):
        response = lambda_function.lambda_handler(_event(), None)

    assert response["statusCode"] == 502
    assert json.loads(response["body"]) == {
        "error": "The analysis service returned an invalid response. Please retry."
    }

    logged = capsys.readouterr().out
    assert '"event": "model_response_schema_validation_failed"' in logged
    assert '"action": "incident"' in logged
    assert '"validation_failure":' in logged
    assert "SYNTHETIC_PRIVATE_CONTENT" not in logged
    assert "SYNTHETIC_CONTENT" not in logged
    assert "SYNTHETIC_INVALID" not in logged
    assert "terminate-instances" not in logged
    assert "i-0123456789abcdef0" not in logged


def test_incident_action_valid_response_remains_successful():
    with patch.object(
        lambda_function, "call_bedrock", return_value=_valid_incident_response()
    ):
        response = lambda_function.lambda_handler(_event(), None)

    assert response["statusCode"] == 200
    body = json.loads(response["body"])
    assert body["severity"] == "HIGH"
    assert body["remediation_requires_operator_approval"] is True
    assert "Diagnostic commands are read-only suggestions." in body[
        "diagnostic_safety_note"
    ]
