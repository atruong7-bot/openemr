"""Sonnet-4.5-vision extraction core.

Sends rasterized page images to Claude with a strict JSON-output prompt and
parses the response against a caller-supplied Pydantic schema. On schema
failure: one targeted retry with the validation error appended; if it still
fails, return `None` and the caller surfaces a `requires_review` envelope.

PHI: the page images obviously contain PHI when used against real records;
we only target demo data tonight per the architecture's BAA gate. The
Anthropic SDK does not log request payloads to our service logs; the
Langfuse generation span captures only token counts and model output, never
the input images (see W2_ARCHITECTURE.md s "Observability and Cost").
"""
from __future__ import annotations

import base64
import json
from typing import TypeVar

from anthropic import AsyncAnthropic
from pydantic import BaseModel, ValidationError

from app.config import get_settings
from app.extraction.pdf_utils import PageImage
from app.logging_setup import get_logger

log = get_logger("extraction.vlm")

T = TypeVar("T", bound=BaseModel)

# 4096 covers a comprehensive metabolic panel (14 results) without hitting
# the cap mid-JSON. Token cost ~$0.06/extraction at Sonnet 4.5 vision pricing
# in the worst case; well within the architecture's per-turn budget.
VLM_MAX_TOKENS = 4096
VLM_TEMPERATURE = 0.0


async def extract_with_schema(
    *,
    pages: list[PageImage],
    schema_cls: type[T],
    user_instructions: str,
    schema_hint: str,
) -> T | None:
    """Run vision extraction. Returns a parsed model or None on validation failure.

    `schema_hint` is a short JSON-schema-shaped description of the target
    fields, included in the system prompt verbatim. Keeping this string
    aligned with the Pydantic class is the caller's responsibility.

    `user_instructions` is the doc-type-specific prompt (lab-pdf vs
    intake-form). It runs as the user message alongside the page images.
    """
    settings = get_settings()
    if not settings.anthropic_enabled:
        log.warning("vlm_skipped_no_anthropic_key")
        return None

    client = AsyncAnthropic(api_key=settings.anthropic_api_key)
    try:
        # First pass.
        result = await _attempt(
            client=client,
            model=settings.anthropic_model,
            pages=pages,
            schema_cls=schema_cls,
            user_instructions=user_instructions,
            schema_hint=schema_hint,
            previous_error=None,
        )
        if result is not None:
            return result

        # Second pass with the validation error appended. The model usually
        # corrects shape on the second try.
        log.info("vlm_retry_after_schema_failure")
        retry = await _attempt(
            client=client,
            model=settings.anthropic_model,
            pages=pages,
            schema_cls=schema_cls,
            user_instructions=user_instructions,
            schema_hint=schema_hint,
            previous_error="The previous attempt failed Pydantic validation. Re-emit valid JSON.",
        )
        return retry
    finally:
        await client.close()


async def _attempt(
    *,
    client: AsyncAnthropic,
    model: str,
    pages: list[PageImage],
    schema_cls: type[T],
    user_instructions: str,
    schema_hint: str,
    previous_error: str | None,
) -> T | None:
    system = (
        "You extract structured clinical data from scanned or typed medical documents. "
        "You return ONLY valid JSON conforming to the schema described in the user "
        "message. You never invent values that are not visibly present in the document. "
        "If a field is not legible or not present, omit it (or set to null where the "
        "schema allows null) — do not guess.\n\n"
        "For every extracted fact, populate the citation object with:\n"
        "  - page_or_section: the page label (e.g. 'p.1') or section header\n"
        "  - field_or_chunk_id: a stable id you choose (e.g. 'row[3].value', "
        "'demographics.first_name')\n"
        "  - quote_or_value: the LITERAL text or value as it appears in the document\n"
        "Do not paraphrase the quote. Citation accuracy is part of the contract."
    )

    content_blocks: list[dict] = []
    for p in pages:
        content_blocks.append(
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": "image/png",
                    "data": base64.standard_b64encode(p.png_bytes).decode("ascii"),
                },
            }
        )
    text_msg = (
        f"{user_instructions}\n\n"
        f"# Output schema\n{schema_hint}\n\n"
        "# Output rules\n"
        "- Output a SINGLE JSON object matching the schema. No markdown, no prose, no fences.\n"
        "- Use null for fields whose value cannot be read.\n"
        "- Dates must be ISO 8601 (YYYY-MM-DD).\n"
        "- abnormal_flag is one of: normal, high, low, critical_high, critical_low, unknown.\n"
        "- confidence is one of: high, medium, low.\n"
    )
    if previous_error:
        text_msg += f"\n# Retry note\n{previous_error}\n"
    content_blocks.append({"type": "text", "text": text_msg})

    response = await client.messages.create(
        model=model,
        max_tokens=VLM_MAX_TOKENS,
        temperature=VLM_TEMPERATURE,
        system=system,
        messages=[{"role": "user", "content": content_blocks}],
    )

    raw = "".join(
        b.text for b in response.content if getattr(b, "type", None) == "text" and b.text
    ).strip()

    # The model occasionally wraps JSON in fences despite the instruction;
    # strip them defensively.
    if raw.startswith("```"):
        raw = raw.strip("`")
        # remove leading "json\n" if present
        if raw.lower().startswith("json"):
            raw = raw[4:]
        raw = raw.strip()

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        log.warning("vlm_response_not_json", error=str(exc), preview=raw[:200])
        return None

    try:
        return schema_cls.model_validate(payload)
    except ValidationError as exc:
        log.warning(
            "vlm_response_schema_invalid",
            errors_count=len(exc.errors()),
            first_error=exc.errors()[0] if exc.errors() else None,
        )
        return None
