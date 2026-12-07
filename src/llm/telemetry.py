"""AI-specific metrics: which path answered, tokens used, latency and cost.

Exposed on ``/metrics`` next to the HTTP metrics so a dashboard can show the
share of questions answered without the LLM, provider latency, and spend.
Prices are configuration, not code: set them to the provider's current list
price for the configured model.
"""

import os

from prometheus_client import CollectorRegistry, Counter, Histogram


registry = CollectorRegistry()

ROUTES = Counter(
    "finance_ai_route_total",
    "Chat turns by the path that produced the context.",
    ("route",),
    registry=registry,
)
TOKENS = Counter(
    "finance_ai_llm_tokens_total",
    "LLM tokens consumed by direction.",
    ("direction",),
    registry=registry,
)
COST = Counter(
    "finance_ai_llm_estimated_cost_usd_total",
    "Estimated LLM spend in US dollars from configured per-token prices.",
    registry=registry,
)
LATENCY = Histogram(
    "finance_ai_llm_latency_seconds",
    "Provider call latency for context extraction.",
    buckets=(0.1, 0.25, 0.5, 1, 2, 4, 8, 16, 32),
    registry=registry,
)


def _price(name, default):
    try:
        return float(os.getenv(name, default))
    except ValueError:
        return float(default)


def price_per_million_tokens():
    # Defaults: Groq on-demand list price for openai/gpt-oss-120b (Dec 2026).
    return (
        _price("FINANCE_LLM_INPUT_USD_PER_MTOK", 0.33),
        _price("FINANCE_LLM_OUTPUT_USD_PER_MTOK", 0.71),
    )


def record_route(route):
    ROUTES.labels(route).inc()


def record_llm_call(seconds, input_tokens, output_tokens):
    LATENCY.observe(max(0.0, seconds))
    input_tokens, output_tokens = int(input_tokens or 0), int(output_tokens or 0)
    TOKENS.labels("input").inc(input_tokens)
    TOKENS.labels("output").inc(output_tokens)
    input_price, output_price = price_per_million_tokens()
    COST.inc((input_tokens * input_price + output_tokens * output_price) / 1_000_000)


def usage_from_response(response):
    usage = getattr(response, "usage_metadata", None) or {}
    return usage.get("input_tokens", 0), usage.get("output_tokens", 0)
