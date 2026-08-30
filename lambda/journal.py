"""
MoodMuse Journal endpoint (read-only, internet-facing).

GET /journal  → { "entries": [ {id, mood, poem, image_url, dreamt_at,
                                autonomous, source}, ... ] }

Reads journal/entries.json from S3 and returns it, with each entry's stored
image_key swapped for a freshly minted presigned image_url (1-hour TTL). URLs
are minted AT REQUEST TIME and never stored — they are signed with this
Lambda's session credentials, so a short TTL is correct and a cached manifest
would hand out dead links (hence Cache-Control: no-store).

This function runs under moodmuse-journal-role, which has s3:GetObject on
journal/* and NOTHING else — no PutObject. It is structurally incapable of
modifying the journal.

Empty / missing journal returns { "entries": [] } with HTTP 200, not an error.
"""

import json
import logging
import os

logger = logging.getLogger()
logger.setLevel(logging.INFO)

JOURNAL_BUCKET = os.environ["JOURNAL_BUCKET"]  # required — fail loud if missing
JOURNAL_KEY    = "journal/entries.json"
URL_TTL        = 3600   # 1 hour, in seconds

# ── CORS + no-store headers (added to every response) ─────────────────────────
# Cache-Control: no-store — the presigned URLs expire in an hour, so a cached
# manifest would serve dead image links.
RESPONSE_HEADERS = {
    "Access-Control-Allow-Origin":  "*",
    "Access-Control-Allow-Headers": "Content-Type",
    "Access-Control-Allow-Methods": "GET, OPTIONS",
    "Content-Type":                 "application/json",
    "Cache-Control":                "no-store",
}

# ── Lazy S3 client ────────────────────────────────────────────────────────────
_s3 = None


def _get_s3():
    global _s3
    if _s3 is None:
        import boto3
        from botocore.config import Config
        # Force SigV4 for presigned URLs — SigV2 is deprecated and the default
        # signer against the legacy S3 endpoint still emits it. SigV4 URLs carry
        # X-Amz-Signature and won't break as SigV2 support winds down.
        _s3 = boto3.client(
            "s3",
            region_name="us-east-1",
            config=Config(signature_version="s3v4"),
        )
    return _s3


def _respond(status_code: int, body: dict) -> dict:
    return {
        "statusCode": status_code,
        "headers":    RESPONSE_HEADERS,
        "body":       json.dumps(body),
    }


def _load_entries() -> list:
    """
    Read journal/entries.json. Missing object → empty list (valid: no dreams yet).
    Any other read/parse error → raise, so the caller returns a 500 rather than
    silently pretending the journal is empty.
    """
    from botocore.exceptions import ClientError

    s3 = _get_s3()
    try:
        obj = s3.get_object(Bucket=JOURNAL_BUCKET, Key=JOURNAL_KEY)
    except ClientError as e:
        code = e.response.get("Error", {}).get("Code", "")
        status = e.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        # Missing-key signals: NoSuchKey, 404, or AccessDenied (how S3 reports a
        # missing object to a caller without s3:ListBucket — which this role
        # deliberately lacks). All mean "no journal yet".
        if code in ("NoSuchKey", "404", "AccessDenied") or status == 404:
            logger.info("No entries.json (code=%s status=%s) — empty journal.", code, status)
            return []
        raise

    data = json.loads(obj["Body"].read())
    if not isinstance(data, list):
        raise ValueError("entries.json is not a JSON list")
    return data


def _presign(image_key: str) -> str:
    """
    Mint a presigned GET URL for an image key. This is a client-side signing
    operation (no S3 API call) over the Lambda's session credentials.
    """
    s3 = _get_s3()
    return s3.generate_presigned_url(
        "get_object",
        Params={"Bucket": JOURNAL_BUCKET, "Key": image_key},
        ExpiresIn=URL_TTL,
    )


def lambda_handler(event, context):
    """
    Handles GET /journal and OPTIONS /journal (CORS preflight).
    """
    method = event.get("requestContext", {}).get("http", {}).get("method")

    # ── CORS preflight ────────────────────────────────────────────────────────
    if method == "OPTIONS":
        return _respond(200, {})

    try:
        entries = _load_entries()

        # Swap the stored image_key for a fresh presigned image_url on each entry.
        # Any entry missing an image_key is skipped rather than crashing the whole
        # response (defensive — shouldn't happen, but one bad entry must not 500).
        out = []
        for e in entries:
            image_key = e.get("image_key")
            if not image_key:
                logger.warning("Entry %s has no image_key — skipping.", e.get("id"))
                continue
            out.append({
                "id":         e.get("id"),
                "mood":       e.get("mood"),
                "poem":       e.get("poem"),
                "image_url":  _presign(image_key),
                "dreamt_at":  e.get("dreamt_at"),
                "autonomous": e.get("autonomous", True),
                "source":     e.get("source"),
            })

        return _respond(200, {"entries": out})

    except Exception:
        logger.error("Failed to build journal response", exc_info=True)
        return _respond(500, {"error": "Could not load the dream journal."})
