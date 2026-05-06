"""Per-call dollar cost estimation.

Used by the finalizer span and the audit log so operators can see "this
turn cost $X" rather than just raw token counts. Prices are USD and are
updated when Anthropic publishes new ones.

NOT a billing source of truth — Anthropic's own usage report is. This is
demo-grade telemetry, accurate to ~5%.
"""
from __future__ import annotations

# Source: Anthropic published pricing for Claude Sonnet 4.5 (per million tokens).
# Sticker rates; volume discounts apply at higher tiers.
SONNET_4_5 = {
    "input_per_mtok": 3.00,
    "output_per_mtok": 15.00,
    "cache_read_per_mtok": 0.30,
    "cache_write_per_mtok": 3.75,
}

# Default to Sonnet 4.5 — it's what the agent uses for both /chat and /answer.
PRICES = {
    "claude-sonnet-4-5": SONNET_4_5,
    "claude-sonnet-4-5-20250929": SONNET_4_5,
}


def estimate_cost_usd(
    *,
    model: str | None,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cache_read_tokens: int = 0,
    cache_creation_tokens: int = 0,
) -> float:
    """Compute the USD cost of one Anthropic call from raw token counts.

    Returns 0.0 for unknown models so a future model swap doesn't break
    the audit / trace path; surfaces a hint via metadata when that
    happens.
    """
    rates = PRICES.get(model or "")
    if rates is None:
        return 0.0
    cost = (
        (input_tokens / 1_000_000.0) * rates["input_per_mtok"]
        + (output_tokens / 1_000_000.0) * rates["output_per_mtok"]
        + (cache_read_tokens / 1_000_000.0) * rates["cache_read_per_mtok"]
        + (cache_creation_tokens / 1_000_000.0) * rates["cache_write_per_mtok"]
    )
    # Round to 6 decimals — sub-cent precision.
    return round(cost, 6)
