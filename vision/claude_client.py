"""Claude vision API client for bird/animal identification."""

import base64
import io
import json
import logging
import time
from typing import Optional

import numpy as np
from PIL import Image

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are an expert ornithologist and wildlife identifier.
Analyze images from a bird feeder camera and identify what you see.
Always respond with valid JSON only, no other text."""

USER_PROMPT = """Analyze this bird feeder image. Identify all animals present.

Respond with this exact JSON structure:
{
  "species": "scientific name or Unknown",
  "common_name": "common name or Unknown",
  "confidence": 0.0-1.0,
  "is_bird": true/false,
  "is_squirrel": true/false,
  "count": number of animals visible,
  "description": "one sentence describing what you see"
}

If multiple species are visible, report the most interesting/prominent one.
If nothing identifiable is present, return is_bird: false, is_squirrel: false, species: "Unknown"."""

_DEFAULT_RESULT = {
    "species": "Unknown",
    "common_name": "Unknown",
    "confidence": 0.0,
    "is_bird": False,
    "is_squirrel": False,
    "count": 0,
    "description": "Unable to identify",
}


def _frame_to_base64_jpeg(frame: np.ndarray, quality: int = 85) -> str:
    """Convert a BGR numpy array to a base64-encoded JPEG string."""
    # Convert BGR → RGB for PIL
    if frame.ndim == 3 and frame.shape[2] == 3:
        rgb = frame[:, :, ::-1]
    else:
        rgb = frame
    pil = Image.fromarray(rgb.astype("uint8"))
    buf = io.BytesIO()
    pil.save(buf, format="JPEG", quality=quality)
    return base64.standard_b64encode(buf.getvalue()).decode("ascii")


def _parse_claude_response(text: str) -> dict:
    """
    Parse Claude's JSON response.  Tries a few strategies to extract the JSON
    even if the model wraps it in markdown fences.
    """
    text = text.strip()

    # Strip markdown code fences if present
    if text.startswith("```"):
        lines = text.splitlines()
        # Remove first and last fence lines
        inner = lines[1:-1] if lines[-1].strip().startswith("```") else lines[1:]
        text = "\n".join(inner).strip()

    try:
        data = json.loads(text)
        # Validate expected keys
        result = {**_DEFAULT_RESULT}
        result.update({
            "species": str(data.get("species") or "Unknown"),
            "common_name": str(data.get("common_name") or "Unknown"),
            "confidence": float(data.get("confidence") or 0.0),
            "is_bird": bool(data.get("is_bird", False)),
            "is_squirrel": bool(data.get("is_squirrel", False)),
            "count": int(data.get("count") or 1),
            "description": str(data.get("description") or ""),
        })
        return result
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        logger.warning("Failed to parse Claude JSON response (%s). Raw: %r", exc, text[:300])
        return {**_DEFAULT_RESULT}


class ClaudeVisionClient:
    """Sends bird-feeder frames to Claude for species identification."""

    def __init__(self, api_key: str, model: str, max_tokens: int):
        import anthropic

        self._client = anthropic.Anthropic(api_key=api_key)
        self._model = model
        self._max_tokens = max_tokens
        logger.info("ClaudeVisionClient initialised (model=%s, max_tokens=%d)", model, max_tokens)

    def identify(self, frame: np.ndarray, max_retries: int = 3) -> dict:
        """
        Identify animals in a BGR numpy frame.

        Retries up to max_retries times with exponential backoff on API errors.
        Returns a dict with species, common_name, confidence, is_bird,
        is_squirrel, count, description.
        """
        img_b64 = _frame_to_base64_jpeg(frame)

        last_exc = None
        for attempt in range(1, max_retries + 1):
            try:
                logger.debug("Claude API call attempt %d/%d (model=%s)", attempt, max_retries, self._model)
                response = self._client.messages.create(
                    model=self._model,
                    max_tokens=self._max_tokens,
                    system=SYSTEM_PROMPT,
                    messages=[
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "image",
                                    "source": {
                                        "type": "base64",
                                        "media_type": "image/jpeg",
                                        "data": img_b64,
                                    },
                                },
                                {
                                    "type": "text",
                                    "text": USER_PROMPT,
                                },
                            ],
                        }
                    ],
                )
                raw_text = response.content[0].text
                input_tokens = response.usage.input_tokens
                output_tokens = response.usage.output_tokens
                logger.info(
                    "Claude API response received (in_tokens=%d, out_tokens=%d)",
                    input_tokens, output_tokens,
                )
                result = _parse_claude_response(raw_text)
                logger.info(
                    "Identified: %s (%s) confidence=%.2f is_bird=%s is_squirrel=%s",
                    result["common_name"], result["species"],
                    result["confidence"], result["is_bird"], result["is_squirrel"],
                )
                return result

            except Exception as exc:
                last_exc = exc
                wait = 2 ** attempt  # 2, 4, 8 seconds
                logger.warning(
                    "Claude API error on attempt %d/%d: %s — retrying in %ds",
                    attempt, max_retries, exc, wait,
                )
                if attempt < max_retries:
                    time.sleep(wait)

        logger.error("Claude API failed after %d attempts: %s", max_retries, last_exc)
        return {**_DEFAULT_RESULT}
