"""Phase 3.9.18B.1 runtime failure-path regressions.

These tests exercise the production lambda_handler boundary with Bedrock and
Secrets Manager isolated. No AWS resources are changed and no CLI is executed.
"""
import json
from unittest.mock import patch

import lambda_function
from test_confidence_integration import (
    TEST_SECRET,
    _attestation,
    _event,
    _model_result,
)


def test_handler_rejects_confirmed_finding_without_attestation():
    finding = "ERROR: upstream request timed out"
    with patch.object(lambda_function, "load_evidence_attestation_secret", return_value=TEST_SECRET):
        with patch.object(lambda_function, "call_bedrock", return_value=_model_result(finding)):
            response = lambda_function.lambda_handler(_event(finding), None)

    assert response["statusCode"] == 502
    assert "confirmed findings" in json.loads(response["body"])["error"].lower()


def test_handler_rejects_confirmed_finding_with_invalid_signature():
    finding = "ERROR: upstream request timed out"
    source = finding
    invalid = _attestation("logs", source)
    invalid["signature"] = ("0" if invalid["signature"][0] != "0" else "1") + invalid["signature"][1:]

    with patch.object(lambda_function, "load_evidence_attestation_secret", return_value=TEST_SECRET):
        with patch.object(lambda_function, "call_bedrock", return_value=_model_result(finding)):
            response = lambda_function.lambda_handler(
                _event(finding, evidence_attestations={"logs": invalid}), None
            )

    assert response["statusCode"] == 502
    assert "confirmed findings" in json.loads(response["body"])["error"].lower()


def test_handler_returns_controlled_502_for_malformed_model_response():
    with patch.object(lambda_function, "call_bedrock", return_value={"summary": "incomplete"}):
        response = lambda_function.lambda_handler(
            _event("No finding should be trusted from malformed model output."), None
        )

    assert response["statusCode"] == 502
    assert json.loads(response["body"]) == {
        "error": "The analysis service returned an invalid response. Please retry."
    }
