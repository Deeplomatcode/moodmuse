#!/usr/bin/env bash
# =============================================================================
# MoodMuse — Dreamer deploy script (Stage B)
# Creates the moodmuse-dreamer-role + moodmuse-dreamer Lambda, or updates the
# function code if it already exists. Run from the moodmuse/ project root.
#
# This is a SEPARATE role and function from the live moodmuse-generate handler.
# It never touches moodmuse-lambda-role. Zero blast radius on the live
# competition submission.
#
# Prerequisites:
#   - AWS CLI configured for the MoodMuse account (AWS_PROFILE=moodmuse)
#   - moodmuse_core.py exists in lambda/ (shared with the handler, Stage A)
#
# Usage:
#   AWS_PROFILE=moodmuse ./deploy-dreamer.sh
# =============================================================================

set -euo pipefail

# ── Config ────────────────────────────────────────────────────────────────────
REGION="us-east-1"
FUNCTION_NAME="moodmuse-dreamer"
ROLE_NAME="moodmuse-dreamer-role"
POLICY_NAME="moodmuse-dreamer-policy"
RUNTIME="python3.12"
HANDLER="dreamer.lambda_handler"
TIMEOUT=60         # two sequential Bedrock calls + S3 write; not user-facing
MEMORY=512         # MB
# NOTE: no MOCK_MODE — the dreamer always runs real Bedrock.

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
    --assume-role-policy-document file://iam/dreamer-trust-policy.json \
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

# ── Step 3: Create or update the inline Bedrock + S3 journal policy ──────────
echo ""
echo "── Step 3: Inline policy (Bedrock + Marketplace + journal S3) ───────────"
aws iam put-role-policy \
  --role-name "$ROLE_NAME" \
  --policy-name "$POLICY_NAME" \
  --policy-document "$(sed "s/__ACCOUNT_ID__/${AWS_ACCOUNT_ID}/g" iam/dreamer-bedrock-policy.json)"
echo "Inline policy applied: $POLICY_NAME"

# ── Step 4: Zip Lambda code (dreamer.py + shared moodmuse_core.py) ───────────
echo ""
echo "── Step 4: Packaging Lambda ─────────────────────────────────────────────"
cd lambda
zip -q -r ../dreamer.zip dreamer.py moodmuse_core.py
cd ..
echo "Created dreamer.zip (dreamer.py + moodmuse_core.py)"

# ── Step 5: Create or update Lambda function ──────────────────────────────────
echo ""
echo "── Step 5: Deploy Lambda ────────────────────────────────────────────────"
if aws lambda get-function --function-name "$FUNCTION_NAME" --region "$REGION" &>/dev/null; then
  echo "Function exists — updating code..."
  aws lambda update-function-code \
    --function-name "$FUNCTION_NAME" \
    --zip-file fileb://dreamer.zip \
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
    --zip-file fileb://dreamer.zip \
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
echo "MOCK_MODE      : (unset — always real Bedrock)"
echo ""
echo "Next: manual invoke to test, then inspect CloudWatch for the DREAM log line."
echo "  AWS_PROFILE=moodmuse aws lambda invoke --function-name ${FUNCTION_NAME} \\"
echo "    --region ${REGION} --cli-binary-format raw-in-base64-out \\"
echo "    --payload '{}' /tmp/dream-out.json && cat /tmp/dream-out.json"

# ── Cleanup ───────────────────────────────────────────────────────────────────
rm -f dreamer.zip
