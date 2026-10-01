"""Per-token cost in USD micros (1,000,000 micros = $1) — exact integer math at
Anthropic's published per-token rate, no floating point, no sub-cent rounding. See
migrations/0005_cost_tracking_micros.sql for why whole cents don't work here.
"""

# Claude Sonnet 5: $2.00 / $10.00 per 1M input/output tokens.
SONNET_5_INPUT_MICROS_PER_TOKEN = 2
SONNET_5_OUTPUT_MICROS_PER_TOKEN = 10

# Claude Haiku 4.5: $1.00 / $5.00 per 1M input/output tokens — used for the moderation
# precheck/postcheck (app/moderation.py), not the main reply.
HAIKU_4_5_INPUT_MICROS_PER_TOKEN = 1
HAIKU_4_5_OUTPUT_MICROS_PER_TOKEN = 5


def sonnet_5_cost_micros(input_tokens: int, output_tokens: int) -> int:
    return (
        input_tokens * SONNET_5_INPUT_MICROS_PER_TOKEN
        + output_tokens * SONNET_5_OUTPUT_MICROS_PER_TOKEN
    )


def haiku_4_5_cost_micros(input_tokens: int, output_tokens: int) -> int:
    return (
        input_tokens * HAIKU_4_5_INPUT_MICROS_PER_TOKEN
        + output_tokens * HAIKU_4_5_OUTPUT_MICROS_PER_TOKEN
    )
