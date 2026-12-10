"""Prometheus metrics. More business metrics (bookings, payments, scans, outbox lag) are
added by the gates that introduce them (spec section 16.4)."""

from prometheus_client import Counter, Histogram

HTTP_REQUEST_DURATION = Histogram(
    "parkease_http_request_duration_seconds",
    "API latency by method, route template and status (error rates come from the status label).",
    ["method", "route", "status"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.5, 1.0, 2.5, 5.0),
)

CACHE_LOOKUPS = Counter(
    "parkease_cache_lookups_total",
    "Cache lookups by cache and result: hit, miss, bypass (Redis off or failing), "
    "skipped (not worth caching).",
    ["cache", "result"],
)
