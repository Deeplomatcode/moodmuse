#!/usr/bin/env bash
# =============================================================================
# MoodMuse — Journal endpoint deploy script (Stage C)
# Creates moodmuse-journal-role + moodmuse-journal Lambda, or updates the
# function code if it already exists. Run from the moodmuse/ project root.
#
# moodmuse-journal-role is READ-ONLY: s3:GetObject on journal/* and nothing
# else. This function is internet-facing (GET /journal) and must be
# structurally incapable of writing the journal.
#
# Separate role and function from moodmuse-generate and moodmuse-dreamer.
# Zero blast radius on the live submission.
#
# Usage:
#   AWS_PROFILE=moodmuse ./deploy-journal.sh
# =============================================================================

set -euo pipefail

# ── Config ────────────────────────────────────────────────────────────────────
REGION="us-east-1"
FUNCTION_NAME="moodmuse-journal"
ROLE_NAME="moodmuse-journal-role"
POLICY_NAME="moodmuse-journal-read-policy"
RUNTIME="python3.12"
HANDLER="journal.lambda_handler"
TIMEOUT=10         # read one small JSON + mint presigned URLs; fast
MEMORY=256         # MB

AWS_ACCOUNT_ID="${AWS_ACCOUNT_ID:-$(aws sts get-caller-identity --query Account --output text)}"
echo "Using AWS account: $AWS_ACCOUNT_ID  region: $REGION"

JOURNAL_BUCKET="moodmuse-${AWS_ACCOUNT_ID}-${REGION}"
ROLE_ARN="arn:aws:iam::${AWS_ACCOUNT_ID}:role/${ROLE_NAME}"

# ── Step 1: Create IAM role (skip if it already exists) ───────────────────────
echo ""
echo "── Step 1: IAM role (${ROLE_NAME}) ──────────────────────────────────────"
if aws iam get-role --role-name "$ROLE_NAME" &>/dev/null; then
  echo "Role $ROLE_NAME already exists — skipping creation."
else
  aws iam create-role \
    --role-name "$ROLE_NAME" \
    --assume-role-policy-document file://iam/journal-trust-policy.json \
    --region "$REGION"
  echo "Created role: $ROLE_NAME"
fi

# ── Step 2: Attach AWS managed policy for basic Lambda execution (CloudWatch) ─
echo ""
echo "── Step 2: Attach AWSLambdaBasicExecutionRole ───────────────────────────"
aws iam attach-role-policy \
  --role-name "$ROLE_NAME" \
  --policy-arn "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole" \
  2>/dev/null || echo "Policy already attached."

# ── Step 3: Create or update the read-only inline S3 policy ──────────────────
echo ""
echo "── Step 3: Inline read-only policy (s3:GetObject on journal/*) ──────────"
aws iam put-role-policy \
  --role-name "$ROLE_NAME" \
  --policy-name "$POLICY_NAME" \
  --policy-document "$(sed "s/__ACCOUNT_ID__/${AWS_ACCOUNT_ID}/g" iam/journal-read-policy.json)"
echo "Inline policy applied: $POLICY_NAME (GetObject only, no PutObject)"

# ── Step 4: Zip Lambda code (journal.py only — no shared core needed) ────────
echo ""
echo "── Step 4: Packaging Lambda ─────────────────────────────────────────────"
cd lambda
zip -q -r ../journal.zip journal.py
cd ..
echo "Created journal.zip (journal.py)"

# ── Step 5: Create or update Lambda function ──────────────────────────────────
echo ""
echo "── Step 5: Deploy Lambda ────────────────────────────────────────────────"
if aws lambda get-function --function-name "$FUNCTION_NAME" --region "$REGION" &>/dev/null; then
  echo "Function exists — updating code..."
  aws lambda update-function-code \
    --function-name "$FUNCTION_NAME" \
    --zip-file fileb://journal.zip \
    --region "$REGION"

  echo "Waiting for code update to finish propagating..."
  aws lambda wait function-updated-v2 \
    --function-name "$FUNCTION_NAME" \
    --region "$REGION"

  echo "Updating configuration..."
  aws lambda update-function-configuration \
    --function-name "$FUNCTION_NAME" \
    --timeout "$TIMEOUT" \
    --memory-size "$MEMORY" \
    --environment "Variables={JOURNAL_BUCKET=${JOURNAL_BUCKET}}" \
    --region "$REGION"
else
  echo "Creating new function — waiting 10s for IAM role to propagate..."
  sleep 10

  aws lambda create-function \
    --function-name "$FUNCTION_NAME" \
    --runtime "$RUNTIME" \
    --role "$ROLE_ARN" \
    --handler "$HANDLER" \
    --zip-file fileb://journal.zip \
    --timeout "$TIMEOUT" \
    --memory-size "$MEMORY" \
    --environment "Variables={JOURNAL_BUCKET=${JOURNAL_BUCKET}}" \
    --region "$REGION"
fi

echo ""
echo "── Done ─────────────────────────────────────────────────────────────────"
echo "Function name  : $FUNCTION_NAME"
echo "Region         : $REGION"
echo "Timeout        : ${TIMEOUT}s   Memory: ${MEMORY} MB"
echo "JOURNAL_BUCKET : ${JOURNAL_BUCKET}"
echo "Role           : ${ROLE_NAME} (read-only: s3:GetObject on journal/*)"
echo ""
echo "Next: wire GET /journal + OPTIONS /journal on the HTTP API, then curl-test."

# ── Cleanup ───────────────────────────────────────────────────────────────────
rm -f journal.zip
