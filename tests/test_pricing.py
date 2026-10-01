from app.pricing import sonnet_5_cost_micros


def test_cost_matches_published_per_token_rate_exactly():
    # $2.00/$10.00 per 1M tokens == 2/10 micros per token exactly, no rounding.
    assert sonnet_5_cost_micros(1_000_000, 0) == 2_000_000  # $2.00
    assert sonnet_5_cost_micros(0, 1_000_000) == 10_000_000  # $10.00


def test_typical_short_message_is_nonzero():
    # A short exchange (e.g. 200 input / 150 output tokens) must not round to zero —
    # the whole point of tracking in micros instead of cents.
    assert sonnet_5_cost_micros(200, 150) == 200 * 2 + 150 * 10
