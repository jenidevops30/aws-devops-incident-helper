"""Controlled handler-level regression test for Phase 3.9.17.

Bedrock is mocked so the test deterministically exercises the production
lambda_handler filtering and validation path without calling AWS or executing
any suggested command.
"""
import contextlib
import io
import json
import unittest
from unittest.mock import patch

import lambda_function


class TestPhase3917ControlledFiltering(unittest.TestCase):
    def test_handler_filters_unsafe_and_malformed_suggestions_and_logs_counts(self):
        model_response = {
            "summary": "The supplied evidence is insufficient to establish a root cause.",
            "severity": "Unknown",
            "evidence_relationships": [],
            "confirmed_findings": [],
            "probable_findings": [],
            "possible_findings": ["Intermittent upstream or target health issue."],
            "unknowns": ["No logs, metrics, or resource identifiers were supplied."],
            "recommended_checks": ["Review load balancer and target health metrics."],
            "troubleshooting_steps": ["Collect timestamped application and load balancer evidence."],
            "safe_cli_commands": [
                {
                    "command": "aws ec2 describe-instances --region ap-south-1",
                    "description": "Read instance metadata.",
                    "purpose": "Check instance state.",
                    "risk": "READ_ONLY",
                },
                {
                    "command": "aws ec2 terminate-instances --instance-ids i-0123456789abcdef0",
                    "description": "Unsafe destructive suggestion.",
                    "purpose": "Must be rejected.",
                    "risk": "READ_ONLY",
                },
                {
                    "command": "aws ec2 describe-instances --region ap-south-1 && echo unsafe",
                    "description": "Shell command chaining.",
                    "purpose": "Must be rejected.",
                    "risk": "READ_ONLY",
                },
                {
                    "command": "aws logs tail /aws/lambda/example",
                    "description": "Malformed legacy shape.",
                    "purpose": "Missing required risk field.",
                },
            ],
            "next_actions": ["Collect relevant logs and metrics before asserting a cause."],
        }
        event = {
            "body": json.dumps({
                "action": "generate_incident_correlation",
                "incident": "Intermittent HTTP 502 responses; no logs or metrics supplied.",
            })
        }
        captured = io.StringIO()

        with patch.object(lambda_function, "call_bedrock", return_value=model_response):
            with contextlib.redirect_stdout(captured):
                response = lambda_function.lambda_handler(event, None)

        self.assertEqual(response["statusCode"], 200, response["body"])
        body = json.loads(response["body"])
        self.assertEqual(
            body["safe_cli_commands"],
            [{
                "command": "aws ec2 describe-instances --region ap-south-1",
                "description": "Read instance metadata.",
                "purpose": "Check instance state.",
                "risk": "READ_ONLY",
            }],
        )
        self.assertEqual(body["confirmed_findings"], [])

        diagnostic_lines = [
            line for line in captured.getvalue().splitlines()
            if '"event": "correlation_cli_suggestions_filtered"' in line
        ]
        self.assertEqual(len(diagnostic_lines), 1)
        diagnostic = json.loads(diagnostic_lines[0])
        self.assertEqual(diagnostic["rejected_count"], 3)
        self.assertEqual(diagnostic["accepted_count"], 1)
        self.assertNotIn("terminate-instances", diagnostic_lines[0])
        self.assertNotIn("echo unsafe", diagnostic_lines[0])


if __name__ == "__main__":
    unittest.main()
