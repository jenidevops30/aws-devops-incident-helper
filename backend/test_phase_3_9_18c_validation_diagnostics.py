"""Phase 3.9.18C safe model-response validation diagnostics regression tests."""
import json
from unittest.mock import patch

import pytest
import lambda_function


def _valid_default_response():
    return {
        "severity": "HIGH",
        "summary": "Synthetic incident summary.",
        "likely_causes": ["Synthetic cause."],
        "recommended_checks": ["Check target health."],
        "troubleshooting_steps": ["Review service health."],
        "remediation": ["Operator review required."],
        "aws_commands": ["aws ec2 describe-instances --instance-ids i-0123456789abcdef0"],
    }


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (lambda result: result.pop("summary"), {"field": "summary", "reason": "missing_required_field"}),
        (lambda result: result.update({"unexpected": "must not be logged"}), {"field": "unexpected", "reason": "unexpected_field"}),
        (lambda result: result.update({"severity": "SEVERE"}), {"field": "severity", "reason": "invalid_enum"}),
        (lambda result: result.update({"likely_causes": "not-a-list"}), {"field": "likely_causes", "reason": "wrong_type", "observed_type": "str"}),
        (lambda result: result.update({"aws_commands": ["aws ec2 terminate-instances --instance-ids i-0123456789abcdef0"]}), {"field": "aws_commands", "reason": "command_not_allowlisted_or_not_read_only", "index": 0}),
    ],
)
def test_default_action_diagnostics_are_safe_and_precise(mutate, expected):
    result = _valid_default_response()
    mutate(result)

    failure = lambda_function.describe_model_response_validation_failure("", result)

    assert failure == expected
    serialized = json.dumps(failure)
    assert "must not be logged" not in serialized
    assert "terminate-instances" not in serialized
    assert "i-0123456789abcdef0" not in serialized


@pytest.mark.parametrize(
    "mutate",
    [
        lambda result: result.pop("summary"),
        lambda result: result.update({"unexpected": "private model content"}),
        lambda result: result.update({"severity": "SEVERE"}),
        lambda result: result.update({"likely_causes": "not-a-list"}),
        lambda result: result.update({"aws_commands": ["aws ec2 terminate-instances --instance-ids i-0123456789abcdef0"]}),
    ],
)
def test_invalid_default_action_response_remains_http_502(mutate):
    result = _valid_default_response()
    mutate(result)
    event = {"body": json.dumps({"incident": "Synthetic service degradation."})}

    with patch.object(lambda_function, "call_bedrock", return_value=result):
        response = lambda_function.lambda_handler(event, None)

    assert response["statusCode"] == 502
    assert json.loads(response["body"]) == {
        "error": "The analysis service returned an invalid response. Please retry."
    }


def test_all_supported_actions_have_dedicated_schema_diagnostics():
    actions = {
        "": "aws_commands",
        "analyze_logs": "aws_commands",
        "generate_cli": "commands",
        "generate_runbook": "diagnostic_commands",
        "generate_incident_report": "diagnostic_commands",
        "generate_incident_correlation": "safe_cli_commands",
    }
    for action, command_field in actions.items():
        result = {"unexpected": "not logged"}
        failure = lambda_function.describe_model_response_validation_failure(action, result)
        assert failure["reason"] == "missing_required_field"
        assert failure["field"] != "$"
        assert command_field in (
            "aws_commands", "commands", "diagnostic_commands", "safe_cli_commands"
        )
