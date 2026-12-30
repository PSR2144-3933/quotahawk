"""Per-request API equivalents and Codex credit estimates at public reference rates."""

import re
from datetime import datetime, timezone
from typing import NamedTuple


RATE_DATE = "2026-12-19"
API_SOURCE = "https://developers.openai.com/api/docs/pricing/"
CREDIT_SOURCE = "https://learn.chatgpt.com/docs/pricing"
LONG_INPUT = 272_000
# Published cutoff in Pacific time, before daylight saving starts.
ULTRA_PROMO_END = datetime(2027, 3, 1, 8, tzinfo=timezone.utc).timestamp()
BUSINESS_PROMO_END = datetime(2027, 1, 1, 8, tzinfo=timezone.utc).timestamp()


class Rate(NamedTuple):
    # Per million tokens, ordered as uncached input, cached input, output.
    usd: tuple
    credits: tuple
    long_context: bool = True
    fast_api: float = 2
    fast_included: float = 2
    ultra_included: float = 0
    cache_writes: bool = True


# Credit rates are a separate price list. API long-context premiums do not
# apply to Codex credits. Retired models use their last listed reference rates.
RATES = {
    "gpt-6.3-astra": Rate((8, .4, 40), (200, 10, 1000)),
    "gpt-6.2-astra": Rate((8, .4, 40), (200, 10, 1000), ultra_included=6),
    "gpt-6.2-sol": Rate((2, .1, 10), (50, 2.5, 250), ultra_included=6),
    "gpt-6.1-sol": Rate((2, .1, 10), (50, 2.5, 250), fast_included=2.5, ultra_included=8),
    "gpt-6.1-terra": Rate((1, .05, 5), (25, 1.25, 125), fast_included=2.5),
    "gpt-6-astra": Rate((10, 1, 50), (250, 25, 1250), fast_included=2.5, ultra_included=8),
    "gpt-6-sol": Rate((2, .2, 10), (50, 5, 250), fast_included=2.5),
    "gpt-6-luna": Rate((.1, .01, .5), (2.5, .25, 12.5), fast_included=2.5),
    "gpt-5.6-sol": Rate((5, .5, 30), (125, 12.5, 750)),
    "gpt-5.6-terra": Rate((2, .2, 12), (50, 5, 300)),
    "gpt-5.6-luna": Rate((.2, .02, 1.2), (5, .5, 30)),
    "gpt-5.5": Rate((5, .5, 30), (125, 12.5, 750), fast_api=2.5, cache_writes=False),
    "gpt-5.4": Rate((2.5, .25, 15), (62.5, 6.25, 375), cache_writes=False),
    "gpt-5.4-mini": Rate((.75, .075, 4.5), (18.75, 1.875, 113), long_context=False, cache_writes=False),
    "gpt-5.3-codex": Rate((1.75, .175, 14), (43.75, 4.375, 350), long_context=False,
                          fast_api=0, cache_writes=False),
    "gpt-5.2": Rate((1.75, .175, 14), (43.75, 4.375, 350), long_context=False, cache_writes=False),
}


class Estimate(NamedTuple):
    api_usd: float | None
    credits: float | None
    weight: float | None
    basis: str
    long_input: bool


def estimate(model, speed, client, ts, usage, request_input, plan=""):
    """Price one increment before aggregation, so mixed speeds and context sizes stay accurate."""
    model = re.sub(r"-\d{4}-\d{2}-\d{2}$", "", model.lower())
    review = client == "Auto review" or model == "codex-auto-review"
    rate = RATES.get(model)
    if not rate:
        return Estimate(None, 0, 0, "review", False) if review else Estimate(None, None, None, "unpriced", False)

    input_tokens, cached, output, _, _, writes = usage
    uncached = max(0, input_tokens - cached)
    cached = min(input_tokens, cached)
    long = rate.long_context and request_input > LONG_INPUT
    api_multiplier = credit_multiplier = included_multiplier = 1
    basis = "listed"
    if speed == "Fast" and rate.fast_api and not (long and model in ("gpt-5.4", "gpt-5.5")):
        api_multiplier = rate.fast_api
        if plan not in ("business", "team") or ts >= BUSINESS_PROMO_END:
            credit_multiplier = 2
            included_multiplier = rate.fast_included
    elif speed == "Ultrafast" and rate.ultra_included:
        promo = model in ("gpt-6.2-astra", "gpt-6.2-sol") and ts < ULTRA_PROMO_END
        api_multiplier = credit_multiplier = 3 if promo else 6
        included_multiplier = rate.ultra_included
    elif speed != "Standard":
        # A selected tier may be unsupported by this model. Keep the selection
        # visible and mark the estimate explicitly as a Standard reference.
        basis = "missing-speed" if speed == "Unreported" else "standard-reference"

    input_rate, cached_rate, output_rate = rate.usd
    # Writes are already part of input. Use the default 30-minute API write
    # premium only on models that bill writes and when the counter is present.
    write_premium = min(uncached, writes) * .25 if rate.cache_writes else 0
    api_inputs = (uncached + write_premium) * input_rate + cached * cached_rate
    api_outputs = output * output_rate
    api = (api_inputs * (2 if long else 1) + api_outputs * (1.5 if long else 1)) * api_multiplier / 1_000_000
    if review:
        return Estimate(api, 0, 0, "review", long)
    credit_in, credit_cache, credit_out = rate.credits
    base = (uncached * credit_in + cached * credit_cache + output * credit_out) / 1_000_000
    # Used solely as a relative weight when several sessions share a measured
    # drop. The observed window supplies the scale in percentage points.
    weight = base * included_multiplier
    if model == "gpt-6.3-astra" and plan in ("plus", "pro", "prolite", "promax", "business", "team"):
        weight /= 3
    return Estimate(api, base * credit_multiplier, weight, basis, long)
