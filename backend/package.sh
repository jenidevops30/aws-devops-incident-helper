#!/usr/bin/env bash
set -euo pipefail

# Build both Lambda deployment artifacts from the backend source directory.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"

BUILD_DIR="${SCRIPT_DIR}/.build"
VERIFIER_ZIP="${SCRIPT_DIR}/lambda_function.zip"
COLLECTOR_ZIP="${SCRIPT_DIR}/evidence_collector.zip"

VERIFIER_FILES=(
  "lambda_function.py"
  "evidence_confidence.py"
)
COLLECTOR_FILES=(
  "evidence_ingestion.py"
  "evidence_confidence.py"
)

echo "=========================================="
echo " Testing and packaging AWS Lambda functions"
echo "=========================================="

# Run the complete backend test suite before creating deployment artifacts.
echo "--> Running backend unit tests..."
python3 -m unittest discover -s "${SCRIPT_DIR}" -p 'test_*.py' -v

# Fail early if a required deployment module is missing.
for file in "${VERIFIER_FILES[@]}" "${COLLECTOR_FILES[@]}"; do
  if [[ ! -f "${SCRIPT_DIR}/${file}" ]]; then
    echo "ERROR: Required deployment file not found: ${file}" >&2
    exit 1
  fi
done

rm -rf "${BUILD_DIR}"
mkdir -p "${BUILD_DIR}/verifier" "${BUILD_DIR}/collector"

# Keep each Lambda artifact isolated and include its local Python imports.
for file in "${VERIFIER_FILES[@]}"; do
  cp "${SCRIPT_DIR}/${file}" "${BUILD_DIR}/verifier/"
done
for file in "${COLLECTOR_FILES[@]}"; do
  cp "${SCRIPT_DIR}/${file}" "${BUILD_DIR}/collector/"
done

rm -f "${VERIFIER_ZIP}" "${COLLECTOR_ZIP}"
(
  cd "${BUILD_DIR}/verifier"
  zip -q -X "${VERIFIER_ZIP}" "${VERIFIER_FILES[@]}"
)
(
  cd "${BUILD_DIR}/collector"
  zip -q -X "${COLLECTOR_ZIP}" "${COLLECTOR_FILES[@]}"
)

# Verify both archives contain the modules required by their configured handlers.
echo "--> Verifying verifier artifact..."
unzip -Z1 "${VERIFIER_ZIP}" | sort
unzip -Z1 "${VERIFIER_ZIP}" | grep -qx "lambda_function.py"
unzip -Z1 "${VERIFIER_ZIP}" | grep -qx "evidence_confidence.py"

echo "--> Verifying evidence collector artifact..."
unzip -Z1 "${COLLECTOR_ZIP}" | sort
unzip -Z1 "${COLLECTOR_ZIP}" | grep -qx "evidence_ingestion.py"
unzip -Z1 "${COLLECTOR_ZIP}" | grep -qx "evidence_confidence.py"

echo "--> Package sizes:"
ls -lh "${VERIFIER_ZIP}" "${COLLECTOR_ZIP}"

echo "=========================================="
echo " Lambda artifacts created successfully:"
echo "   Verifier:  ${VERIFIER_ZIP}"
echo "   Collector: ${COLLECTOR_ZIP}"
echo "=========================================="
