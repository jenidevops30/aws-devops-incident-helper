"""Phase 3.9.19 API auth/authz, attestation tamper rejection, and controlled E2E tests.

All AWS calls are mocked; these tests never touch live AWS resources.
"""
import io
import json
import os
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import evidence_ingestion
import lambda_function

TEST_SECRET = "s" * 48
TEST_API_KEY = "k" * 40
TEST_LOG_GROUP = "/aws/lambda/aws-devops-incident-helper"
TEST_LOG_LINE = "ERROR Upstream timeout after 5000ms"


def _valid_incident_response():
    return {
        "severity": "HIGH",
        "summary": "Synthetic upstream timeout.",
        "likely_causes": ["Upstream latency spike."],
        "recommended_checks": ["Check target health."],
        "troubleshooting_steps": ["Review recent logs."],
        "remediation": ["Operator review required."],
        "aws_commands": [
            "aws lambda get-function-configuration --function-name aws-devops-incident-helper --region ap-south-1"
        ],
    }


def _valid_correlation_response(confirmed_line):
    return {
        "summary": "Evidence indicates an upstream timeout.",
        "severity": "HIGH",
        "evidence_relationships": ["Timeout log matches reported symptom."],
        "confirmed_findings": [confirmed_line],
        "probable_findings": [],
        "possible_findings": [],
        "unknowns": ["Downstream service latency not supplied."],
        "recommended_checks": ["Check upstream alarm state."],
        "troubleshooting_steps": ["Review logs around the timeout window."],
        "safe_cli_commands": [
            {
                "command": "aws lambda get-function-configuration --function-name aws-devops-incident-helper --region ap-south-1",
                "description": "Inspect Lambda configuration",
                "purpose": "Confirm timeout settings",
                "risk": "READ_ONLY",
            }
        ],
        "next_actions": ["Share diagnostic output with operator."],
    }


class _FakePaginator:
    def __init__(self, messages):
        self._messages = messages

    def paginate(self, **kwargs):
        return [{"events": [{"message": m} for m in self._messages]}]


class _FakeLogsClient:
    def __init__(self, messages):
        self._messages = messages

    def get_paginator(self, operation_name):
        assert operation_name == "filter_log_events"
        return _FakePaginator(self._messages)


class _FakeSecretsClient:
    def __init__(self, secret_value):
        self._secret_value = secret_value

    def get_secret_value(self, SecretId):
        return {"SecretString": self._secret_value}


class TestPhase3919ApiAuth(unittest.TestCase):
    def _incident_event(self, headers=None, request_context=None):
        event = {"body": json.dumps({"incident": "Synthetic incident."})}
        if headers is not None:
            event["headers"] = headers
        if request_context is not None:
            event["requestContext"] = request_context
        return event

    def test_options_preflight_allowed_without_auth(self):
        with patch.dict(
            os.environ,
            {
                "API_AUTH_MODE": "iam",
                "ALLOWED_CORS_ORIGINS": "https://ops.example.com",
            },
            clear=False,
        ):
            res = lambda_function.lambda_handler(
                {"httpMethod": "OPTIONS", "headers": {"Origin": "https://ops.example.com"}},
                None,
            )
        self.assertEqual(res["statusCode"], 200)
        self.assertEqual(res["headers"]["Access-Control-Allow-Origin"], "https://ops.example.com")
        self.assertEqual(res["headers"]["Cache-Control"], "no-store")

    def test_untrusted_cors_origin_omits_allow_origin_header(self):
        with patch.dict(
            os.environ,
            {"API_AUTH_MODE": "none", "ALLOWED_CORS_ORIGINS": "https://ops.example.com"},
            clear=False,
        ):
            res = lambda_function.lambda_handler(
                {"httpMethod": "OPTIONS", "headers": {"Origin": "https://evil.example.com"}},
                None,
            )
        self.assertEqual(res["statusCode"], 200)
        self.assertNotIn("Access-Control-Allow-Origin", res["headers"])

    def test_missing_auth_mode_fails_closed(self):
        with patch.dict(os.environ, {}, clear=True):
            res = lambda_function.lambda_handler(self._incident_event(), None)
        self.assertEqual(res["statusCode"], 503)

    def test_empty_auth_mode_fails_closed(self):
        with patch.dict(os.environ, {"API_AUTH_MODE": ""}, clear=False):
            res = lambda_function.lambda_handler(self._incident_event(), None)
        self.assertEqual(res["statusCode"], 503)

    def test_unknown_auth_mode_fails_closed(self):
        with patch.dict(os.environ, {"API_AUTH_MODE": "magic"}, clear=False):
            res = lambda_function.lambda_handler(self._incident_event(), None)
        self.assertEqual(res["statusCode"], 503)

    def test_iam_mode_rejects_missing_identity(self):
        with patch.dict(os.environ, {"API_AUTH_MODE": "iam"}, clear=False):
            res = lambda_function.lambda_handler(self._incident_event(), None)
        self.assertEqual(res["statusCode"], 401)

    def test_iam_mode_allows_v1_and_v2_and_enforces_principal_allowlist(self):
        allowed_arn = "arn:aws:iam::390151765180:role/incident-operator"
        other_arn = "arn:aws:iam::390151765180:role/unauthorized-role"
        with patch.dict(
            os.environ,
            {"API_AUTH_MODE": "iam", "ALLOWED_IAM_PRINCIPALS": allowed_arn},
            clear=False,
        ), patch.object(lambda_function, "call_bedrock", side_effect=lambda *a, **kw: _valid_incident_response()):
            res_v1 = lambda_function.lambda_handler(
                self._incident_event(request_context={"identity": {"userArn": allowed_arn}}),
                None,
            )
            res_v2 = lambda_function.lambda_handler(
                self._incident_event(
                    request_context={"authorizer": {"iam": {"userArn": allowed_arn}}}
                ),
                None,
            )
            res_denied = lambda_function.lambda_handler(
                self._incident_event(request_context={"identity": {"userArn": other_arn}}),
                None,
            )
        self.assertEqual(res_v1["statusCode"], 200)
        self.assertEqual(res_v2["statusCode"], 200)
        self.assertEqual(res_denied["statusCode"], 403)

    def test_api_key_mode_enforces_constant_time_secret_and_hides_key(self):
        buf = io.StringIO()
        with patch.dict(
            os.environ,
            {"API_AUTH_MODE": "api_key", "API_AUTH_SECRET_ARN": "arn:aws:secretsmanager:ap-south-1:390151765180:secret:api-key"},
            clear=False,
        ), patch.object(
            lambda_function, "secretsmanager", _FakeSecretsClient(TEST_API_KEY)
        ), patch.object(
            lambda_function, "call_bedrock", return_value=_valid_incident_response()
        ), redirect_stdout(buf):
            missing = lambda_function.lambda_handler(self._incident_event(), None)
            wrong = lambda_function.lambda_handler(
                self._incident_event(headers={"X-Api-Key": "wrong-key-value"}), None
            )
            valid = lambda_function.lambda_handler(
                self._incident_event(headers={"x-api-key": TEST_API_KEY}), None
            )
        self.assertEqual(missing["statusCode"], 401)
        self.assertEqual(wrong["statusCode"], 401)
        self.assertEqual(valid["statusCode"], 200)
        self.assertNotIn("wrong-key-value", buf.getvalue())
        self.assertNotIn(TEST_API_KEY, buf.getvalue())

    def test_api_key_mode_fails_closed_when_secret_missing(self):
        with patch.dict(
            os.environ,
            {"API_AUTH_MODE": "api_key", "API_AUTH_SECRET_ARN": ""},
            clear=False,
        ):
            res = lambda_function.lambda_handler(
                self._incident_event(headers={"x-api-key": TEST_API_KEY}), None
            )
        self.assertEqual(res["statusCode"], 503)

    def test_jwt_mode_enforces_claims_scopes_and_groups(self):
        with patch.dict(
            os.environ,
            {
                "API_AUTH_MODE": "jwt",
                "ALLOWED_AUTH_SCOPES": "incident:diagnose",
                "ALLOWED_AUTH_GROUPS": "devops-prod",
            },
            clear=False,
        ), patch.object(lambda_function, "call_bedrock", return_value=_valid_incident_response()):
            no_claims = lambda_function.lambda_handler(self._incident_event(), None)
            bad_scope = lambda_function.lambda_handler(
                self._incident_event(
                    request_context={
                        "authorizer": {
                            "jwt": {
                                "claims": {
                                    "sub": "user-1",
                                    "scope": "read:only",
                                    "cognito:groups": ["devops-prod"],
                                }
                            }
                        }
                    }
                ),
                None,
            )
            bad_group = lambda_function.lambda_handler(
                self._incident_event(
                    request_context={
                        "authorizer": {
                            "jwt": {
                                "claims": {
                                    "sub": "user-1",
                                    "scope": "incident:diagnose",
                                    "cognito:groups": ["interns"],
                                }
                            }
                        }
                    }
                ),
                None,
            )
            ok = lambda_function.lambda_handler(
                self._incident_event(
                    request_context={
                        "authorizer": {
                            "jwt": {
                                "claims": {
                                    "sub": "user-1",
                                    "scope": "incident:diagnose profile",
                                    "cognito:groups": ["devops-prod"],
                                }
                            }
                        }
                    }
                ),
                None,
            )
        self.assertEqual(no_claims["statusCode"], 401)
        self.assertEqual(bad_scope["statusCode"], 403)
        self.assertEqual(bad_group["statusCode"], 403)
        self.assertEqual(ok["statusCode"], 200)


class TestPhase3919EvidenceAttestationAndE2E(unittest.TestCase):
    def _collect(self, now=None, groups=None):
        ref = now or datetime.now(timezone.utc)
        start_ms = int((ref - timedelta(minutes=15)).timestamp() * 1000)
        end_ms = int((ref - timedelta(minutes=1)).timestamp() * 1000)
        event = {
            "incident": "Production API returning 502 after upstream timeout.",
            "log_group_names": groups if groups is not None else [TEST_LOG_GROUP],
            "start_time_ms": start_ms,
            "end_time_ms": end_ms,
            "max_events": 10,
        }
        with patch.dict(
            os.environ,
            {
                "EVIDENCE_LOG_GROUP_ALLOWLIST": TEST_LOG_GROUP,
                "EVIDENCE_ATTESTATION_SECRET_ARN": "arn:aws:secretsmanager:ap-south-1:390151765180:secret:prod-att",
            },
            clear=False,
        ):
            return evidence_ingestion.collect_and_attest(
                event,
                logs_client=_FakeLogsClient([TEST_LOG_LINE]),
                secrets_client=_FakeSecretsClient(TEST_SECRET),
                now=ref,
            )

    def _invoke_verifier(self, payload, confirmed_line=TEST_LOG_LINE):
        with patch.dict(
            os.environ,
            {
                "API_AUTH_MODE": "none",
                "EVIDENCE_ATTESTATION_SECRET_ARN": "arn:aws:secretsmanager:ap-south-1:390151765180:secret:prod-att",
            },
            clear=False,
        ), patch.object(
            lambda_function, "secretsmanager", _FakeSecretsClient(TEST_SECRET)
        ), patch.object(
            lambda_function, "call_bedrock", return_value=_valid_correlation_response(confirmed_line)
        ):
            return lambda_function.lambda_handler({"body": json.dumps(payload)}, None)

    def test_controlled_e2e_collector_to_verifier_accepts_valid_evidence(self):
        collected = self._collect()
        fake_lambda = MagicMock()
        verifier_response = self._invoke_verifier(collected)
        fake_lambda.invoke.return_value = {
            "Payload": io.BytesIO(json.dumps(verifier_response).encode("utf-8"))
        }
        with patch.dict(
            os.environ,
            {"EVIDENCE_VERIFIER_FUNCTION_ARN": "arn:aws:lambda:ap-south-1:390151765180:function:prod-verifier:production"},
            clear=False,
        ):
            routed = evidence_ingestion._route_to_verifier(collected, lambda_client=fake_lambda)
        self.assertEqual(routed["statusCode"], 200)
        body = json.loads(routed["body"])
        self.assertEqual(body["finding_confidence"][0]["classification"], "CONFIRMED")
        self.assertTrue(body["remediation_requires_operator_approval"])

    def test_tampered_log_text_rejected(self):
        collected = self._collect()
        collected["logs"] = collected["logs"] + " TAMPERED"
        res = self._invoke_verifier(collected)
        self.assertEqual(res["statusCode"], 502)

    def test_tampered_timestamp_rejected(self):
        collected = self._collect()
        collected["evidence_attestations"]["logs"]["observed_at"] = (
            datetime.now(timezone.utc) - timedelta(minutes=5)
        ).isoformat(timespec="seconds")
        res = self._invoke_verifier(collected)
        self.assertEqual(res["statusCode"], 502)

    def test_stale_evidence_rejected(self):
        stale_now = datetime.now(timezone.utc) - timedelta(hours=26)
        collected = self._collect(now=stale_now)
        res = self._invoke_verifier(collected)
        self.assertEqual(res["statusCode"], 502)

    def test_future_dated_evidence_rejected(self):
        future_now = datetime.now(timezone.utc) + timedelta(minutes=10)
        collected = self._collect(now=future_now)
        res = self._invoke_verifier(collected)
        self.assertEqual(res["statusCode"], 502)

    def test_forged_signature_rejected(self):
        collected = self._collect()
        collected["evidence_attestations"]["logs"]["signature"] = "0" * 64
        res = self._invoke_verifier(collected)
        self.assertEqual(res["statusCode"], 502)

    def test_contradictory_evidence_blocks_confirmed_finding(self):
        collected = self._collect()
        collected["contradictory_evidence"] = [
            {
                "finding": TEST_LOG_LINE,
                "source": "logs",
                "quote": TEST_LOG_LINE,
            }
        ]
        res = self._invoke_verifier(collected)
        self.assertEqual(res["statusCode"], 502)

    def test_unapproved_log_group_rejected(self):
        with self.assertRaises(evidence_ingestion.CollectionError):
            self._collect(groups=["/aws/lambda/not-approved"])


class TestPhase3919ProductionTemplateAlarms(unittest.TestCase):
    def test_production_template_defines_all_alarms_with_recovery_actions_and_no_dashboard(self):
        template_path = Path(__file__).resolve().parent.parent / "infra" / "evidence-collector-production.yaml"
        content = template_path.read_text(encoding="utf-8")
        for alarm in (
            "CollectorErrorsAlarm",
            "CollectorThrottlesAlarm",
            "CollectorDurationAlarm",
            "VerifierErrorsAlarm",
            "VerifierThrottlesAlarm",
            "VerifierDurationAlarm",
        ):
            self.assertIn(f"  {alarm}:", content)
        self.assertEqual(content.count("AlarmActions:"), 6)
        self.assertEqual(content.count("OKActions:"), 6)
        self.assertNotIn("AWS::CloudWatch::Dashboard", content)


if __name__ == "__main__":
    unittest.main()
