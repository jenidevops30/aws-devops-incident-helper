import unittest
from evidence_confidence import classify_evidence_confidence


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


if __name__ == "__main__":
    unittest.main()
