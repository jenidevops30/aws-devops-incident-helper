import unittest
import hashlib
import hmac
from datetime import datetime, timedelta, timezone
from evidence_confidence import classify_evidence_confidence, evidence_attestation_payload, verify_evidence_attestations, classify_correlation_findings


class TestEvidenceConfidence(unittest.TestCase):
    def test_direct_current_log_quote_is_confirmed(self):
        source = "ERROR: Task timed out after 30 seconds"
        result = classify_evidence_confidence("Task timed out", [{"quote": source}], source, "raw_log")
        self.assertEqual(result["classification"], "CONFIRMED")

    def test_interpretation_is_not_confirmed(self):
        source = "HTTP 502 returned by API Gateway"
        result = classify_evidence_confidence("The database is corrupted", [{"quote": source}], source, "diagnostic_output")
        self.assertEqual(result["classification"], "MEDIUM")

    def test_missing_evidence_is_insufficient(self):
        result = classify_evidence_confidence("Database unavailable", [], "", "raw_log")
        self.assertEqual(result["classification"], "INSUFFICIENT")

    def test_fabricated_quote_is_rejected(self):
        source = "ERROR: upstream request timed out"
        result = classify_evidence_confidence("Database corruption", [{"quote": "DATABASE CORRUPTION CONFIRMED"}], source, "raw_log")
        self.assertEqual(result["classification"], "INSUFFICIENT")

    def test_explicit_contradiction_overrides_support(self):
        source = "Instance status check passed; instance is healthy."
        result = classify_evidence_confidence("Instance status check failed", [{"quote": "Instance status check passed"}], source, "diagnostic_output", contradictory_evidence=["Instance status check passed"])
        self.assertEqual(result["classification"], "CONTRADICTED")

    def test_stale_evidence_cannot_be_confirmed(self):
        source = "ERROR: Task timed out"
        result = classify_evidence_confidence("Task timed out", [{"quote": source}], source, "raw_log", current=False)
        self.assertEqual(result["classification"], "LOW")

    def test_operator_report_is_not_independent_confirmation(self):
        source = "The database is down"
        result = classify_evidence_confidence("The database is down", [{"quote": source}], source, "operator_report")
        self.assertEqual(result["classification"], "LOW")

    def test_unknown_source_kind_fails_conservatively(self):
        source = "ERROR: Task timed out"
        result = classify_evidence_confidence("Task timed out", [{"quote": source}], source, "untrusted-source")
        self.assertEqual(result["classification"], "LOW")

    def test_valid_hmac_is_accepted(self):
        now = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
        secret, text, observed = "test-secret-material-at-least-32-bytes", "ERROR: Task timed out", now.isoformat()
        signature = hmac.new(secret.encode(), evidence_attestation_payload("logs", text, observed), hashlib.sha256).hexdigest()
        result = verify_evidence_attestations({"logs": text}, {"logs": {"observed_at": observed, "signature": signature}}, secret, now=now)
        self.assertIn("logs", result)

    def test_tampered_source_is_rejected(self):
        now = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
        secret, observed = "test-secret-material-at-least-32-bytes", now.isoformat()
        signature = hmac.new(secret.encode(), evidence_attestation_payload("logs", "ERROR: timeout", observed), hashlib.sha256).hexdigest()
        result = verify_evidence_attestations({"logs": "ERROR: timeout forged"}, {"logs": {"observed_at": observed, "signature": signature}}, secret, now=now)
        self.assertEqual(result, {})

    def test_modified_timestamp_is_rejected(self):
        now = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
        secret, text, observed = "test-secret-material-at-least-32-bytes", "ERROR: timeout", now.isoformat()
        signature = hmac.new(secret.encode(), evidence_attestation_payload("logs", text, observed), hashlib.sha256).hexdigest()
        changed = (now - timedelta(minutes=1)).isoformat()
        result = verify_evidence_attestations({"logs": text}, {"logs": {"observed_at": changed, "signature": signature}}, secret, now=now)
        self.assertEqual(result, {})

    def test_stale_attestation_is_rejected(self):
        now = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
        secret, text, observed = "test-secret-material-at-least-32-bytes", "ERROR: timeout", (now - timedelta(hours=25)).isoformat()
        signature = hmac.new(secret.encode(), evidence_attestation_payload("logs", text, observed), hashlib.sha256).hexdigest()
        result = verify_evidence_attestations({"logs": text}, {"logs": {"observed_at": observed, "signature": signature}}, secret, now=now)
        self.assertEqual(result, {})

    def test_future_attestation_is_rejected(self):
        now = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
        secret, text, observed = "test-secret-material-at-least-32-bytes", "ERROR: timeout", (now + timedelta(minutes=1)).isoformat()
        signature = hmac.new(secret.encode(), evidence_attestation_payload("logs", text, observed), hashlib.sha256).hexdigest()
        result = verify_evidence_attestations({"logs": text}, {"logs": {"observed_at": observed, "signature": signature}}, secret, now=now)
        self.assertEqual(result, {})

    def test_valid_attestation_confirms_exact_finding(self):
        now = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
        secret, text, observed = "test-secret-material-at-least-32-bytes", "ERROR: Task timed out", now.isoformat()
        signature = hmac.new(secret.encode(), evidence_attestation_payload("logs", text, observed), hashlib.sha256).hexdigest()
        metadata = verify_evidence_attestations({"logs": text}, {"logs": {"observed_at": observed, "signature": signature}}, secret, now=now)
        decisions = classify_correlation_findings(["Task timed out"], {"logs": text, "diagnostics": "", "cli": ""}, metadata, now=now)
        self.assertEqual(decisions[0]["classification"], "CONFIRMED")

    def test_unsigned_source_cannot_confirm_finding(self):
        decisions = classify_correlation_findings(["Task timed out"], {"logs": "ERROR: Task timed out", "diagnostics": "", "cli": ""}, {}, now=datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc))
        self.assertNotEqual(decisions[0]["classification"], "CONFIRMED")

if __name__ == "__main__":
    unittest.main()
