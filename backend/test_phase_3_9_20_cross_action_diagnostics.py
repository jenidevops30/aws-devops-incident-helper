"""Phase 3.9.20 cross-action diagnostic consistency tests.

All model responses are synthetic and Bedrock is mocked. These tests do not
call AWS services or execute diagnostic commands.
"""
import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import lambda_function


class TestCrossActionDiagnosticConsistency(unittest.TestCase):
    def _cases(self):
        return [
            ("", {"incident": "Synthetic Lambda timeout incident."}, "incident"),
            ("analyze_logs", {
                "action": "analyze_logs",
                "logs": "Synthetic log line: Task timed out after 30 seconds.",
            }, "analyze_logs"),
            ("generate_cli", {
                "action": "generate_cli",
                "service": "Lambda",
                "incident": "Synthetic Lambda timeout incident.",
            }, "generate_cli"),
            ("generate_runbook", {
                "action": "generate_runbook",
                "title": "Synthetic Lambda timeout",
                "service": "Lambda",
                "severity": "High",
                "description": "Synthetic timeout description.",
            }, "generate_runbook"),
            ("generate_incident_report", {
                "action": "generate_incident_report",
                "title": "Synthetic Lambda timeout",
                "severity": "Unknown",
                "description": "Synthetic timeout description.",
            }, "generate_incident_report"),
            ("generate_incident_correlation", {
                "action": "generate_incident_correlation",
                "incident": "Synthetic Lambda timeout incident.",
            }, "generate_incident_correlation"),
        ]

    def test_all_supported_actions_return_consistent_safe_failure_metadata(self):
        for action, payload, log_action in self._cases():
            with self.subTest(action=action or "incident"):
                # Deliberately invalid model output containing a secret marker.
                invalid_result = {
                    "unexpected_model_field": "SYNTHETIC_PRIVATE_MODEL_CONTENT"
                }
                output = io.StringIO()
                event = {"body": json.dumps(payload)}

                with patch.object(
                    lambda_function, "call_bedrock", return_value=invalid_result
                ):
                    with redirect_stdout(output):
                        response = lambda_function.lambda_handler(event, None)

                self.assertEqual(response["statusCode"], 502)
                self.assertEqual(
                    json.loads(response["body"]),
                    {
                        "error": (
                            "The analysis service returned an invalid response. "
                            "Please retry."
                        )
                    },
                )

                logged = output.getvalue()
                diagnostic_events = [
                    line for line in logged.splitlines()
                    if '"event": "model_response_schema_validation_failed"' in line
                ]
                self.assertEqual(len(diagnostic_events), 1)
                diagnostic = json.loads(diagnostic_events[0])
                self.assertEqual(diagnostic["action"], log_action)
                expected_missing_fields = {
                    "": "aws_commands",
                    "analyze_logs": "aws_commands",
                    "generate_cli": "commands",
                    "generate_runbook": "diagnostic_commands",
                    "generate_incident_report": "diagnostic_commands",
                    "generate_incident_correlation": "confirmed_findings",
                }
                self.assertEqual(
                    diagnostic["validation_failure"],
                    {
                        "field": expected_missing_fields[action],
                        "reason": "missing_required_field",
                    },
                )
                self.assertEqual(
                    diagnostic["response_shape"],
                    {"unexpected_model_field": "str"},
                )
                self.assertNotIn("SYNTHETIC_PRIVATE_MODEL_CONTENT", logged)
                self.assertNotIn("SYNTHETIC_PRIVATE_MODEL_CONTENT", response["body"])

    def test_correlation_prompt_requires_verbatim_source_backed_confirmed_findings(self):
        prompt = lambda_function.build_correlation_prompt(
            "Synthetic incident",
            "Synthetic log evidence",
            "Synthetic diagnostics",
            "Synthetic CLI output",
            "Previous context must not prove findings",
            "Runbook context must not prove findings",
        )
        self.assertIn("exact, contiguous, verbatim substring", prompt)
        self.assertIn("return an empty confirmed_findings array", prompt)
        self.assertIn("Never use incident description, previous incident context, or runbook context as proof", prompt)

    def test_diagnostic_failure_shape_is_stable_for_non_object_outputs(self):
        for action, _, log_action in self._cases():
            with self.subTest(action=action or "incident"):
                failure = lambda_function.describe_model_response_validation_failure(
                    action, ["SYNTHETIC_PRIVATE_MODEL_CONTENT"]
                )
                self.assertEqual(
                    failure,
                    {
                        "field": "$",
                        "reason": "wrong_top_level_type",
                        "observed_type": "list",
                    },
                )

    def test_unknown_action_is_reported_without_model_content(self):
        failure = lambda_function.describe_model_response_validation_failure(
            "unsupported_action", {"private": "SYNTHETIC_PRIVATE_MODEL_CONTENT"}
        )
        self.assertEqual(
            failure,
            {"field": "$", "reason": "unsupported_action"},
        )
        self.assertNotIn("SYNTHETIC_PRIVATE_MODEL_CONTENT", json.dumps(failure))


if __name__ == "__main__":
    unittest.main()
