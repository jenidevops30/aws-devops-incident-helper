"""Phase 3.9.19 production model-response diagnostic observability tests.

All Bedrock responses are synthetic and mocked. These tests never call AWS.
"""
import json
from unittest.mock import patch

import lambda_function


def _valid_default_response():
    return {
        "severity": "HIGH",
        "summary": "Synthetic service degradation.",
        "likely_causes": ["Synthetic application dependency issue."],
        "recommended_checks": ["Review target health."],
        "troubleshooting_steps": ["Inspect service health metrics."],
        "remediation": ["Operator review required."],
        "aws_commands": [
            "aws ec2 describe-instances --instance-ids i-0123456789abcdef0"
        ],
    }


def _event():
    return {"body": json.dumps({"incident": "Synthetic service degradation."})}


def test_schema_failure_emits_safe_structured_diagnostic(capsys):
    result = _valid_default_response()
    result["unexpected_model_field"] = "DO_NOT_LOG_SYNTHETIC_PRIVATE_CONTENT"

    with patch.object(lambda_function, "call_bedrock", return_value=result):
        response = lambda_function.lambda_handler(_event(), None)

    assert response["statusCode"] == 502
    logged = capsys.readouterr().out
    assert '"event": "model_response_schema_validation_failed"' in logged
    assert '"action": "incident"' in logged
    assert '"field": "unexpected_model_field"' in logged
    assert '"reason": "unexpected_field"' in logged
    assert "DO_NOT_LOG_SYNTHETIC_PRIVATE_CONTENT" not in logged
    assert "Synthetic service degradation." not in logged
    assert "i-0123456789abcdef0" not in logged


def test_invalid_severity_is_identified_without_logging_model_value(capsys):
    result = _valid_default_response()
    result["severity"] = "SYNTHETIC_INVALID_SEVERITY"

    with patch.object(lambda_function, "call_bedrock", return_value=result):
        response = lambda_function.lambda_handler(_event(), None)

    assert response["statusCode"] == 502
    logged = capsys.readouterr().out
    assert '"field": "severity"' in logged
    assert '"reason": "invalid_enum"' in logged
    assert "SYNTHETIC_INVALID_SEVERITY" not in logged


def test_wrong_field_type_is_identified_and_fail_closed(capsys):
    result = _valid_default_response()
    result["likely_causes"] = {"private": "SYNTHETIC_CONTENT"}

    with patch.object(lambda_function, "call_bedrock", return_value=result):
        response = lambda_function.lambda_handler(_event(), None)

    assert response["statusCode"] == 502
    logged = capsys.readouterr().out
    assert '"field": "likely_causes"' in logged
    assert '"reason": "wrong_type"' in logged
    assert '"observed_type": "dict"' in logged
    assert "SYNTHETIC_CONTENT" not in logged


def test_missing_required_field_is_identified_and_fail_closed(capsys):
    result = _valid_default_response()
    del result["summary"]

    with patch.object(lambda_function, "call_bedrock", return_value=result):
        response = lambda_function.lambda_handler(_event(), None)

    assert response["statusCode"] == 502
    logged = capsys.readouterr().out
    assert '"field": "summary"' in logged
    assert '"reason": "missing_required_field"' in logged


def test_malformed_bedrock_json_returns_controlled_502():
    with patch.object(
        lambda_function,
        "call_bedrock",
        side_effect=lambda_function.ModelResponseError(
            "Bedrock returned an invalid JSON response."
        ),
    ):
        response = lambda_function.lambda_handler(_event(), None)

    assert response["statusCode"] == 502
    assert json.loads(response["body"]) == {
        "error": "Bedrock returned an invalid JSON response."
    }


def test_valid_synthetic_response_still_returns_200():
    with patch.object(
        lambda_function, "call_bedrock", return_value=_valid_default_response()
    ):
        response = lambda_function.lambda_handler(_event(), None)

    assert response["statusCode"] == 200
    body = json.loads(response["body"])
    assert body["severity"] == "HIGH"
    assert body["remediation_requires_operator_approval"] is True
    assert "Diagnostic commands are read-only suggestions." in body[
        "diagnostic_safety_note"
    ]
