import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

from evidence_confidence import verify_evidence_attestations
from evidence_ingestion import CollectionError, collect_and_attest, lambda_handler, _route_to_verifier


SECRET = "test-only-secret-material-at-least-32-bytes"
NOW = datetime(2026, 12, 25, 8, 0, tzinfo=timezone.utc)


class TestEvidenceIngestion(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            "EVIDENCE_LOG_GROUP_ALLOWLIST": "/aws/lambda/incident-api,/aws/lambda/worker",
            "EVIDENCE_ATTESTATION_SECRET_ARN": "arn:aws:secretsmanager:ap-south-1:123456789012:secret:evidence-key",
            "AWS_REGION": "ap-south-1",
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.logs = MagicMock()
        paginator = self.logs.get_paginator.return_value
        paginator.paginate.return_value = [
            {"events": [
                {"message": "ERROR: request timed out"},
                {"message": "REPORT RequestId: abc Duration: 30001 ms"},
            ]}
        ]
        self.secrets = MagicMock()
        self.secrets.get_secret_value.return_value = {"SecretString": SECRET}
        self.event = {
            "log_group_names": ["/aws/lambda/incident-api"],
            "incident": "Lambda timeout investigation",
            "start_time_ms": int((NOW - timedelta(minutes=10)).timestamp() * 1000),
            "end_time_ms": int(NOW.timestamp() * 1000),
        }

    def test_collects_and_signs_exact_cloudwatch_text(self):
        result = collect_and_attest(self.event, self.logs, self.secrets, now=NOW)
        self.assertEqual(result["action"], "generate_incident_correlation")
        self.assertEqual(result["incident"], "Lambda timeout investigation")
        self.assertEqual(result["logs"], "ERROR: request timed out\nREPORT RequestId: abc Duration: 30001 ms")
        verified = verify_evidence_attestations(
            {"logs": result["logs"]}, result["evidence_attestations"], SECRET, now=NOW
        )
        self.assertIn("logs", verified)
        self.secrets.get_secret_value.assert_called_once_with(
            SecretId=os.environ["EVIDENCE_ATTESTATION_SECRET_ARN"]
        )

    def test_source_tampering_invalidates_signature(self):
        result = collect_and_attest(self.event, self.logs, self.secrets, now=NOW)
        verified = verify_evidence_attestations(
            {"logs": result["logs"] + " forged"}, result["evidence_attestations"], SECRET, now=NOW
        )
        self.assertEqual(verified, {})

    def test_wrong_secret_is_rejected(self):
        result = collect_and_attest(self.event, self.logs, self.secrets, now=NOW)
        verified = verify_evidence_attestations(
            {"logs": result["logs"]}, result["evidence_attestations"], "wrong-secret-material-32-bytes", now=NOW
        )
        self.assertEqual(verified, {})

    def test_unallowlisted_log_group_is_rejected_before_aws_call(self):
        self.event["log_group_names"] = ["/aws/lambda/not-allowed"]
        with self.assertRaises(CollectionError):
            collect_and_attest(self.event, self.logs, self.secrets, now=NOW)
        self.logs.get_paginator.assert_not_called()

    def test_time_window_over_six_hours_is_rejected(self):
        self.event["start_time_ms"] = int((NOW - timedelta(hours=7)).timestamp() * 1000)
        with self.assertRaises(CollectionError):
            collect_and_attest(self.event, self.logs, self.secrets, now=NOW)

    def test_future_time_window_is_rejected(self):
        self.event["end_time_ms"] = int((NOW + timedelta(hours=1)).timestamp() * 1000)
        with self.assertRaises(CollectionError):
            collect_and_attest(self.event, self.logs, self.secrets, now=NOW)

    def test_invalid_event_limit_is_rejected(self):
        self.event["max_events"] = 501
        with self.assertRaises(CollectionError):
            collect_and_attest(self.event, self.logs, self.secrets, now=NOW)

    def test_missing_secret_fails_closed(self):
        self.secrets.get_secret_value.return_value = {}
        with self.assertRaises(CollectionError):
            collect_and_attest(self.event, self.logs, self.secrets, now=NOW)

    def test_short_secret_fails_closed(self):
        self.secrets.get_secret_value.return_value = {"SecretString": "too-short"}
        with self.assertRaises(CollectionError):
            collect_and_attest(self.event, self.logs, self.secrets, now=NOW)

    def test_empty_cloudwatch_result_is_rejected(self):
        self.logs.get_paginator.return_value.paginate.return_value = [{"events": []}]
        with self.assertRaises(CollectionError):
            collect_and_attest(self.event, self.logs, self.secrets, now=NOW)

    def test_lambda_handler_returns_no_store_and_never_exposes_secret(self):
        with patch("evidence_ingestion.collect_and_attest", return_value={
            "action": "generate_incident_correlation", "logs": "safe log",
            "evidence_attestations": {"logs": {"observed_at": "2026-12-25T08:00:00+00:00", "signature": "a" * 64}},
        }):
            response = lambda_handler(self.event, None)
        self.assertEqual(response["statusCode"], 200)
        self.assertEqual(response["headers"]["Cache-Control"], "no-store")
        self.assertNotIn(SECRET, response["body"])
        self.assertEqual(json.loads(response["body"])["logs"], "safe log")

    def test_aws_failure_does_not_leak_error_details(self):
        self.logs.get_paginator.side_effect = RuntimeError("sensitive service response")
        with patch("evidence_ingestion.collect_and_attest", side_effect=RuntimeError("sensitive service response")):
            response = lambda_handler(self.event, None)
        self.assertEqual(response["statusCode"], 502)
        self.assertNotIn("sensitive service response", response["body"])

    def test_missing_incident_context_is_rejected(self):
        self.event.pop("incident", None)
        with self.assertRaises(CollectionError):
            collect_and_attest(self.event, self.logs, self.secrets, now=NOW)

    def test_routes_signed_payload_to_exact_verifier_alias(self):
        payload = {
            "action": "generate_incident_correlation",
            "incident": "timeout",
            "logs": "ERROR: request timed out",
            "evidence_attestations": {"logs": {"observed_at": "2026-12-25T08:00:00+00:00", "signature": "a" * 64}},
        }
        verifier = MagicMock()
        verifier.invoke.return_value = {"Payload": MagicMock(read=MagicMock(return_value=b'{"statusCode":200,"body":"ok"}'))}
        target = "arn:aws:lambda:ap-south-1:123456789012:function:prod-verifier:production"
        with patch.dict(os.environ, {"EVIDENCE_VERIFIER_FUNCTION_ARN": target}):
            result = _route_to_verifier(payload, verifier)
        self.assertEqual(result["statusCode"], 200)
        kwargs = verifier.invoke.call_args.kwargs
        self.assertEqual(kwargs["FunctionName"], target)
        self.assertEqual(kwargs["InvocationType"], "RequestResponse")
        self.assertEqual(json.loads(kwargs["Payload"]), payload)

    def test_verifier_function_error_fails_closed(self):
        verifier = MagicMock()
        verifier.invoke.return_value = {"FunctionError": "Unhandled", "Payload": MagicMock(read=MagicMock(return_value=b'{}'))}
        with patch.dict(os.environ, {"EVIDENCE_VERIFIER_FUNCTION_ARN": "arn:aws:lambda:ap-south-1:123456789012:function:prod-verifier:production"}):
            with self.assertRaises(CollectionError):
                _route_to_verifier({"logs": "evidence"}, verifier)

    def test_verifier_invalid_response_fails_closed(self):
        verifier = MagicMock()
        verifier.invoke.return_value = {"Payload": MagicMock(read=MagicMock(return_value=b'not-json'))}
        with patch.dict(os.environ, {"EVIDENCE_VERIFIER_FUNCTION_ARN": "arn:aws:lambda:ap-south-1:123456789012:function:prod-verifier:production"}):
            with self.assertRaises(CollectionError):
                _route_to_verifier({"logs": "evidence"}, verifier)

if __name__ == "__main__":
    unittest.main()
