"""
MoodMuse Dreamer — the autonomous nightly agent.

Once invoked (manually now, on a schedule in Stage F), MoodMuse:
  1. MEMORY       — reads every mood it has already dreamt (journal/entries.json)
  2. SELF-DIRECT  — asks Nova Micro to INVENT one new mood, given that history
  3. GUARDRAIL    — novelty check; if the invented mood duplicates a past one,
                    retry once, then fall back; abort image spend on duplicate
  4. ACTION       — generates poem + image and writes them to the public journal

The mood is *generated*, not selected from a list — that is what makes the
memory and self-direction real. A hardcoded fallback list is used ONLY if Nova
Micro errors or returns a duplicate twice, is logged distinctly (source=fallback),
and is recorded in the entry itself so the provenance is always honest.

Every run prints ONE structured line to CloudWatch, e.g.:
  DREAM seen=12 chose="frost on a bicycle seat" novel=true source=generated key=journal/img/20260830T181044-a3f9.png
or on abort:
  DREAM seen=30 chose="rainy sunday morning" novel=false source=generated action=aborted-before-image-spend

Config (set by deploy-dreamer.sh):
  JOURNAL_BUCKET env var — the S3 bucket holding the journal
  60s timeout, 512 MB, no MOCK_MODE (always real Bedrock).
"""

import json
import logging
import os
import random
import string
from datetime import datetime, timezone

from moodmuse_core import generate_poem, generate_image, _get_bedrock, MODEL_TEXT

logger = logging.getLogger()
logger.setLevel(logging.INFO)

# ── Config ──────────────────────────────────────────────────────────────────
JOURNAL_BUCKET   = os.environ["JOURNAL_BUCKET"]  # required — fail loud if missing
JOURNAL_KEY      = "journal/entries.json"
JOURNAL_PREV_KEY = "journal/entries.prev.json"   # backup taken before each overwrite
IMG_PREFIX       = "journal/img/"
MAX_ENTRIES      = 30   # newest-first, capped

# Fallback moods — used ONLY when Nova Micro errors or returns a duplicate twice.
# Kept small and logged distinctly (source=fallback) so it's obvious when it fires.
FALLBACK_MOODS = [
    "frost on a bicycle seat",
    "the last warm day of autumn",
    "a lighthouse in fog",
    "steam over a midnight teacup",
    "first snow on a quiet street",
    "sunlight through dusty blinds",
    "a tide pool at low water",
    "candlelight in a power cut",
]

# ── Lazy S3 client (mirrors moodmuse_core's lazy Bedrock pattern) ─────────────
_s3 = None


def _get_s3():
    global _s3
    if _s3 is None:
        import boto3
        _s3 = boto3.client("s3", region_name="us-east-1")
    return _s3


# ── Journal I/O ───────────────────────────────────────────────────────────────

def load_journal() -> list:
    """
    Read journal/entries.json from S3. Returns a list (newest first).

    Fail-CLOSED posture: this function feeds write_entry, which REPLACES the
    whole entries.json. If we can't be certain the journal is genuinely empty,
    we must NOT return [] — doing so would clobber every prior dream with a
    single-entry file. A skipped nightly run costs nothing; a wiped journal
    right before evaluation costs everything.

    - Missing key (first-ever run): return [] and proceed. S3 signals this as
      NoSuchKey OR — because this role deliberately lacks s3:ListBucket — as a
      403 AccessDenied on a nonexistent object. Both mean "no journal yet".
    - Any other error (transient S3, malformed JSON, real permission problem):
      RAISE. The invocation fails loudly, nothing is written, the journal is
      left intact.
    """
    from botocore.exceptions import ClientError

    s3 = _get_s3()
    try:
        obj = s3.get_object(Bucket=JOURNAL_BUCKET, Key=JOURNAL_KEY)
    except ClientError as e:
        code = e.response.get("Error", {}).get("Code", "")
        status = e.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        # Missing-key signals: NoSuchKey, 404, or AccessDenied (the latter is how
        # S3 reports a missing object to a caller without s3:ListBucket).
        if code in ("NoSuchKey", "404", "AccessDenied") or status == 404:
            logger.info(
                "No entries.json (code=%s status=%s) — treating as empty journal.",
                code, status,
            )
            return []
        # Anything else is a real error — fail closed, do NOT proceed to a write.
        logger.error("Aborting run: unexpected S3 error reading entries.json", exc_info=True)
        raise

    # Object exists and was read — parse it. A malformed body must NOT be
    # silently treated as empty (that would clobber a real journal), so raise.
    data = json.loads(obj["Body"].read())
    if not isinstance(data, list):
        raise ValueError("entries.json exists but is not a JSON list — aborting to avoid clobbering.")
    return data


def _new_id() -> str:
    """Collision-proof id: UTC timestamp to the second + 4-char random suffix."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    suffix = "".join(random.choices(string.ascii_lowercase + string.digits, k=4))
    return f"{stamp}-{suffix}"


# ── Mood selection (self-direction) ───────────────────────────────────────────

def invent_mood(seen_moods: list) -> str:
    """
    Ask Nova Micro to invent ONE new mood, given the moods already dreamt.
    Returns a lowercase 2-6 word phrase. Raises on Bedrock error (caller decides
    whether to retry or fall back).
    """
    bedrock = _get_bedrock()

    seen = ", ".join(seen_moods[:20]) or "nothing yet"
    prompt = (
        "You are MoodMuse's dreaming mind. You have already dreamt: "
        f"{seen}. Invent ONE new mood you have never dreamt. Anchor it in "
        "something small and physical — a texture, a smell, a sound, an object, "
        "a particular moment — not a season-and-time-of-day formula. Do not use "
        "any of these words: morning, afternoon, evening, night, dawn, dusk, "
        "twilight, spring, summer, autumn, winter. "
        "Reply with the phrase only, 2-6 words, lowercase, no punctuation."
    )

    response = bedrock.converse(
        modelId=MODEL_TEXT,
        messages=[{"role": "user", "content": [{"text": prompt}]}],
        inferenceConfig={
            "maxTokens": 30,
            "temperature": 1.0,   # high — we want variety across nights
            "topP": 0.95,
        },
    )
    text = response["output"]["message"]["content"][0]["text"].strip()
    # Normalise: strip quotes/trailing punctuation, collapse to a single line,
    # lowercase. Keep it defensive since it feeds an id/key indirectly.
    text = text.strip().strip('"').strip("'").splitlines()[0].strip().lower()
    return text


def _is_novel(mood: str, seen_moods: list) -> bool:
    """Case-insensitive exact-phrase novelty check."""
    normalised_seen = {m.strip().lower() for m in seen_moods}
    return mood.strip().lower() not in normalised_seen


def choose_mood(seen_moods: list) -> tuple:
    """
    Returns (mood, source, novel) where:
      source = "generated" | "fallback"
      novel  = bool — whether the FINAL chosen mood is novel vs history

    Strategy:
      1. Ask Nova Micro. If novel → use it (source=generated).
      2. If duplicate, ask ONE more time. If novel → use it (source=generated).
      3. If Bedrock errored, or both attempts duplicated → fallback list:
         pick a fallback mood not already seen (source=fallback).
      4. If even the fallback list is exhausted (everything dreamt) → return
         the last attempt with novel=False so the caller aborts before image spend.
    """
    # Up to two generative attempts.
    for attempt in (1, 2):
        try:
            mood = invent_mood(seen_moods)
        except Exception:
            logger.error("Nova Micro invent_mood failed (attempt %d)", attempt, exc_info=True)
            break  # stop retrying generation, go to fallback
        if mood and _is_novel(mood, seen_moods):
            return mood, "generated", True
        logger.info("invent_mood attempt %d returned duplicate/empty: %r", attempt, mood)

    # Fallback: first fallback mood not already seen.
    for fb in FALLBACK_MOODS:
        if _is_novel(fb, seen_moods):
            return fb, "fallback", True

    # Everything (generated retries + whole fallback list) is exhausted.
    # Return a duplicate with novel=False so the caller aborts before spending
    # on an image. Prefer reporting the last fallback we considered.
    return FALLBACK_MOODS[0], "fallback", False


# ── Write ──────────────────────────────────────────────────────────────────────

def write_entry(mood: str, poem: str, image_b64: str, source: str, journal: list) -> str:
    """
    PUT the image PNG, prepend the entry to entries.json (capped), PUT it back.
    Returns the image key.
    """
    import base64

    s3 = _get_s3()
    entry_id = _new_id()
    image_key = f"{IMG_PREFIX}{entry_id}.png"

    # 1. Write the image object.
    s3.put_object(
        Bucket=JOURNAL_BUCKET,
        Key=image_key,
        Body=base64.b64decode(image_b64),
        ContentType="image/png",
    )

    # 2. Back up the current entries.json before we replace it. Turns a
    #    clobbered journal from a catastrophe into a 20-second restore. Only
    #    the manifest write below replaces the whole file, so this guards it.
    #    Skipped on the first run (nothing to back up) — journal is empty then.
    if journal:
        from botocore.exceptions import ClientError
        try:
            s3.copy_object(
                Bucket=JOURNAL_BUCKET,
                Key=JOURNAL_PREV_KEY,
                CopySource={"Bucket": JOURNAL_BUCKET, "Key": JOURNAL_KEY},
            )
        except ClientError:
            # A failed backup must NOT block the dream, but must be visible.
            logger.warning("Could not back up entries.json to entries.prev.json", exc_info=True)

    # 3. Prepend the manifest entry, cap to MAX_ENTRIES, write back.
    entry = {
        "id":         entry_id,
        "mood":       mood,
        "poem":       poem,
        "image_key":  image_key,
        "dreamt_at":  datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "autonomous": True,
        "source":     source,   # "generated" | "fallback" — provenance is honest
    }
    updated = [entry] + journal
    updated = updated[:MAX_ENTRIES]

    s3.put_object(
        Bucket=JOURNAL_BUCKET,
        Key=JOURNAL_KEY,
        Body=json.dumps(updated, ensure_ascii=False).encode("utf-8"),
        ContentType="application/json",
    )
    return image_key


# ── Entry point ────────────────────────────────────────────────────────────────

def lambda_handler(event, context):
    journal = load_journal()
    seen_moods = [e.get("mood", "") for e in journal]

    mood, source, novel = choose_mood(seen_moods)

    # ── Guardrail: abort BEFORE image spend if the chosen mood isn't novel ────
    if not novel:
        logger.info(
            'DREAM seen=%d chose="%s" novel=false source=%s action=aborted-before-image-spend',
            len(seen_moods), mood, source,
        )
        return {
            "status": "aborted",
            "reason": "no novel mood available (history + fallback exhausted)",
            "seen":   len(seen_moods),
        }

    # ── Action: generate + write ──────────────────────────────────────────────
    poem = generate_poem(mood)
    image_b64 = generate_image(mood)
    image_key = write_entry(mood, poem, image_b64, source, journal)

    # ── Structured evidence line (goes in the article) ────────────────────────
    logger.info(
        'DREAM seen=%d chose="%s" novel=true source=%s key=%s',
        len(seen_moods), mood, source, image_key,
    )

    return {
        "status":    "dreamt",
        "id":        image_key.split("/")[-1].removesuffix(".png"),
        "mood":      mood,
        "source":    source,
        "image_key": image_key,
        "seen":      len(seen_moods),
    }
