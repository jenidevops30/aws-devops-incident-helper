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
                     deployment_update_attempted="true", deployment_update_accepted="true", deployment_verified="false", original_rc=23, verify_rc=0):
        aws_mock = r"""
aws() {
  if [[ "$1 $2" == "lambda update-function-code" ]]; then
    return "${MOCK_UPDATE_RC}"
  elif [[ "$1 $2" == "lambda wait" ]]; then
    return "${MOCK_WAIT_RC}"
  elif [[ "$1 $2" == "lambda get-function" ]]; then
    printf '%s' "${MOCK_OBSERVED_CHECKSUM}"
    return "${MOCK_VERIFY_RC}"
  fi
  echo "Unexpected mocked AWS command: $*" >&2
  return 90
}
"""
        script = f"""
set -Eeuo pipefail
FUNCTION_NAME="unit-test-function"
previous_checksum="{EXPECTED_CHECKSUM}"
deployment_update_attempted="{deployment_update_attempted}"
deployment_update_accepted="{deployment_update_accepted}"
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
            "MOCK_VERIFY_RC": str(verify_rc),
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

    def test_rollback_checksum_query_failure_emits_critical_and_preserves_original_status(self):
        result = self.run_rollback(verify_rc=19)
        self.assertEqual(result.returncode, 23)
        self.assertIn("CRITICAL: LAMBDA ROLLBACK NOT VERIFIED", result.stderr)
        self.assertIn("rollback command/verification exit=19", result.stderr)

    def test_verified_deployment_does_not_attempt_rollback(self):
        result = self.run_rollback(deployment_verified="true")
        self.assertEqual(result.returncode, 23)
        self.assertNotIn("attempting package rollback", result.stderr)
        self.assertNotIn("CRITICAL:", result.stderr)

    def test_no_update_attempt_does_not_attempt_rollback(self):
        result = self.run_rollback(deployment_update_attempted="false", deployment_update_accepted="false")
        self.assertEqual(result.returncode, 23)
        self.assertNotIn("attempting package rollback", result.stderr)
        self.assertNotIn("CRITICAL:", result.stderr)


class TestPhase3918WorkflowSafety(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = WORKFLOW.read_text(encoding="utf-8")

    def test_manual_confirmation_is_passed_through_environment(self):
        self.assertIn("MANUAL_CONFIRMATION: ${{ inputs.confirm_deployment }}", self.workflow)
        self.assertNotIn('"\${{ inputs.confirm_deployment }}" == "DEPLOY"', self.workflow)

    def test_manual_inputs_are_validated_before_environment_file_write(self):
        manual = self.workflow.split("          else\n", 1)[1].split("      - name: Configure AWS credentials", 1)[0]
        self.assertLess(manual.index("validate_single_line"), manual.index('>> "$GITHUB_ENV"'))
        self.assertIn('[[ "$MANUAL_CHECKSUM" =~ ^[A-Za-z0-9+/]{43}=$ ]]', manual)
        self.assertIn('[[ "$MANUAL_COMMIT_SHA" =~ ^[0-9a-f]{40}$ ]]', manual)

    def test_manifest_fields_are_validated_before_environment_file_write(self):
        manifest = self.workflow.split('          if [[ "$EVENT_NAME" == "workflow_run" ]]; then', 1)[1].split("          else", 1)[0]
        self.assertIn('re.fullmatch(r"[A-Za-z0-9+/]{43}=", checksum)', manifest)
        self.assertIn('source_sha != os.environ["RUN_COMMIT_SHA"]', manifest)
        self.assertIn('env.write(f"{key}={value}', manifest)

    def test_rollback_trap_is_installed_before_first_lambda_update(self):
        rollback_definition = self.workflow.index("          rollback() {")
        trap_installation = self.workflow.index("          trap rollback EXIT", rollback_definition)
        primary_update = self.workflow.index("          aws lambda update-function-code", trap_installation)

        self.assertLess(rollback_definition, trap_installation)
        self.assertLess(trap_installation, primary_update)
        self.assertIn("deployment_update_attempted=true", self.workflow[trap_installation:primary_update])

    def test_smoke_test_requires_no_function_error_and_http_200(self):
        self.assertIn('[[ -z "$function_error" && "$response_status" == "200" ]]', self.workflow)


if __name__ == "__main__":
    unittest.main()
