import json
import os
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")
os.environ.setdefault("AWS_DEFAULT_REGION", "ap-south-1")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import lambda_function


class TestPhase3923ModelResponseCompatibility(unittest.TestCase):
    def test_default_prompt_documents_exact_allowlist_and_fail_closed_fallback(self):
        prompt = lambda_function.build_prompt("EC2 application returns HTTP 5xx")
        self.assertIn("Allowed service/operation pairs and allowed options", prompt)
        self.assertIn("aws ec2 describe-instances", prompt)
        self.assertIn("--instance-ids", prompt)
        self.assertIn("An empty aws_commands array is valid", prompt)
        self.assertIn("Do not invent IDs", prompt)
        self.assertIn("aws ec2 stop-instances", prompt)

    def test_validator_accepts_allowlisted_read_only_command(self):
        payload = {
            "severity": "HIGH",
            "summary": "EC2 instance health needs inspection.",
            "likely_causes": ["Instance health issue"],
            "recommended_checks": ["Review instance status checks"],
            "troubleshooting_steps": ["Inspect instance state"],
            "remediation": ["Operator review required"],
            "aws_commands": [
                "aws ec2 describe-instances --region ap-south-1"
            ],
        }
        self.assertTrue(lambda_function.validate_model_response("", payload))

    def test_validator_rejects_unsupported_operation(self):
        payload = {
            "severity": "HIGH",
            "summary": "Inspect EC2.",
            "likely_causes": ["Unknown"],
            "recommended_checks": ["Review state"],
            "troubleshooting_steps": ["Inspect"],
            "remediation": ["Operator review"],
            "aws_commands": [
                "aws ec2 describe-future-things --region ap-south-1"
            ],
        }
        self.assertFalse(lambda_function.validate_model_response("", payload))

    def test_validator_rejects_unlisted_argument(self):
        payload = {
            "severity": "HIGH",
            "summary": "Inspect EC2.",
            "likely_causes": ["Unknown"],
            "recommended_checks": ["Review state"],
            "troubleshooting_steps": ["Inspect"],
            "remediation": ["Operator review"],
            "aws_commands": [
                "aws ec2 describe-instances --output-file result.txt"
            ],
        }
        self.assertFalse(lambda_function.validate_model_response("", payload))

    def test_validator_rejects_shell_chaining_and_mutation(self):
        rejected = [
            "aws ec2 describe-instances | jq .",
            "aws ec2 describe-instances --region ap-south-1; aws ec2 stop-instances --instance-ids i-123",
            "aws ec2 stop-instances --instance-ids i-123",
            "aws ec2 describe-instances -i i-123",
        ]
        for command in rejected:
            with self.subTest(command=command):
                self.assertFalse(lambda_function.is_read_only_aws_command(command))

    def test_handler_fails_closed_when_model_returns_unsupported_command(self):
        invalid_response = {
            "severity": "HIGH",
            "summary": "EC2 application returns HTTP 5xx.",
            "likely_causes": ["Possible instance health issue"],
            "recommended_checks": ["Review instance status"],
            "troubleshooting_steps": ["Inspect instance health"],
            "remediation": ["Operator review required"],
            "aws_commands": [
                "aws ec2 describe-instances --output-file result.txt"
            ],
        }
        with patch.object(lambda_function, "bedrock") as bedrock:
            bedrock.converse.return_value = {
                "output": {
                    "message": {
                        "content": [{"text": json.dumps(invalid_response)}]
                    }
                }
            }
            response = lambda_function.lambda_handler(
                {"body": json.dumps({"incident": "EC2 application returns HTTP 5xx"})},
                None,
            )
        self.assertEqual(response["statusCode"], 502)
        self.assertIn("invalid response", json.loads(response["body"])["error"].lower())


if __name__ == "__main__":
    unittest.main()
