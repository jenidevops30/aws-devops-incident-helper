import json
import unittest
from unittest.mock import patch, MagicMock
import sys
import os

# Set dummy AWS credentials before importing boto3/lambda_function
os.environ["AWS_ACCESS_KEY_ID"] = "testing"
os.environ["AWS_SECRET_ACCESS_KEY"] = "testing"
os.environ["AWS_DEFAULT_REGION"] = "ap-south-1"

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lambda_function


class TestLambdaBackend(unittest.TestCase):

    def setUp(self):
        self.mock_incident_analysis = {
            "severity": "HIGH",
            "summary": "Lambda function execution timed out.",
            "likely_causes": [
                "Downstream API latency",
                "Database connection timeout",
                "Insufficient timeout configured"
            ],
            "recommended_checks": [
                "Check CloudWatch logs for execution duration",
                "Verify database security groups and connectivity"
            ],
            "troubleshooting_steps": [
                "Increase timeout temporarily to observe total execution time",
                "Profile database query times"
            ],
            "remediation": [
                "Increase Lambda timeout configuration",
                "Add database connection pooling"
            ],
            "aws_commands": [
                "aws lambda get-function-configuration --function-name my-function",
                "aws logs tail /aws/lambda/my-function"
            ]
        }

        self.mock_log_analysis = {
            "severity": "CRITICAL",
            "summary": "Lambda execution timed out after 30 seconds due to stalled downstream HTTP call.",
            "error_pattern": "Lambda Task Timeout",
            "evidence": [
                {
                    "quote": "2026-09-13T10:00:30.123Z Task timed out after 30.00 seconds",
                    "significance": "Demonstrates the function reached its maximum execution threshold."
                },
                {
                    "quote": "HTTPConnectionPool(host='api.internal', port=443): Read timed out.",
                    "significance": "Points directly to an unhandled timeout in the external dependency call."
                }
            ],
            "likely_causes": [
                "Downstream microservice latency",
                "Security group egress blocking VPC traffic",
                "NAT Gateway bottleneck"
            ],
            "recommended_checks": [
                "Verify downstream host latency from same subnet",
                "Check VPC Flow logs for REJECT status"
            ],
            "troubleshooting_steps": [
                "Inspect CloudWatch metric Duration for p99 latency trend",
                "Add explicit socket timeouts in python requests"
            ],
            "remediation": [
                "Configure a 5-second socket timeout in HTTP client",
                "Increase Lambda timeout to 60 seconds with dead letter queue"
            ],
            "aws_commands": [
                "aws lambda get-function-configuration --function-name processor-fn",
                "aws ec2 describe-security-groups --group-ids sg-0123456789abcdef0"
            ],
            "prevention": [
                "Implement circuit breaker pattern for external API dependencies",
                "Set up CloudWatch Alarm on Lambda Errors and Timeouts"
            ]
        }

    # ==========================================
    # 1. CORS Preflight Tests
    # ==========================================
    def test_options_preflight_rest_api(self):
        """OPTIONS preflight request (REST API / v1) returns 200 with CORS headers."""
        event = {"httpMethod": "OPTIONS"}
        res = lambda_function.lambda_handler(event, None)
        self.assertEqual(res["statusCode"], 200)
        self.assertEqual(res["headers"]["Access-Control-Allow-Origin"], "*")
        self.assertIn("OPTIONS", res["headers"].get("Access-Control-Allow-Methods", ""))

    def test_options_preflight_http_api_v2(self):
        """OPTIONS preflight request (HTTP API / v2) returns 200 with CORS headers."""
        event = {
            "requestContext": {
                "http": {
                    "method": "OPTIONS",
                    "path": "/analyze"
                }
            }
        }
        res = lambda_function.lambda_handler(event, None)
        self.assertEqual(res["statusCode"], 200)
        self.assertEqual(res["headers"]["Access-Control-Allow-Origin"], "*")

    # ==========================================
    # 2. Standard Incident Analysis Tests
    # ==========================================
    def test_missing_incident_returns_400(self):
        """Request without 'incident' field returns 400 Bad Request."""
        event = {"body": json.dumps({})}
        res = lambda_function.lambda_handler(event, None)
        self.assertEqual(res["statusCode"], 400)
        body = json.loads(res["body"])
        self.assertIn("incident", body["error"].lower())

    def test_empty_incident_returns_400(self):
        """Empty or whitespace-only incident returns 400 Bad Request."""
        event = {"body": json.dumps({"incident": "   "})}
        res = lambda_function.lambda_handler(event, None)
        self.assertEqual(res["statusCode"], 400)

    def test_incident_too_long_returns_400(self):
        """Incident exceeding 10,000 characters returns 400."""
        event = {"body": json.dumps({"incident": "A" * 10001})}
        res = lambda_function.lambda_handler(event, None)
        self.assertEqual(res["statusCode"], 400)
        body = json.loads(res["body"])
        self.assertIn("too long", body["error"].lower())

    def test_invalid_json_request_body_returns_400(self):
        """Malformed JSON in request body returns 400."""
        event = {"body": "{malformed json"}
        res = lambda_function.lambda_handler(event, None)
        self.assertEqual(res["statusCode"], 400)
        body = json.loads(res["body"])
        self.assertIn("Invalid JSON", body["error"])

    @patch.object(lambda_function, "bedrock")
    def test_successful_incident_analysis(self, mock_bedrock):
        """Valid incident calls Bedrock and returns structured JSON analysis."""
        mock_bedrock.converse.return_value = {
            "output": {
                "message": {
                    "content": [
                        {"text": json.dumps(self.mock_incident_analysis)}
                    ]
                }
            }
        }
        event = {
            "body": json.dumps({"incident": "Lambda function is timing out after 30 seconds"})
        }
        res = lambda_function.lambda_handler(event, None)
        self.assertEqual(res["statusCode"], 200)
        body = json.loads(res["body"])
        self.assertEqual(body["severity"], "HIGH")
        self.assertEqual(body["summary"], self.mock_incident_analysis["summary"])
        mock_bedrock.converse.assert_called_once()

    # ==========================================
    # 3. CloudWatch Log Analyzer Tests
    # ==========================================
    def test_missing_logs_field_returns_400(self):
        """Action 'analyze_logs' without 'logs' field returns 400."""
        event = {
            "body": json.dumps({"action": "analyze_logs"})
        }
        res = lambda_function.lambda_handler(event, None)
        self.assertEqual(res["statusCode"], 400)
        body = json.loads(res["body"])
        self.assertIn("logs", body["error"].lower())

    def test_empty_logs_returns_400(self):
        """Action 'analyze_logs' with empty whitespace logs returns 400."""
        event = {
            "body": json.dumps({"action": "analyze_logs", "logs": "   \n\t  "})
        }
        res = lambda_function.lambda_handler(event, None)
        self.assertEqual(res["statusCode"], 400)

    def test_oversized_logs_returns_400(self):
        """Action 'analyze_logs' exceeding 20,000 characters returns 400."""
        event = {
            "body": json.dumps({"action": "analyze_logs", "logs": "L" * 20001})
        }
        res = lambda_function.lambda_handler(event, None)
        self.assertEqual(res["statusCode"], 400)
        body = json.loads(res["body"])
        self.assertIn("20000", body["error"].replace(",", ""))

    @patch.object(lambda_function, "bedrock")
    def test_successful_log_analysis(self, mock_bedrock):
        """Valid CloudWatch logs call Bedrock and return 10-field structured analysis."""
        mock_bedrock.converse.return_value = {
            "output": {
                "message": {
                    "content": [
                        {"text": json.dumps(self.mock_log_analysis)}
                    ]
                }
            }
        }
        sample_logs = (
            "2026-09-13T10:00:00.000Z START RequestId: 11111111-2222-3333-4444-555555555555\n"
            "2026-09-13T10:00:30.123Z Task timed out after 30.00 seconds\n"
            "HTTPConnectionPool(host='api.internal', port=443): Read timed out.\n"
            "2026-09-13T10:00:30.124Z REPORT RequestId: 11111111 Duration: 30000.00 ms Memory Used: 128 MB"
        )
        event = {
            "body": json.dumps({"action": "analyze_logs", "logs": sample_logs})
        }
        res = lambda_function.lambda_handler(event, None)
        self.assertEqual(res["statusCode"], 200)
        body = json.loads(res["body"])
        self.assertEqual(body["severity"], "CRITICAL")
        self.assertEqual(body["error_pattern"], "Lambda Task Timeout")
        self.assertEqual(len(body["evidence"]), 2)
        self.assertIn("quote", body["evidence"][0])
        self.assertIn("significance", body["evidence"][0])
        self.assertIn("prevention", body)

    @patch.object(lambda_function, "bedrock")
    def test_log_analysis_with_markdown_fences(self, mock_bedrock):
        """Bedrock output wrapped in ```json markdown fences parses properly."""
        raw_text = f"```json\n{json.dumps(self.mock_log_analysis)}\n```"
        mock_bedrock.converse.return_value = {
            "output": {
                "message": {
                    "content": [
                        {"text": raw_text}
                    ]
                }
            }
        }
        event = {
            "body": json.dumps({
                "action": "analyze_logs",
                "logs": (
                    "HTTP 502 Bad Gateway from ALB\\n"
                    "2026-09-13T10:00:30.123Z Task timed out after 30.00 seconds\\n"
                    "HTTPConnectionPool(host='api.internal', port=443): Read timed out."
                )
            })
        }
        res = lambda_function.lambda_handler(event, None)
        self.assertEqual(res["statusCode"], 200)
        body = json.loads(res["body"])
        self.assertEqual(body["severity"], "CRITICAL")

    @patch.object(lambda_function, "bedrock")
    def test_bedrock_invalid_json_returns_502(self, mock_bedrock):
        """If Bedrock returns non-JSON text, return 502 Bad Gateway."""
        mock_bedrock.converse.return_value = {
            "output": {
                "message": {
                    "content": [
                        {"text": "I am an AI and cannot format JSON right now."}
                    ]
                }
            }
        }
        event = {
            "body": json.dumps({"action": "analyze_logs", "logs": "Some error logs"})
        }
        res = lambda_function.lambda_handler(event, None)
        self.assertEqual(res["statusCode"], 502)
        body = json.loads(res["body"])
        self.assertIn("Bedrock returned an invalid JSON response", body["error"])

    @patch.object(lambda_function, "bedrock")
    def test_bedrock_exception_returns_500(self, mock_bedrock):
        """If Bedrock raises an exception, return 500."""
        mock_bedrock.converse.side_effect = Exception("ThrottlingException: Rate exceeded")
        event = {
            "body": json.dumps({"action": "analyze_logs", "logs": "Fatal database crash"})
        }
        res = lambda_function.lambda_handler(event, None)
        self.assertEqual(res["statusCode"], 500)
        body = json.loads(res["body"])
        self.assertEqual(body["error"], "Unable to analyze the request right now. Please try again.")

    # -------------------------------------------------------------
    # CLI Diagnostic Generator Tests
    # -------------------------------------------------------------

    @patch.object(lambda_function, "bedrock")
    def test_generate_cli_success(self, mock_bedrock):
        """Valid CLI command generation returns 200 with structured commands and safety note."""
        mock_cli_response = {
            "service": "Lambda",
            "summary": "Commands to inspect Lambda function configuration, runtime logs, and execution limits.",
            "commands": [
                {
                    "command": "aws lambda get-function-configuration --function-name my-function --region ap-south-1",
                    "description": "Checks function timeout, memory, and runtime settings",
                    "purpose": "Identify if function timed out due to configured limits",
                    "risk": "READ_ONLY"
                },
                {
                    "command": "aws logs describe-log-streams --log-group-name /aws/lambda/my-function --order-by LastEventTime --descending --region ap-south-1",
                    "description": "Lists latest execution log streams",
                    "purpose": "Locate most recent invocation logs for timeout analysis",
                    "risk": "READ_ONLY"
                }
            ],
            "safety_note": "These commands are intended for read-only diagnostics."
        }
        mock_bedrock.converse.return_value = {
            "output": {
                "message": {
                    "content": [
                        {"text": json.dumps(mock_cli_response)}
                    ]
                }
            }
        }
        event = {
            "body": json.dumps({
                "action": "generate_cli",
                "service": "Lambda",
                "incident": "Lambda function is timing out after 30 seconds",
                "resource_name": "my-function",
                "region": "ap-south-1"
            })
        }
        res = lambda_function.lambda_handler(event, None)
        self.assertEqual(res["statusCode"], 200)
        body = json.loads(res["body"])
        self.assertEqual(body["service"], "Lambda")
        self.assertEqual(len(body["commands"]), 2)
        self.assertEqual(body["commands"][0]["risk"], "READ_ONLY")
        self.assertIn("my-function", body["commands"][0]["command"])
        self.assertIn("safety_note", body)

    def test_generate_cli_missing_service(self):
        """Action generate_cli without service returns 400."""
        event = {
            "body": json.dumps({
                "action": "generate_cli",
                "incident": "Lambda function is timing out"
            })
        }
        res = lambda_function.lambda_handler(event, None)
        self.assertEqual(res["statusCode"], 400)
        body = json.loads(res["body"])
        self.assertIn("The 'service' field is required", body["error"])

    def test_generate_cli_empty_incident(self):
        """Action generate_cli without incident returns 400."""
        event = {
            "body": json.dumps({
                "action": "generate_cli",
                "service": "EC2",
                "incident": "   "
            })
        }
        res = lambda_function.lambda_handler(event, None)
        self.assertEqual(res["statusCode"], 400)
        body = json.loads(res["body"])
        self.assertIn("The 'incident' field is required", body["error"])

    def test_generate_cli_oversized_incident(self):
        """Incident description exceeding 5,000 characters returns 400."""
        event = {
            "body": json.dumps({
                "action": "generate_cli",
                "service": "S3",
                "incident": "A" * 5001
            })
        }
        res = lambda_function.lambda_handler(event, None)
        self.assertEqual(res["statusCode"], 400)
        body = json.loads(res["body"])
        self.assertIn("too long", body["error"].lower())

    def test_sanitize_cli_commands_strips_destructive(self):
        """Destructive commands such as terminate, delete, rm are stripped by sanitizer."""
        raw_commands = [
            {
                "command": "aws ec2 describe-instances --instance-ids i-1234567890abcdef0",
                "description": "Safe check",
                "purpose": "Inspect state"
            },
            {
                "command": "aws ec2 terminate-instances --instance-ids i-1234567890abcdef0",
                "description": "Destructive command",
                "purpose": "Kill instance"
            },
            {
                "command": "aws s3 rm s3://my-bucket/data --recursive",
                "description": "Destructive command",
                "purpose": "Delete files"
            },
            {
                "command": "aws s3api head-bucket --bucket my-bucket",
                "description": "Safe check",
                "purpose": "Check bucket existence"
            }
        ]
        sanitized = lambda_function.sanitize_cli_commands(raw_commands)
        self.assertEqual(len(sanitized), 2)
        commands_text = [item["command"] for item in sanitized]
        self.assertIn("aws ec2 describe-instances --instance-ids i-1234567890abcdef0", commands_text)
        self.assertIn("aws s3api head-bucket --bucket my-bucket", commands_text)
        self.assertNotIn("terminate-instances", "".join(commands_text))
        self.assertNotIn("rm s3://", "".join(commands_text))
        for item in sanitized:
            self.assertEqual(item["risk"], "READ_ONLY")

    @patch.object(lambda_function, "bedrock")
    def test_generate_cli_defaults_optional_fields(self, mock_bedrock):
        """Missing resource_name and region default safely without error."""
        mock_bedrock.converse.return_value = {
            "output": {
                "message": {
                    "content": [
                        {
                            "text": json.dumps({
                                "service": "RDS",
                                "summary": "Diagnostic checks for RDS connection refusal.",
                                "commands": [
                                    {
                                        "command": "aws rds describe-db-instances --db-instance-identifier DB_INSTANCE_ID --region ap-south-1",
                                        "description": "Check instance status and endpoint",
                                        "purpose": "Verify database availability",
                                        "risk": "READ_ONLY"
                                    }
                                ],
                                "safety_note": "Review commands before execution."
                            })
                        }
                    ]
                }
            }
        }
        event = {
            "body": json.dumps({
                "action": "generate_cli",
                "service": "RDS",
                "incident": "Connection refused to database on port 5432"
            })
        }
        res = lambda_function.lambda_handler(event, None)
        self.assertEqual(res["statusCode"], 200)
        body = json.loads(res["body"])
        self.assertEqual(body["service"], "RDS")
        self.assertIn("DB_INSTANCE_ID", body["commands"][0]["command"])
        self.assertIn("safety_note", body)


    def test_cli_validator_rejects_missing_and_duplicate_flag_values(self):
        invalid = [
            "aws ec2 describe-instances --instance-ids --instance-ids --instance-id",
            "aws elbv2 describe-target-health --target-group-arn --target-group-arn",
            "aws ec2 describe-instances --instance-ids i-123 --instance-ids i-456",
        ]
        for command in invalid:
            with self.subTest(command=command):
                self.assertFalse(lambda_function.is_read_only_aws_command(command))

    def test_cli_validator_rejects_mutations_and_shell_chaining(self):
        invalid = [
            "aws ec2 terminate-instances --instance-ids i-123",
            "aws ec2 describe-instances; aws ec2 stop-instances --instance-ids i-123",
            "aws ec2 describe-instances && echo unsafe",
            "echo safe",
        ]
        for command in invalid:
            with self.subTest(command=command):
                self.assertFalse(lambda_function.is_read_only_aws_command(command))

    def test_cli_validator_accepts_complete_read_only_commands(self):
        valid = [
            "aws ec2 describe-instances --instance-ids i-123 --region ap-south-1",
            "aws elbv2 describe-target-health --target-group-arn arn:aws:elasticloadbalancing:ap-south-1:123456789012:targetgroup/demo/abc --region ap-south-1",
            "aws logs tail /aws/lambda/demo --since 10m",
        ]
        for command in valid:
            with self.subTest(command=command):
                self.assertTrue(lambda_function.is_read_only_aws_command(command))

    def test_sanitizer_drops_malformed_commands(self):
        commands = [
            {"command": "aws ec2 describe-instances --instance-ids --instance-id"},
            {"command": "aws ec2 describe-instances --instance-ids i-123"},
            {"command": "aws ec2 stop-instances --instance-ids i-123"},
        ]
        sanitized = lambda_function.sanitize_cli_commands(commands)
        self.assertEqual(len(sanitized), 1)
        self.assertEqual(sanitized[0]["command"], "aws ec2 describe-instances --instance-ids i-123")
        self.assertEqual(sanitized[0]["risk"], "READ_ONLY")

    def test_model_response_schema_rejects_missing_fields(self):
        invalid = {"severity": "HIGH", "summary": "Incomplete response"}
        self.assertFalse(lambda_function.validate_model_response("", invalid))

    def test_model_response_schema_accepts_complete_default_response(self):
        self.assertTrue(lambda_function.validate_model_response("", self.mock_incident_analysis))

    @patch.object(lambda_function, "bedrock")
    def test_success_response_marks_remediation_as_operator_approval_required(self, mock_bedrock):
        response_body = {
            "severity": "HIGH",
            "summary": "Example",
            "likely_causes": [],
            "recommended_checks": [],
            "troubleshooting_steps": [],
            "remediation": ["Review timeout configuration"],
            "aws_commands": []
        }
        mock_bedrock.converse.return_value = {
            "output": {"message": {"content": [{"text": json.dumps(response_body)}]}}
        }
        event = {"body": json.dumps({"incident": "Synthetic incident"})}
        result = lambda_function.lambda_handler(event, None)
        self.assertEqual(result["statusCode"], 200)
        body = json.loads(result["body"])
        self.assertTrue(body["remediation_requires_operator_approval"])
        self.assertIn("no changes are executed", body["diagnostic_safety_note"])


    def test_schema_rejects_non_string_nested_list_items(self):
        invalid = dict(self.mock_incident_analysis)
        invalid["likely_causes"] = ["valid", {"unexpected": "object"}]
        self.assertFalse(lambda_function.validate_model_response("", invalid))

    def test_schema_rejects_malformed_command_objects(self):
        invalid = {
            "service": "EC2",
            "summary": "Inspect instances",
            "commands": [{
                "command": "aws ec2 describe-instances --region ap-south-1",
                "description": ["not", "a", "string"],
                "purpose": "Inspect instance state",
                "risk": "READ_ONLY"
            }]
        }
        self.assertFalse(lambda_function.validate_model_response("generate_cli", invalid))

    def test_schema_rejects_command_with_non_read_only_risk_label(self):
        invalid = {
            "service": "EC2",
            "summary": "Inspect instances",
            "commands": [{
                "command": "aws ec2 describe-instances --region ap-south-1",
                "description": "Inspect instances",
                "purpose": "Collect state",
                "risk": "LOW_RISK"
            }]
        }
        self.assertFalse(lambda_function.validate_model_response("generate_cli", invalid))

    def test_schema_accepts_valid_cli_command_object(self):
        valid = {
            "service": "EC2",
            "summary": "Inspect instances",
            "commands": [{
                "command": "aws ec2 describe-instances --region ap-south-1",
                "description": "Inspect instances",
                "purpose": "Collect instance state",
                "risk": "READ_ONLY"
            }],
            "safety_note": "Review commands before execution."
        }
        self.assertTrue(lambda_function.validate_model_response("generate_cli", valid))

    def test_report_schema_rejects_malformed_nested_fields(self):
        invalid = {
            "incident_overview": {
                "title": "Example", "service": "EC2", "severity": "High",
                "timestamp": "Information not provided.", "status": "Open"
            },
            "executive_summary": "Example",
            "impact": ["Unknown"], "symptoms": ["Unknown"], "evidence": ["Unknown"],
            "root_cause": {"confirmed": [], "probable": ["Possible"], "unknown": []},
            "troubleshooting": ["Review metrics"],
            "diagnostic_commands": [],
            "remediation": {"immediate": ["Review"], "long_term": "not-a-list"},
            "verification": ["Review"], "rollback": ["Review"],
            "prevention": ["Review"], "post_incident_checklist": ["Review"]
        }
        self.assertFalse(lambda_function.validate_model_response("generate_incident_report", invalid))


    def test_cli_policy_requires_explicit_service_operation_and_flags(self):
        accepted = [
            "aws ec2 describe-instances --instance-ids i-123 --region ap-south-1",
            "aws elbv2 describe-target-health --target-group-arn arn:aws:elasticloadbalancing:ap-south-1:123456789012:targetgroup/demo/abc --region ap-south-1",
            "aws lambda get-function-configuration --function-name demo --region ap-south-1",
            "aws logs tail /aws/lambda/demo --since 10m",
            "aws rds describe-db-instances --db-instance-identifier demo"
        ]
        rejected = [
            "aws ec2 describe-future-things --region ap-south-1",
            "aws ec2 describe-instances --instance-ids i-123 --output-file result.txt",
            "aws ec2 describe-instances -i i-123",
            "aws ec2 describe-instances --instance-ids i-123 > output.txt",
            "aws ec2 describe-instances --instance-ids i-123 $(echo unsafe)",
            "aws ec2 describe-instances --instance-ids i-123\naws ec2 stop-instances --instance-ids i-123",
            "aws ec2 describe-instances --instance-ids i-123 --instance-ids i-456",
            "aws ec2 stop-instances --instance-ids i-123"
        ]
        for command in accepted:
            with self.subTest(command=command):
                self.assertTrue(lambda_function.is_read_only_aws_command(command))
        for command in rejected:
            with self.subTest(command=command):
                self.assertFalse(lambda_function.is_read_only_aws_command(command))

    @patch.object(lambda_function, "bedrock")
    def test_generator_actions_successfully_validate_and_sanitize(self, mock_bedrock):
        read_only = {
            "command": "aws ec2 describe-instances --region ap-south-1",
            "description": "Inspect instance state",
            "purpose": "Collect instance evidence",
            "risk": "READ_ONLY"
        }
        fixtures = {
            "generate_runbook": {
                "runbook_title": "EC2 availability triage", "incident_overview": "EC2 instances are reported unavailable.",
                "severity": "High", "impact": "Impact not confirmed.",
                "symptoms": ["Application unavailable"], "initial_triage": ["Review instance state"],
                "evidence_to_collect": ["Instance status checks"], "diagnostic_commands": [read_only],
                "likely_root_causes": ["Possible instance health issue"], "troubleshooting_procedure": ["Review status checks"],
                "remediation": ["Operator review required"], "verification": ["Confirm application health"],
                "rollback_considerations": ["No change has been made"], "prevention": ["Review alarms"],
                "post_incident_checklist": ["Document findings"]
            },
            "generate_incident_report": {
                "incident_overview": {"title": "EC2 incident", "service": "EC2", "severity": "High", "timestamp": "Information not provided.", "status": "Open"},
                "executive_summary": "An EC2 availability issue was reported.",
                "impact": ["Impact not confirmed."], "symptoms": ["Application unavailable"],
                "evidence": ["Information not provided."],
                "root_cause": {"confirmed": [], "probable": ["Instance health issue"], "unknown": ["Underlying cause"]},
                "troubleshooting": ["Review instance status checks"], "diagnostic_commands": [read_only],
                "remediation": {"immediate": ["Operator review required"], "long_term": ["Review monitoring"]},
                "verification": ["Confirm service health"], "rollback": ["No changes have been made"],
                "prevention": ["Review alarms"], "post_incident_checklist": ["Document findings"]
            },
            "generate_incident_correlation": {
                "summary": "The supplied incident suggests an EC2 availability issue.",
                "severity": "HIGH", "evidence_relationships": ["No independent evidence supplied."],
                "confirmed_findings": [], "probable_findings": ["Instance health may be involved."],
                "possible_findings": ["Network path issue"], "unknowns": ["Instance status is unknown."],
                "recommended_checks": ["Review instance status checks"], "troubleshooting_steps": ["Collect status evidence"],
                "safe_cli_commands": [read_only], "next_actions": ["Operator to review evidence"]
            }
        }
        requests = {
            "generate_runbook": {"title": "EC2 triage", "service": "EC2", "severity": "High", "description": "EC2 application unavailable"},
            "generate_incident_report": {"title": "EC2 incident", "service": "EC2", "severity": "High", "description": "EC2 application unavailable"},
            "generate_incident_correlation": {"incident": "EC2 application unavailable"}
        }
        for action, result_body in fixtures.items():
            with self.subTest(action=action):
                mock_bedrock.converse.return_value = {
                    "output": {"message": {"content": [{"text": json.dumps(result_body)}]}}
                }
                response = lambda_function.lambda_handler(
                    {"body": json.dumps({"action": action, **requests[action]})}, None
                )
                self.assertEqual(response["statusCode"], 200, response["body"])
                body = json.loads(response["body"])
                self.assertTrue(body["remediation_requires_operator_approval"])
                self.assertIn("no changes are executed", body["diagnostic_safety_note"])
                command_key = {
                    "generate_runbook": "diagnostic_commands",
                    "generate_incident_report": "diagnostic_commands",
                    "generate_incident_correlation": "safe_cli_commands"
                }[action]
                self.assertEqual(body[command_key][0]["risk"], "READ_ONLY")
                self.assertEqual(body[command_key][0]["command"], read_only["command"])

    @patch.object(lambda_function, "bedrock")
    def test_generator_actions_reject_invalid_command_payloads(self, mock_bedrock):
        fixtures = {
            "generate_runbook": {
                "runbook_title": "Triage", "incident_overview": "Issue reported.", "severity": "High", "impact": "Unknown",
                "symptoms": [], "initial_triage": [], "evidence_to_collect": [],
                "diagnostic_commands": [{"command": "aws ec2 stop-instances --instance-ids i-123", "description": "Stop", "purpose": "Mutate", "risk": "READ_ONLY"}],
                "likely_root_causes": [], "troubleshooting_procedure": [], "remediation": [], "verification": [],
                "rollback_considerations": [], "prevention": [], "post_incident_checklist": []
            },
            "generate_incident_report": {
                "incident_overview": {"title": "Triage", "service": "EC2", "severity": "High", "timestamp": "Information not provided.", "status": "Open"},
                "executive_summary": "Issue reported.", "impact": [], "symptoms": [], "evidence": [],
                "root_cause": {"confirmed": [], "probable": [], "unknown": []}, "troubleshooting": [],
                "diagnostic_commands": [{"command": "aws ec2 stop-instances --instance-ids i-123", "description": "Stop", "purpose": "Mutate", "risk": "READ_ONLY"}],
                "remediation": {"immediate": [], "long_term": []}, "verification": [], "rollback": [], "prevention": [], "post_incident_checklist": []
            },
            "generate_incident_correlation": {
                "summary": "Issue reported.", "severity": "HIGH", "evidence_relationships": [], "confirmed_findings": [],
                "probable_findings": [], "possible_findings": [], "unknowns": [], "recommended_checks": [],
                "troubleshooting_steps": [], "safe_cli_commands": ["aws ec2 stop-instances --instance-ids i-123"], "next_actions": []
            }
        }
        requests = {
            "generate_runbook": {"title": "Triage", "service": "EC2", "severity": "High", "description": "Issue"},
            "generate_incident_report": {"title": "Triage", "service": "EC2", "severity": "High", "description": "Issue"},
            "generate_incident_correlation": {"incident": "Issue"}
        }
        for action, result_body in fixtures.items():
            with self.subTest(action=action):
                mock_bedrock.converse.return_value = {
                    "output": {"message": {"content": [{"text": json.dumps(result_body)}]}}
                }
                response = lambda_function.lambda_handler(
                    {"body": json.dumps({"action": action, **requests[action]})}, None
                )
                self.assertEqual(response["statusCode"], 502, response["body"])


    def test_generate_cli_rejects_missing_or_empty_safety_note(self):
        valid = {
            "service": "EC2",
            "summary": "Inspect instances",
            "commands": []
        }
        self.assertFalse(lambda_function.validate_model_response("generate_cli", valid))
        valid["safety_note"] = ""
        self.assertFalse(lambda_function.validate_model_response("generate_cli", valid))
        valid["safety_note"] = "Review commands before execution."
        self.assertTrue(lambda_function.validate_model_response("generate_cli", valid))

    def test_model_response_rejects_unexpected_top_level_fields(self):
        invalid = dict(self.mock_incident_analysis)
        invalid["unreviewed_actions"] = ["perform a configuration change"]
        self.assertFalse(lambda_function.validate_model_response("", invalid))

    def test_model_response_rejects_extra_command_object_fields(self):
        invalid = {
            "service": "EC2",
            "summary": "Inspect instances",
            "commands": [{
                "command": "aws ec2 describe-instances --region ap-south-1",
                "description": "Inspect instances",
                "purpose": "Collect instance state",
                "risk": "READ_ONLY",
                "execute_automatically": True
            }]
        }
        self.assertFalse(lambda_function.validate_model_response("generate_cli", invalid))

    def test_report_schema_rejects_unexpected_nested_fields(self):
        invalid = {
            "incident_overview": {
                "title": "Example", "service": "EC2", "severity": "High",
                "timestamp": "Information not provided.", "status": "Open",
                "account_id": "123456789012"
            },
            "executive_summary": "Example",
            "impact": [], "symptoms": [], "evidence": [],
            "root_cause": {"confirmed": [], "probable": [], "unknown": []},
            "troubleshooting": [], "diagnostic_commands": [],
            "remediation": {"immediate": [], "long_term": []},
            "verification": [], "rollback": [], "prevention": [],
            "post_incident_checklist": []
        }
        self.assertFalse(lambda_function.validate_model_response("generate_incident_report", invalid))

    def test_log_schema_rejects_unexpected_evidence_fields(self):
        invalid = dict(self.mock_log_analysis)
        invalid["evidence"] = [{
            "quote": "Task timed out",
            "significance": "Execution exceeded timeout",
            "source_account": "123456789012"
        }]
        self.assertFalse(lambda_function.validate_model_response("analyze_logs", invalid))



    def test_generator_actions_reject_legacy_command_strings(self):
        command = "aws ec2 describe-instances --region ap-south-1"
        cli = {
            "service": "EC2", "summary": "Inspect instances",
            "commands": [command], "safety_note": "Review before execution."
        }
        runbook = {
            "runbook_title": "EC2 triage", "incident_overview": "Issue reported.",
            "severity": "High", "impact": "Impact unknown.", "symptoms": [],
            "initial_triage": [], "evidence_to_collect": [],
            "diagnostic_commands": [command], "likely_root_causes": [],
            "troubleshooting_procedure": [], "remediation": [], "verification": [],
            "rollback_considerations": [], "prevention": [], "post_incident_checklist": []
        }
        correlation = {
            "summary": "Review required.", "severity": "HIGH",
            "evidence_relationships": [], "confirmed_findings": [],
            "probable_findings": [], "possible_findings": [], "unknowns": [],
            "recommended_checks": [], "troubleshooting_steps": [],
            "safe_cli_commands": [command], "next_actions": []
        }
        self.assertFalse(lambda_function.validate_model_response("generate_cli", cli))
        self.assertFalse(lambda_function.validate_model_response("generate_runbook", runbook))
        self.assertFalse(lambda_function.validate_model_response("generate_incident_correlation", correlation))

    def test_legacy_analysis_actions_accept_read_only_command_strings(self):
        self.assertTrue(lambda_function.validate_model_response("", self.mock_incident_analysis))
        self.assertTrue(lambda_function.validate_model_response("analyze_logs", self.mock_log_analysis))

    def test_response_contract_rejects_unknown_action(self):
        self.assertFalse(lambda_function.validate_model_response("unknown_action", self.mock_incident_analysis))

    def test_response_contract_rejects_empty_text_fields(self):
        invalid = dict(self.mock_incident_analysis)
        invalid["summary"] = "   "
        self.assertFalse(lambda_function.validate_model_response("", invalid))

    def test_response_contract_rejects_oversized_text_and_lists(self):
        oversized_text = dict(self.mock_incident_analysis)
        oversized_text["summary"] = "x" * (lambda_function.MAX_RESPONSE_TEXT_LENGTH + 1)
        self.assertFalse(lambda_function.validate_model_response("", oversized_text))

        oversized_list = dict(self.mock_incident_analysis)
        oversized_list["likely_causes"] = ["cause"] * (lambda_function.MAX_RESPONSE_LIST_ITEMS + 1)
        self.assertFalse(lambda_function.validate_model_response("", oversized_list))

    def test_evidence_integrity_accepts_exact_source_quotes(self):
        source = (
            "2026-09-13T10:00:30.123Z Task timed out after 30.00 seconds\\n"
            "HTTPConnectionPool(host='api.internal', port=443): Read timed out."
        )
        evidence = self.mock_log_analysis["evidence"]
        self.assertTrue(lambda_function.validate_evidence_integrity(evidence, source))

    def test_evidence_integrity_rejects_fabricated_or_modified_quotes(self):
        source = "ERROR connection timed out while calling upstream"
        fabricated = [{
            "quote": "ERROR database corruption detected",
            "significance": "Claims database corruption."
        }]
        modified = [{
            "quote": "ERROR connection timed out while calling upstream.",
            "significance": "Adds punctuation not present in source."
        }]
        self.assertFalse(lambda_function.validate_evidence_integrity(fabricated, source))
        self.assertFalse(lambda_function.validate_evidence_integrity(modified, source))

    def test_evidence_integrity_rejects_invalid_shapes_and_oversized_lists(self):
        source = "A real log line"
        self.assertFalse(lambda_function.validate_evidence_integrity("not-a-list", source))
        self.assertFalse(lambda_function.validate_evidence_integrity(
            [{"quote": "A real log line", "significance": "Supported", "extra": "field"}], source
        ))
        self.assertFalse(lambda_function.validate_evidence_integrity(
            [{"quote": "A real log line", "significance": "Supported"}] *
            (lambda_function.MAX_RESPONSE_LIST_ITEMS + 1), source
        ))

    def test_response_contract_rejects_empty_log_evidence(self):
        invalid = dict(self.mock_log_analysis)
        invalid["evidence"] = [{"quote": " ", "significance": "No useful evidence"}]
        self.assertFalse(lambda_function.validate_model_response("analyze_logs", invalid))

    @patch.object(lambda_function, "bedrock")
    def test_handler_rejects_unknown_action_without_calling_bedrock(self, mock_bedrock):
        result = lambda_function.lambda_handler(
            {"body": json.dumps({"action": "unknown_action", "incident": "Synthetic incident"})},
            None
        )
        self.assertEqual(result["statusCode"], 400)
        mock_bedrock.converse.assert_not_called()

    def test_confirmed_findings_require_verbatim_source_support(self):
        source = "The target returned HTTP 502. The instance status check passed."
        self.assertTrue(lambda_function.validate_confirmed_findings(["The target returned HTTP 502."], source))
        self.assertFalse(lambda_function.validate_confirmed_findings(["The database is corrupted."], source))
        self.assertFalse(lambda_function.validate_confirmed_findings(["The target returned HTTP 503."], source))

    @patch.object(lambda_function, "bedrock")
    def test_analyze_logs_handler_rejects_fabricated_evidence_quote(self, mock_bedrock):
        response_body = dict(self.mock_log_analysis)
        response_body["evidence"] = [{"quote": "DATABASE CORRUPTION CONFIRMED", "significance": "Claims database corruption."}]
        mock_bedrock.converse.return_value = {"output": {"message": {"content": [{"text": json.dumps(response_body)}]}}}
        result = lambda_function.lambda_handler({"body": json.dumps({
            "action": "analyze_logs", "logs": "ERROR connection timed out while calling upstream"
        })}, None)
        self.assertEqual(result["statusCode"], 502)
        self.assertIn("evidence", json.loads(result["body"])["error"].lower())

    @patch("lambda_function.load_evidence_attestation_secret", return_value="unit-test-secret-with-at-least-32-characters")
    @patch.object(lambda_function, "bedrock")
    def test_correlation_handler_rejects_unsupported_confirmed_finding(self, mock_bedrock, mock_load_secret):
        response_body = {
            "summary": "The supplied incident reports a 502.", "severity": "HIGH",
            "evidence_relationships": [], "confirmed_findings": ["The database is corrupted."],
            "probable_findings": [], "possible_findings": [], "unknowns": [],
            "recommended_checks": [], "troubleshooting_steps": [], "safe_cli_commands": [], "next_actions": []
        }
        mock_bedrock.converse.return_value = {"output": {"message": {"content": [{"text": json.dumps(response_body)}]}}}
        result = lambda_function.lambda_handler({"body": json.dumps({
            "action": "generate_incident_correlation", "incident": "Application returns HTTP 502."
        })}, None)
        self.assertEqual(result["statusCode"], 502)
        self.assertIn("confirmed findings", json.loads(result["body"])["error"])


    def test_correlation_validation_diagnostics_identify_exact_field_and_rule(self):
        valid = {
            "summary": "A reported issue requires investigation.",
            "severity": "HIGH",
            "evidence_relationships": [],
            "confirmed_findings": [],
            "probable_findings": [],
            "possible_findings": [],
            "unknowns": [],
            "recommended_checks": [],
            "troubleshooting_steps": [],
            "safe_cli_commands": [{
                "command": "aws ec2 describe-instances --region ap-south-1",
                "description": "Inspect instance state",
                "purpose": "Collect read-only instance evidence",
                "risk": "READ_ONLY"
            }],
            "next_actions": []
        }
        self.assertIsNone(lambda_function.describe_model_response_validation_failure("generate_incident_correlation", valid))

        invalid = dict(valid)
        invalid["severity"] = "URGENT"
        self.assertEqual(
            lambda_function.describe_model_response_validation_failure("generate_incident_correlation", invalid),
            {"field": "severity", "reason": "invalid_enum"}
        )

        invalid = dict(valid)
        invalid["safe_cli_commands"] = [{
            "command": "aws ec2 stop-instances --instance-ids SECRET_DO_NOT_LOG",
            "description": "Private command text",
            "purpose": "Sensitive purpose text",
            "risk": "READ_ONLY"
        }]
        diagnostic = lambda_function.describe_model_response_validation_failure("generate_incident_correlation", invalid)
        self.assertEqual(diagnostic, {
            "field": "safe_cli_commands",
            "reason": "command_not_allowlisted_or_not_read_only",
            "index": 0
        })
        serialized = json.dumps(diagnostic)
        self.assertNotIn("SECRET_DO_NOT_LOG", serialized)
        self.assertNotIn("Private command text", serialized)
        self.assertNotIn("Sensitive purpose text", serialized)

    def test_correlation_validation_diagnostics_cover_nested_command_contract(self):
        base = {
            "summary": "Review supplied evidence.",
            "severity": "MEDIUM",
            "evidence_relationships": [],
            "confirmed_findings": [],
            "probable_findings": [],
            "possible_findings": [],
            "unknowns": [],
            "recommended_checks": [],
            "troubleshooting_steps": [],
            "safe_cli_commands": [],
            "next_actions": []
        }
        cases = [
            ([{"command": "aws ec2 describe-instances --region ap-south-1", "description": "Inspect", "purpose": "Review"}],
             "command_item_keys_mismatch"),
            ([{"command": "aws ec2 describe-instances --region ap-south-1", "description": "Inspect", "purpose": "Review", "risk": "MUTATING"}],
             "command_risk_not_read_only"),
            ([{"command": "aws ec2 stop-instances --instance-ids hidden", "description": "Inspect", "purpose": "Review", "risk": "READ_ONLY"}],
             "command_not_allowlisted_or_not_read_only")
        ]
        for commands, expected_reason in cases:
            with self.subTest(reason=expected_reason):
                invalid = dict(base)
                invalid["safe_cli_commands"] = commands
                diagnostic = lambda_function.describe_model_response_validation_failure(
                    "generate_incident_correlation", invalid
                )
                self.assertEqual(diagnostic["field"], "safe_cli_commands")
                self.assertEqual(diagnostic["reason"], expected_reason)
                self.assertEqual(diagnostic["index"], 0)

    def test_correlation_validation_diagnostics_cover_top_level_and_list_failures(self):
        base = {
            "summary": "Review supplied evidence.",
            "severity": "MEDIUM",
            "evidence_relationships": [],
            "confirmed_findings": [],
            "probable_findings": [],
            "possible_findings": [],
            "unknowns": [],
            "recommended_checks": [],
            "troubleshooting_steps": [],
            "safe_cli_commands": [],
            "next_actions": []
        }
        missing = dict(base)
        del missing["summary"]
        self.assertEqual(
            lambda_function.describe_model_response_validation_failure("generate_incident_correlation", missing),
            {"field": "summary", "reason": "missing_required_field"}
        )
        invalid_list = dict(base)
        invalid_list["unknowns"] = [" "]
        self.assertEqual(
            lambda_function.describe_model_response_validation_failure("generate_incident_correlation", invalid_list),
            {"field": "unknowns", "reason": "list_item_wrong_type_or_empty", "index": 0}
        )


    def test_filter_correlation_cli_commands_keeps_only_allowlisted_read_only_commands(self):
        valid = {
            "command": "aws ec2 describe-instances --region ap-south-1",
            "description": "Inspect instance state",
            "purpose": "Collect read-only instance evidence",
            "risk": "READ_ONLY"
        }
        unsafe = {
            "command": "aws ec2 stop-instances --instance-ids hidden",
            "description": "Stop an instance",
            "purpose": "Change instance state",
            "risk": "READ_ONLY"
        }
        malformed = {
            "command": "aws ec2 describe-instances --region ap-south-1",
            "description": "Inspect instance state",
            "purpose": "Collect read-only instance evidence",
            "risk": "READ_ONLY",
            "extra": "not allowed"
        }
        accepted, rejected = lambda_function.filter_correlation_cli_commands(
            [valid, unsafe, malformed]
        )
        self.assertEqual(accepted, [valid])
        self.assertEqual(rejected, 2)
        self.assertTrue(all(lambda_function.is_read_only_aws_command(item["command"]) for item in accepted))

    def test_filter_correlation_cli_commands_returns_empty_for_unsupported_output(self):
        accepted, rejected = lambda_function.filter_correlation_cli_commands([
            {"command": "aws ec2 stop-instances --instance-ids hidden",
             "description": "Unsafe", "purpose": "Unsafe", "risk": "READ_ONLY"}
        ])
        self.assertEqual(accepted, [])
        self.assertEqual(rejected, 1)
        accepted, rejected = lambda_function.filter_correlation_cli_commands("not-a-list")
        self.assertEqual(accepted, [])
        self.assertEqual(rejected, 0)

    @patch.object(lambda_function, "bedrock")
    def test_correlation_handler_filters_invalid_optional_cli_suggestions(self, mock_bedrock):
        response_body = {
            "summary": "The supplied incident requires further investigation.",
            "severity": "HIGH",
            "evidence_relationships": [],
            "confirmed_findings": [],
            "probable_findings": [],
            "possible_findings": [],
            "unknowns": ["The root cause is not established."],
            "recommended_checks": ["Review target health and application logs."],
            "troubleshooting_steps": ["Compare target health with application logs."],
            "safe_cli_commands": [{
                "command": "aws ec2 stop-instances --instance-ids hidden",
                "description": "Unsafe suggestion",
                "purpose": "Would change state",
                "risk": "READ_ONLY"
            }],
            "next_actions": ["Collect read-only diagnostic evidence."]
        }
        mock_bedrock.converse.return_value = {
            "output": {"message": {"content": [{"text": json.dumps(response_body)}]}}
        }
        result = lambda_function.lambda_handler({"body": json.dumps({
            "action": "generate_incident_correlation",
            "incident": "A synthetic non-production health-check alert needs investigation."
        })}, None)
        self.assertEqual(result["statusCode"], 200)
        self.assertEqual(json.loads(result["body"])["safe_cli_commands"], [])

    def test_correlation_prompt_requires_exact_allowlisted_operations_and_empty_fallback(self):
        prompt = lambda_function.build_correlation_prompt("incident", "", "", "", "", "")
        self.assertIn("ec2 describe-instances", prompt)
        self.assertIn("logs filter-log-events", prompt)
        self.assertIn("return an empty safe_cli_commands array", prompt)
        self.assertIn("exactly command, description, purpose, and risk", prompt)

if __name__ == "__main__":
    unittest.main()
