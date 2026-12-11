"""Prometheus metrics. More business metrics (bookings, outbox lag) are added by the gates
that introduce them (spec section 16.4)."""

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

PAYMENT_WEBHOOKS = Counter(
    "parkease_payment_webhooks_total",
    "Payment webhooks by provider and outcome: applied, duplicate, anomaly, rejected (bad "
    "signature or body), unknown (no such transaction).",
    ["provider", "outcome"],
)

PAYMENTS_SETTLED = Counter(
    "parkease_payments_settled_total",
    "Payments reaching a final provider status, by type and status (payment success rate).",
    ["payment_type", "status"],
)

ACCESS_SCANS = Counter(
    "parkease_access_scans_total",
    "Scans and manual overrides by action and result: granted, duplicate, or the failure "
    "reason (successful QR scans and failed access attempts, spec 20.3).",
    ["action", "result"],
)

NOTIFICATIONS_SENT = Counter(
    "parkease_notifications_total",
    "Email, SMS and push notifications by channel and outcome: sent, retry, failed.",
    ["channel", "outcome"],
)

RISK_FLAGS = Counter(
    "parkease_risk_flags_total",
    "Risk rule matches by rule code (a new flag or a hit on an open one, spec 8.14).",
    ["rule"],
)

PAYOUTS = Counter(
    "parkease_payouts_total",
    "Host payouts finished, by status: COMPLETED or FAILED (spec 8.12).",
    ["status"],
)
