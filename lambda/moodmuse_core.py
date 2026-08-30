"""
MoodMuse shared core — Bedrock generation functions.

Imported by both moodmuse-generate (the on-demand handler) and moodmuse-dreamer
(the autonomous nightly agent). This module contains ONLY the model calls, with
no HTTP/Lambda-event concerns, so both entry points share identical generation
behaviour.

Models (confirmed, permanent — do not change without explicit decision):
  - Text  : amazon.nova-micro-v1:0            via bedrock.converse()
  - Image : us.stability.stable-image-control-sketch-v1:0  (cross-region
            inference profile) via bedrock.invoke_model(), driven by a neutral
            grey seed image at control_strength 0.15 so the text prompt
            dominates the output. Nova Canvas is Legacy/hard-denied in this
            account; Titan Image Generator is retired.
"""

import json

# ── Model IDs ──────────────────────────────────────────────────────────────────
MODEL_TEXT  = "amazon.nova-micro-v1:0"
# Nova Canvas (amazon.nova-canvas-v1:0) is marked LEGACY account-wide — brand
# new accounts with no prior invoke history get a hard AccessDenied via
# ResourceNotFoundException. Titan Image Generator has been fully retired
# (not even listed as legacy). Using Stability's control-sketch model instead,
# paired with a neutral seed image and a low control_strength, as a practical
# text-to-image substitute.
MODEL_IMAGE = "us.stability.stable-image-control-sketch-v1:0"  # inference profile ID — base model ID is not invocable on-demand
# Rollback if Nova Canvas becomes usable again: MODEL_IMAGE = "amazon.nova-canvas-v1:0"

# Neutral 512x512 solid-gray seed image (base64 PNG) — control-sketch requires
# an input image. With control_strength set low below, the text prompt
# dominates the output rather than this seed.
SKETCH_SEED_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAgAAAAIACAIAAAB7GkOtAAAHHUlEQVR4nO3VMQEAIAzAMED5pCNjRxMF/Xpn5gDQ87YDANhhAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABBlAABRBgAQZQAAUQYAEGUAAFEGABD1AXY7BYDIWA2bAAAAAElFTkSuQmCC"
)

# ── Lazy Bedrock client ──────────────────────────────────────────────────────
# Only instantiated on first real call, so importing this module (e.g. during
# local testing with mocks) never triggers a boto3/credential lookup.
_bedrock = None


def _get_bedrock():
    global _bedrock
    if _bedrock is None:
        import boto3
        _bedrock = boto3.client("bedrock-runtime", region_name="us-east-1")
    return _bedrock


def generate_poem(mood: str) -> str:
    """
    Calls Nova Micro via the Converse API.
    Returns the poem as a plain string.
    """
    bedrock = _get_bedrock()

    system_prompt = (
        "You are a creative poet. When given a mood or scene, "
        "write a single short poem of 4 to 8 lines. "
        "Output only the poem — no title, no commentary, no quotes."
    )
    user_message = f"Write a poem inspired by: {mood}"

    response = bedrock.converse(
        modelId=MODEL_TEXT,
        system=[{"text": system_prompt}],
        messages=[{"role": "user", "content": [{"text": user_message}]}],
        inferenceConfig={
            "maxTokens": 300,
            "temperature": 0.85,
            "topP": 0.9,
        },
    )
    return response["output"]["message"]["content"][0]["text"].strip()


def generate_image(mood: str) -> str:
    """
    Calls the configured image model via invoke_model.
    Returns base64-encoded PNG string.

    Default model is Stability control-sketch (see MODEL_IMAGE note above) —
    the Nova Canvas and Titan branches are kept for rollback if either becomes
    usable in this account again.
    """
    bedrock = _get_bedrock()

    image_prompt = (
        f"A beautiful, artistic mood board image representing: {mood}. "
        "Painterly style, rich colours, evocative atmosphere."
    )

    if "nova-canvas" in MODEL_IMAGE:
        # ── Nova Canvas request body ───────────────────────────────────────────
        body = {
            "taskType": "TEXT_IMAGE",
            "textToImageParams": {
                "text": image_prompt,
            },
            "imageGenerationConfig": {
                "numberOfImages": 1,
                "width":          512,   # explicit — default is 1024, too slow
                "height":         512,   # explicit — default is 1024, too slow
                "quality":        "standard",  # not "premium" — saves ~2-4s
                "cfgScale":       7.5,
            },
        }
    elif "stability" in MODEL_IMAGE:
        # ── Stability control-sketch request body ──────────────────────────────
        # Requires an input "image". control_strength near 0 makes the prompt
        # dominate over the seed image, approximating text-to-image generation.
        body = {
            "prompt":           image_prompt,
            "image":            SKETCH_SEED_B64,
            "control_strength": 0.15,
            "output_format":    "png",
            "seed":             0,
        }
    else:
        # ── Titan Image Generator v1 fallback ─────────────────────────────────
        body = {
            "taskType": "TEXT_IMAGE",
            "textToImageParams": {"text": image_prompt},
            "imageGenerationConfig": {
                "numberOfImages": 1,
                "width":  512,
                "height": 512,
                "cfgScale": 7.5,
            },
        }

    response = bedrock.invoke_model(
        modelId=MODEL_IMAGE,
        contentType="application/json",
        accept="application/json",
        body=json.dumps(body),
    )

    result = json.loads(response["body"].read())

    # Response shape varies by provider — handle both conventions.
    if "images" in result:
        return result["images"][0]
    if "artifacts" in result:
        return result["artifacts"][0]["base64"]
    raise KeyError(f"Unrecognized image response shape: {list(result.keys())}")
