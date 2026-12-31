"""
MoodMuse Lambda handler (on-demand path)
Handles POST /generate: validates input, calls the shared generation functions
in moodmuse_core, returns { poem: str, image_b64: str } or { error: str }.

Generation logic (Nova Micro text + Stability control-sketch image) lives in
moodmuse_core so this handler and the autonomous moodmuse-dreamer Lambda share
identical behaviour.

MOCK_MODE
---------
Set env var MOCK_MODE=true (the default) to skip all Bedrock calls and return
hardcoded sample data. This lets the full app run locally without AWS credentials.
Set MOCK_MODE=false (or any other value) to use real Bedrock.

CORS headers are set here (Lambda-side only) — do NOT also enable CORS on API
Gateway, or the browser will see duplicate headers and block the request.
"""

import json
import logging
import os

from moodmuse_core import generate_poem, generate_image

logger = logging.getLogger()
logger.setLevel(logging.INFO)

# ── MOCK_MODE — defaults to "true" so local dev works without AWS credentials ──
# Set MOCK_MODE=false in the Lambda console environment variables when deploying.
MOCK_MODE: bool = os.environ.get("MOCK_MODE", "true").lower() == "true"

# ── Mock data ──────────────────────────────────────────────────────────────────
MOCK_POEM = """\
Rain taps the window like a soft reminder,
that stillness too has its own kind of sound.
The coffee grows cold on the sill beside me,
while Sunday unravels without being found.
Grey light and silence, an easy communion,
the world outside blurred to a watercolour smear.
There is nowhere to be on a morning like this one,
only here, only now, only beautifully here."""

# 64×64 solid purple square PNG, base64-encoded
MOCK_IMAGE_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAIAAAAlC+aJAAAAT0lEQVR42u3PQQkAAAgEsIts"
    "F+NZxgi+hcEKLF3zWgQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQE"
    "BAQEBAQELgvtb+G0ZukSEgAAAABJRU5ErkJggg=="
)

# ── CORS headers (added to every response) ────────────────────────────────────
CORS_HEADERS = {
    "Access-Control-Allow-Origin":  "*",
    "Access-Control-Allow-Headers": "Content-Type",
    "Access-Control-Allow-Methods": "POST, OPTIONS",
    "Content-Type":                 "application/json",
}


def _respond(status_code: int, body: dict) -> dict:
    return {
        "statusCode": status_code,
        "headers":    CORS_HEADERS,
        "body":       json.dumps(body),
    }


# ── Entry point ────────────────────────────────────────────────────────────────

def lambda_handler(event: dict, context) -> dict:
    """
    Handles:
      - OPTIONS preflight (browsers send this before POST)
      - POST with { "prompt": "<text>" }
    """
    logger.info("Event: %s", json.dumps(event))
    logger.info("MOCK_MODE: %s", MOCK_MODE)

    # ── Handle CORS preflight (outside the main try — it can't fail) ──────────
    if event.get("requestContext", {}).get("http", {}).get("method") == "OPTIONS":
        return _respond(200, {})

    try:
        # ── Parse body ────────────────────────────────────────────────────────
        try:
            body = json.loads(event.get("body") or "{}")
            prompt = body.get("prompt", "").strip()
        except (json.JSONDecodeError, AttributeError):
            return _respond(400, {"error": "Request body must be valid JSON."})

        if not prompt:
            return _respond(400, {"error": "prompt is required and cannot be empty."})

        if len(prompt) > 500:
            return _respond(400, {"error": "Prompt must be 500 characters or fewer."})

        # ── MOCK path — no AWS credentials needed ─────────────────────────────
        if MOCK_MODE:
            logger.info("MOCK_MODE is on — returning hardcoded sample data.")
            return _respond(200, {"poem": MOCK_POEM, "image_b64": MOCK_IMAGE_B64})

        # ── Real Bedrock path ─────────────────────────────────────────────────
        from botocore.exceptions import ClientError

        logger.info("Generating poem for prompt: %s", prompt)
        try:
            poem = generate_poem(prompt)
        except ClientError as e:
            code = e.response["Error"]["Code"]
            logger.error("Bedrock text error: %s", e)
            if code == "AccessDeniedException":
                return _respond(403, {"error": "Bedrock model access not enabled. Request access to Nova Micro in the Bedrock console."})
            return _respond(502, {"error": f"Text generation failed: {code}"})

        logger.info("Generating image for prompt: %s", prompt)
        try:
            image_b64 = generate_image(prompt)
        except ClientError as e:
            code = e.response["Error"]["Code"]
            logger.error("Bedrock image error: %s", e)
            if code == "AccessDeniedException":
                return _respond(403, {"error": "Bedrock model access not enabled. Check the Stability AI subscription in AWS Marketplace."})
            return _respond(502, {"error": f"Image generation failed: {code}"})

        logger.info("Successfully generated poem and image.")
        return _respond(200, {"poem": poem, "image_b64": image_b64})

    except Exception:
        # Catch-all: anything not handled above (KeyError on Bedrock response,
        # unexpected boto3 exception, etc.) lands here. Log the full traceback
        # so CloudWatch has the real cause, then return a CORS-safe 500 so the
        # browser never sees a misleading CORS failure.
        logger.error("Unhandled exception in lambda_handler", exc_info=True)
        return _respond(500, {"error": "Unexpected server error. Check CloudWatch logs."})
