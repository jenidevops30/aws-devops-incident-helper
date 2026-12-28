"""Phase 3.9.19B incident-action diagnostic coverage.

Synthetic model outputs are injected through a mocked Bedrock boundary.
These tests never call AWS or execute diagnostic commands.
"""
import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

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
    # The default incident action is represented by an omitted/empty action.
    # "incident" is the log label, not an accepted request action value.
    return {"body": json.dumps({"incident": "Synthetic service degradation."})}


class TestIncidentActionDiagnostics(unittest.TestCase):
    def test_incident_action_reports_precise_safe_diagnostics(self):
        cases = [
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
        ]

        for mutate, expected in cases:
            with self.subTest(expected=expected):
                result = _valid_incident_response()
                mutate(result)
                failure = lambda_function.describe_model_response_validation_failure("", result)
                self.assertEqual(failure, expected)
                serialized = json.dumps(failure)
                self.assertNotIn("SYNTHETIC_PRIVATE_CONTENT", serialized)
                self.assertNotIn("terminate-instances", serialized)
                self.assertNotIn("i-0123456789abcdef0", serialized)

    def test_invalid_incident_responses_fail_closed_without_leaking_values(self):
        mutations = [
            lambda result: result.pop("summary"),
            lambda result: result.update({"unexpected": "SYNTHETIC_PRIVATE_CONTENT"}),
            lambda result: result.update({"severity": "SYNTHETIC_INVALID"}),
            lambda result: result.update({"likely_causes": {"private": "SYNTHETIC_CONTENT"}}),
            lambda result: result.update({
                "aws_commands": [
                    "aws ec2 terminate-instances --instance-ids i-0123456789abcdef0"
                ]
            }),
        ]

        for mutate in mutations:
            with self.subTest(mutation=mutate):
                result = _valid_incident_response()
                mutate(result)
                output = io.StringIO()
                with patch.object(lambda_function, "call_bedrock", return_value=result):
                    with redirect_stdout(output):
                        response = lambda_function.lambda_handler(_event(), None)

                self.assertEqual(response["statusCode"], 502)
                self.assertEqual(json.loads(response["body"]), {
                    "error": "The analysis service returned an invalid response. Please retry."
                })
                logged = output.getvalue()
                self.assertIn('"event": "model_response_schema_validation_failed"', logged)
                self.assertIn('"action": "incident"', logged)
                self.assertIn('"validation_failure":', logged)
                for sensitive in (
                    "SYNTHETIC_PRIVATE_CONTENT",
                    "SYNTHETIC_CONTENT",
                    "SYNTHETIC_INVALID",
                    "terminate-instances",
                    "i-0123456789abcdef0",
                ):
                    self.assertNotIn(sensitive, logged)

    def test_valid_incident_response_remains_successful(self):
        with patch.object(
            lambda_function, "call_bedrock", return_value=_valid_incident_response()
        ):
            response = lambda_function.lambda_handler(_event(), None)

        self.assertEqual(response["statusCode"], 200)
        body = json.loads(response["body"])
        self.assertEqual(body["severity"], "HIGH")
        self.assertTrue(body["remediation_requires_operator_approval"])
        self.assertIn(
            "Diagnostic commands are read-only suggestions.",
            body["diagnostic_safety_note"],
        )


if __name__ == "__main__":
    unittest.main()
