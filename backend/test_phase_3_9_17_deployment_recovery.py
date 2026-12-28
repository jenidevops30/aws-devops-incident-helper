"""Phase 3.9.17 deployment recovery tests.

The tests extract the actual rollback() function from the deployment workflow
and execute it with a mocked AWS CLI. They never connect to AWS or mutate
cloud resources.
"""
import os
from pathlib import Path
import subprocess
import unittest


WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "deploy-lambda.yml"
EXPECTED_CHECKSUM = "expected-checksum"


def extract_rollback_function():
    text = WORKFLOW.read_text(encoding="utf-8")
    start = text.index("          rollback() {")
    end_marker = "          trap rollback EXIT"
    end = text.index(end_marker, start)
    return text[start:end].replace("          ", "")


class TestPhase3917DeploymentRecovery(unittest.TestCase):
    def run_rollback(self, *, update_rc=0, wait_rc=0, observed_checksum=EXPECTED_CHECKSUM,
                     deployment_started="true", deployment_verified="false", original_rc=23):
        aws_mock = r"""
aws() {
  if [[ "$1 $2" == "lambda update-function-code" ]]; then
    return "${MOCK_UPDATE_RC}"
  elif [[ "$1 $2" == "lambda wait" ]]; then
    return "${MOCK_WAIT_RC}"
  elif [[ "$1 $2" == "lambda get-function" ]]; then
    printf '%s' "${MOCK_OBSERVED_CHECKSUM}"
    return 0
  fi
  echo "Unexpected mocked AWS command: $*" >&2
  return 90
}
"""
        script = f"""
set -Eeuo pipefail
FUNCTION_NAME="unit-test-function"
previous_checksum="{EXPECTED_CHECKSUM}"
deployment_started="{deployment_started}"
deployment_verified="{deployment_verified}"
{aws_mock}
{extract_rollback_function()}
trap rollback EXIT
exit {original_rc}
"""
        env = os.environ.copy()
        env.update({
            "MOCK_UPDATE_RC": str(update_rc),
            "MOCK_WAIT_RC": str(wait_rc),
            "MOCK_OBSERVED_CHECKSUM": observed_checksum,
        })
        return subprocess.run(
            ["bash", "-c", script],
            text=True,
            capture_output=True,
            env=env,
            check=False,
        )

    def test_successful_rollback_verifies_checksum_and_preserves_original_status(self):
        result = self.run_rollback()
        self.assertEqual(result.returncode, 23)
        self.assertIn("Rollback verified", result.stderr)
        self.assertNotIn("CRITICAL:", result.stderr)

    def test_rollback_update_failure_emits_critical_and_preserves_original_status(self):
        result = self.run_rollback(update_rc=17)
        self.assertEqual(result.returncode, 23)
        self.assertIn("CRITICAL: LAMBDA ROLLBACK NOT VERIFIED", result.stderr)
        self.assertIn("rollback command/verification exit=17", result.stderr)

    def test_rollback_wait_failure_emits_critical_and_preserves_original_status(self):
        result = self.run_rollback(wait_rc=18)
        self.assertEqual(result.returncode, 23)
        self.assertIn("CRITICAL: LAMBDA ROLLBACK NOT VERIFIED", result.stderr)
        self.assertIn("rollback command/verification exit=18", result.stderr)

    def test_checksum_mismatch_emits_critical_and_preserves_original_status(self):
        result = self.run_rollback(observed_checksum="unexpected-checksum")
        self.assertEqual(result.returncode, 23)
        self.assertIn("CRITICAL: LAMBDA ROLLBACK NOT VERIFIED", result.stderr)
        self.assertIn("observed CodeSha256=unexpected-checksum", result.stderr)

    def test_verified_deployment_does_not_attempt_rollback(self):
        result = self.run_rollback(deployment_verified="true")
        self.assertEqual(result.returncode, 23)
        self.assertNotIn("attempting package rollback", result.stderr)
        self.assertNotIn("CRITICAL:", result.stderr)

    def test_no_deployment_started_does_not_attempt_rollback(self):
        result = self.run_rollback(deployment_started="false")
        self.assertEqual(result.returncode, 23)
        self.assertNotIn("attempting package rollback", result.stderr)
        self.assertNotIn("CRITICAL:", result.stderr)


if __name__ == "__main__":
    unittest.main()
